
from __future__ import annotations

import re
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Vera Challenge Bot")
STARTED_AT = time.time()
VALID_SCOPES = {"category", "merchant", "customer", "trigger"}
contexts: dict[str, dict[str, dict[str, Any]]] = {scope: {} for scope in VALID_SCOPES}
versions: dict[str, dict[str, int]] = {scope: {} for scope in VALID_SCOPES}
sent_suppressions: set[str] = set()
conversation_messages: dict[str, list[str]] = defaultdict(list)


class ContextBody(BaseModel):
    scope: str
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: str | None = None


class TickBody(BaseModel):
    now: str
    available_triggers: list[str]


class ReplyBody(BaseModel):
    conversation_id: str
    merchant_id: str
    customer_id: str | None = None
    from_role: str
    message: str
    received_at: str | None = None
    turn_number: int


def nested(value: dict[str, Any], *keys: str, default: Any = None) -> Any:
    current: Any = value
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
    return default if current is None else current


def percent(value: Any) -> str:
    try:
        return f"{abs(float(value)) * 100:g}%"
    except (TypeError, ValueError):
        return ""


def readable_date(value: Any) -> str:
    """Make ISO-like dates readable without assuming a timezone conversion."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        formatted = datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%d %b %Y")
        return formatted.lstrip("0")
    except (TypeError, ValueError):
        return value


def merchant_greeting(merchant: dict[str, Any], category: dict[str, Any]) -> str:
    identity = merchant.get("identity", {})
    owner = identity.get("owner_first_name")
    name = identity.get("name", "there")
    if category.get("slug") == "dentists":
        return f"Dr. {owner}" if owner and not str(owner).lower().startswith("dr.") else (owner or name)
    return owner or name


def active_offer(merchant: dict[str, Any]) -> str | None:
    for offer in merchant.get("offers", []):
        if offer.get("status") == "active" and offer.get("title"):
            return offer["title"]
    return None


def merchant_stat(merchant: dict[str, Any], *keys: str) -> Any:
    """Return a real merchant aggregate only when it was supplied."""
    return nested(merchant, "customer_aggregate", *keys)


def performance_stat(merchant: dict[str, Any], metric: Any) -> Any:
    """Use the merchant's supplied 30-day snapshot when it matches a metric."""
    return nested(merchant, "performance", str(metric))


def human_topic(value: Any) -> str:
    return str(value or "your plan").replace("_", " ")


def digest_item(category: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
    wanted = payload.get("top_item_id") or payload.get("digest_item_id")
    for item in category.get("digest", []):
        if item.get("id") == wanted:
            return item
    return category.get("digest", [None])[0]


def compose(category: dict[str, Any], merchant: dict[str, Any], trigger: dict[str, Any], customer: dict[str, Any] | None) -> dict[str, Any]:
    """Compose from supplied facts only; unknown triggers get a safe, useful fallback."""
    payload = trigger.get("payload", {})
    kind = trigger.get("kind", "")
    greeting = merchant_greeting(merchant, category)
    business = nested(merchant, "identity", "name", default="your business")
    suppression = trigger.get("suppression_key") or f"trigger:{trigger.get('id', 'unknown')}"
    send_as = "merchant_on_behalf" if customer or trigger.get("scope") == "customer" else "vera"

    # The generated data includes deliberately sparse scenarios. Do not expose
    # internal placeholder fields or manufacture appointment/offer details.
    if payload.get("placeholder"):
        if customer:
            customer_name = nested(customer, "identity", "name", default="there")
            body = f"Hi {customer_name}, {business} here. We wanted to check whether you need help with your upcoming visit. Reply YES and we’ll assist, or STOP to opt out."
            return result(body, "binary_yes_stop", send_as, suppression, "Sparse customer trigger handled without inventing appointment details.")
        body = f"{greeting}, I have a timely update for {business}, but not enough verified detail for a specific recommendation. Want me to check the next best profile or customer-engagement action?"
        return result(body, "open_ended", send_as, suppression, "Sparse trigger handled safely without exposing internal placeholder data.")

    if customer:
        customer_name = nested(customer, "identity", "name", default="there")
        if kind == "chronic_refill_due":
            medicines = ", ".join(payload.get("molecule_list", []))
            runs_out = readable_date(payload.get("stock_runs_out_iso")) or "soon"
            body = f"Namaste {customer_name}, {business} here."
            if medicines:
                body += f" Your regular medicines ({medicines}) are due to run out on {runs_out}."
            if payload.get("delivery_address_saved"):
                body += " We can arrange delivery to your saved address."
            body += " Reply CONFIRM to prepare the order, or tell us if anything has changed."
            return result(body, "binary_yes_stop", send_as, suppression, "Refill reminder uses only the listed medicines, run-out date, and delivery status.")
        if kind == "wedding_package_followup":
            days = payload.get("days_to_wedding")
            window = str(payload.get("next_step_window_open", "your next preparation step")).replace("_", " ")
            body = f"Hi {customer_name}, {business} here."
            if days is not None:
                body += f" Your wedding is {days} days away."
            body += f" The {window} window is now open. Want us to suggest a plan based on your bridal trial?"
            return result(body, "open_ended", send_as, suppression, "Bridal follow-up is tied to the recorded wedding countdown and planning window.")
        if kind in {"recall_due", "appointment_tomorrow", "trial_followup"}:
            slots = payload.get("available_slots") or payload.get("next_session_options") or []
            labels = [item.get("label") for item in slots if item.get("label")]
            slot_text = " or ".join(labels[:2])
            service_due = str(payload.get("service_due", "your follow-up")).replace("_", " ")
            due_date = readable_date(payload.get("due_date"))
            offer = active_offer(merchant)
            extra = f" {offer} is available." if offer else ""
            body = f"Hi {customer_name}, {business} here. Your {service_due} is due"
            if due_date:
                body += f" on {due_date}"
            body += "." + extra
            if slot_text:
                body += f" We can hold {slot_text}. Reply YES to book, or share a better time."
            else:
                body += " Reply YES and we will help you choose a convenient slot."
            return result(body, "binary_yes_stop", send_as, suppression, "Customer follow-up using the stated due item and available slots.")
        if kind in {"customer_lapsed_hard", "customer_lapsed_soft"}:
            days = payload.get("days_since_last_visit")
            focus = payload.get("previous_focus")
            body = f"Hi {customer_name}, {business} here."
            if days:
                body += f" It has been {days} days since your last visit — no pressure."
            if focus:
                body += f" We remember your {human_topic(focus)} goal."
            offer = active_offer(merchant)
            if offer:
                body += f" {offer} is available if it suits you."
            body += " Want us to suggest one easy way to restart? Reply YES—no pressure."
            return result(body, "binary_yes_stop", send_as, suppression, "Respectful win-back based on the recorded visit gap and goal.")

    if kind in {"research_digest", "regulation_change", "cde_opportunity"}:
        item = digest_item(category, payload)
        if item:
            source = item.get("source", "the supplied update")
            title = item.get("title", "A new category update")
            action = item.get("actionable")
            body = f"{greeting}, {title}. Source: {source}."
            if item.get("trial_n"):
                body += f" The cited study covered {item['trial_n']:,} participants."
            segment = item.get("patient_segment")
            if segment:
                body += f" It is specifically relevant to {human_topic(segment)}."
            high_risk = merchant_stat(merchant, "high_risk_adult_count")
            if high_risk and segment == "high_risk_adults":
                body += f" You have {high_risk} high-risk adult patients recorded, so this is actionable for your practice."
            if action:
                body += f" Practical next step: {action}."
            body += " Want a short, merchant-ready checklist?"
            return result(body, "open_ended", send_as, suppression, "New category research/compliance item tied to its cited source.")

    if kind in {"perf_dip", "perf_spike", "seasonal_perf_dip"}:
        metric = payload.get("metric", "performance")
        delta = percent(payload.get("delta_pct"))
        direction = "up" if float(payload.get("delta_pct", 0) or 0) >= 0 else "down"
        window = payload.get("window", "recently")
        baseline = payload.get("vs_baseline")
        peer = nested(category, "peer_stats", f"avg_{metric}_30d")
        current = performance_stat(merchant, metric)
        body = f"{greeting}, your {metric} are {delta} {direction} over the last {window}."
        if current is not None:
            body += f" Your current 30-day snapshot is {current} {metric}."
        if baseline is not None:
            body += f" Your stated baseline is {baseline}."
        if peer is not None and metric in {"calls", "views", "directions"}:
            body += f" The category benchmark is {peer} {metric} in 30 days."
        if payload.get("is_expected_seasonal"):
            body += " The trigger marks this as seasonal, so I would protect retention before increasing spend."
        elif direction == "down":
            body += " I would first tighten the profile/offer that turns searches into calls before spending more."
        else:
            driver = payload.get("likely_driver")
            if driver:
                body += f" The likely driver is {str(driver).replace('_', ' ')}—this is worth repeating while demand is warm."
        body += " Want one concrete next step drafted for you?"
        return result(body, "binary_yes_stop", send_as, suppression, "Performance message anchored to the trigger metric, change, and time window.")

    if kind == "renewal_due":
        days = payload.get("days_remaining")
        plan = payload.get("plan")
        amount = payload.get("renewal_amount")
        body = f"{greeting}, your {plan or ''} plan renewal is due"
        if days is not None:
            body += f" in {days} days"
        body += "."
        if amount is not None:
            body += f" Renewal amount: ₹{amount:,}."
        body += " Want a one-screen summary of what to renew and what to change before the next cycle?"
        return result(body, "binary_yes_stop", send_as, suppression, "Renewal timing, plan, and amount are all from the trigger.")

    if kind == "winback_eligible":
        expired = payload.get("days_since_expiry")
        dip = percent(payload.get("perf_dip_pct"))
        lapsed = payload.get("lapsed_customers_added_since_expiry")
        body = f"{greeting}, it has been {expired} days since expiry."
        if dip:
            body += f" Performance is down {dip}, and {lapsed} customers have lapsed in that period."
        body += " Rather than a broad discount, want a targeted win-back message for those customers?"
        return result(body, "binary_yes_stop", send_as, suppression, "Win-back framing uses the exact expiry gap, performance decline, and lapse count.")

    if kind == "festival_upcoming":
        festival = payload.get("festival", "the upcoming festival")
        date = payload.get("date")
        days = payload.get("days_until")
        body = f"{greeting}, {festival} is coming up"
        if date:
            body += f" on {date}"
        body += "."
        if days is not None:
            body += f" That is {days} days away, so this is a planning prompt—not a rush campaign."
        offer = active_offer(merchant)
        if offer:
            body += f" We can later adapt your existing {offer} into a verified festival offer."
        body += " Want a simple campaign checklist with the right start date?"
        return result(body, "open_ended", send_as, suppression, "Festival timing, date, and active offer are taken from the current contexts.")

    if kind == "dormant_with_vera":
        days = payload.get("days_since_last_merchant_message")
        topic = str(payload.get("last_topic", "your profile")).replace("_", " ")
        body = f"Hi {greeting}, we have not heard from you"
        if days is not None:
            body += f" in {days} days"
        body += f". Last time we discussed {topic}."
        body += " No pressure—would a one-screen update on your most useful next action help?"
        return result(body, "binary_yes_stop", send_as, suppression, "Re-engagement references the exact time since contact and previous topic.")

    if kind == "review_theme_emerged":
        theme = str(payload.get("theme", "customer feedback")).replace("_", " ")
        count = payload.get("occurrences_30d")
        body = f"{greeting}, {count or 'several'} recent reviews mention {theme}."
        if payload.get("common_quote"):
            body += f' One customer wrote: “{payload["common_quote"]}”.'
        if category.get("slug") == "restaurants" and theme == "delivery late":
            delivery_orders = merchant_stat(merchant, "delivery_orders_30d")
            if delivery_orders:
                body += f" With {delivery_orders} delivery orders in the last 30 days, this is worth fixing before it becomes the story customers repeat."
        body += " Want me to draft a response and a prevention checklist?"
        return result(body, "open_ended", send_as, suppression, "Review pattern and quoted evidence come directly from the trigger.")

    if kind == "competitor_opened":
        competitor = payload.get("competitor_name", "a new competitor")
        distance = payload.get("distance_km")
        their_offer = payload.get("their_offer")
        offer = active_offer(merchant)
        body = f"{greeting}, {competitor} has opened"
        if distance is not None:
            body += f" {distance} km away"
        body += "."
        if their_offer:
            body += f" They are advertising {their_offer}."
        if offer:
            body += f" Your active {offer} is the strongest starting point."
        body += " Want me to draft a local Google-post angle that protects your differentiation?"
        return result(body, "open_ended", send_as, suppression, "Local competitor trigger, their stated offer, and the merchant's active offer are used directly.")

    if kind == "milestone_reached":
        metric = str(payload.get("metric", "milestone")).replace("_", " ")
        value = payload.get("value_now") or payload.get("milestone_value")
        body = f"{greeting}, {business} is at {value} {metric}."
        if payload.get("is_imminent"):
            body += " You are close to the next visible milestone."
        body += " Want a ready-to-post thank-you message that turns this momentum into new enquiries?"
        return result(body, "open_ended", send_as, suppression, "Milestone is grounded in the trigger's metric and current value.")

    if kind == "ipl_match_today":
        match = payload.get("match", "the match")
        venue = payload.get("venue")
        time = payload.get("match_time_iso", "tonight")
        offer = active_offer(merchant)
        body = f"{greeting}, {match} is on today"
        if venue:
            body += f" at {venue}"
        body += f" ({time})."
        if offer and payload.get("is_weeknight"):
            body += f" Your active {offer} could be positioned as a match-time special."
        elif offer:
            body += f" Your active offer is {offer}, but its stated days may not cover today—better not promote it without confirmation."
        body += " Want me to write a delivery-first WhatsApp and Google-post draft for an offer you confirm is valid today?"
        return result(body, "open_ended", send_as, suppression, "Match, venue/time, and an existing offer are grounded in the supplied context.")

    if kind == "gbp_unverified":
        path = payload.get("verification_path", "the available verification route")
        uplift = percent(payload.get("estimated_uplift_pct"))
        body = f"{greeting}, your Google Business Profile is still unverified. The available route is {path}."
        if uplift:
            body += f" This trigger estimates about {uplift} potential visibility uplift after verification."
        body += " Want a step-by-step checklist for completing it today?"
        return result(body, "binary_yes_stop", send_as, suppression, "Verification status, route, and estimated uplift are from the trigger.")

    if kind == "supply_alert":
        molecule = payload.get("molecule", "a product")
        batches = ", ".join(payload.get("affected_batches", []))
        maker = payload.get("manufacturer")
        body = f"{greeting}, urgent inventory check: the alert concerns {molecule}."
        if batches:
            body += f" Affected batches: {batches}."
        if maker:
            body += f" Manufacturer: {maker}."
        body += " Want me to draft a stock-check and customer-notification workflow?"
        return result(body, "open_ended", send_as, suppression, "Urgent supply message only states molecule, batches, and manufacturer supplied by the trigger.")

    if kind == "category_seasonal":
        season = str(payload.get("season", "the current season")).replace("_", " ")
        trends = ", ".join(str(t).replace("_", " ") for t in payload.get("trends", [])[:3])
        body = f"{greeting}, the {season} demand shift is showing up in your category."
        if trends:
            body += f" Signals: {trends}."
        body += " Want a simple shelf or promotion priority list for this week?"
        return result(body, "open_ended", send_as, suppression, "Seasonal demand signals are taken verbatim from the trigger.")

    if kind == "active_planning_intent":
        topic = human_topic(payload.get("intent_topic"))
        locality = nested(merchant, "identity", "locality", default="your area")
        offer = active_offer(merchant)
        body = f"{greeting}, for {topic} in {locality}, here is a starting point: identify your audience and provide one enquiry path."
        if offer:
            body += f" Your active offer is {offer}."
        body += " What price, timing and capacity would you like to use?"
        return result(body, "open_ended", send_as, suppression, "Merchant explicitly expressed planning intent, so the bot provides an immediate usable framework instead of re-qualifying.")

    if kind == "curious_ask_due":
        body = f"Hi {greeting}, quick operator question: what service has been most requested at {business} this week?"
        body += " I can turn your answer into a Google post and a ready-to-send customer reply."
        return result(body, "open_ended", send_as, suppression, "Low-friction curiosity prompt for the scheduled engagement cadence.")

    facts = [f"{key.replace('_', ' ')}: {value}" for key, value in payload.items() if isinstance(value, (str, int, float))][:2]
    body = f"{greeting}, I noticed a timely update for {business}."
    if facts:
        body += " " + "; ".join(facts) + "."
    body += " Want me to prepare the most useful next step?"
    return result(body, "open_ended", send_as, suppression, "Safe fallback using only trigger facts.")


def result(body: str, cta: str, send_as: str, suppression_key: str, rationale: str) -> dict[str, Any]:
    return {"body": body, "cta": cta, "send_as": send_as, "suppression_key": suppression_key, "rationale": rationale}


def is_auto_reply(message: str) -> bool:
    text = message.lower()
    markers = ("thank you for contacting", "team will respond", "automated assistant", "auto-reply", "automated reply")
    return any(marker in text for marker in markers)


@app.get("/v1/healthz")
async def healthz() -> dict[str, Any]:
    return {"status": "ok", "uptime_seconds": int(time.time() - STARTED_AT), "contexts_loaded": {scope: len(data) for scope, data in contexts.items()}}


@app.get("/v1/metadata")
async def metadata() -> dict[str, Any]:
    return {"team_name": "VeraForge", "team_members": ["Arpan Pal"], "model": "deterministic grounded composer", "approach": "versioned context store, category-aware composer, replay-safe reply router", "contact_email": "arpan.pal.ug23@nsut.ac.in", "version": "0.1.0", "submitted_at": datetime.now(timezone.utc).isoformat()}


@app.post("/v1/teardown")
async def teardown() -> dict[str, Any]:
    """Clear the in-memory test data when the evaluator finishes a run."""
    for store in (contexts, versions):
        for scope in store.values():
            scope.clear()
    sent_suppressions.clear()
    conversation_messages.clear()
    return {"cleared": True}


@app.post("/v1/context")
async def push_context(body: ContextBody) -> dict[str, Any]:
    if body.scope not in VALID_SCOPES:
        raise HTTPException(status_code=400, detail="invalid_scope")
    current = versions[body.scope].get(body.context_id, -1)
    if body.version < current:
        raise HTTPException(status_code=409, detail={"accepted": False, "reason": "stale_version", "current_version": current})
    if body.version == current:
        return {"accepted": True, "duplicate": True, "current_version": current}
    contexts[body.scope][body.context_id] = body.payload
    versions[body.scope][body.context_id] = body.version
    return {"accepted": True, "ack_id": f"ack_{uuid.uuid4().hex[:10]}", "stored_at": datetime.now(timezone.utc).isoformat()}


@app.post("/v1/tick")
async def tick(body: TickBody) -> dict[str, Any]:
    actions: list[dict[str, Any]] = []
    for trigger_id in body.available_triggers[:20]:
        trigger = contexts["trigger"].get(trigger_id)
        if not isinstance(trigger, dict):
            continue
        if not isinstance(trigger.get("payload", {}), dict):
            continue
        suppression = trigger.get("suppression_key")
        if suppression is not None and not isinstance(suppression, str):
            continue
        if suppression and suppression in sent_suppressions:
            continue
        merchant_id = trigger.get("merchant_id") or trigger.get("payload", {}).get("merchant_id")
        if not isinstance(merchant_id, str):
            continue
        merchant = contexts["merchant"].get(merchant_id)
        if not merchant:
            continue
        customer_id = trigger.get("customer_id") or trigger.get("payload", {}).get("customer_id")
        if customer_id is not None and not isinstance(customer_id, str):
            continue
        customer = contexts["customer"].get(customer_id) if customer_id else None
        if (trigger.get("scope") == "customer" or customer_id) and not customer:
            continue
        category_slug = merchant.get("category_slug", "")
        category = contexts["category"].get(category_slug, {}) if isinstance(category_slug, str) else {}
        try:
            action = compose(category, merchant, trigger, customer)
        except (TypeError, ValueError, KeyError, AttributeError, IndexError):
            continue
        conversation_id = f"conv_{merchant_id}_{trigger_id}_{uuid.uuid4().hex[:6]}"
        action.update({"conversation_id": conversation_id, "merchant_id": merchant_id, "customer_id": customer_id, "trigger_id": trigger_id, "template_name": "vera_first_touch_v1", "template_params": [action["body"]]})
        actions.append(action)
        if suppression:
            sent_suppressions.add(suppression)
        conversation_messages[conversation_id].append(action["body"])
    return {"actions": actions}


@app.post("/v1/reply")
async def reply(body: ReplyBody) -> dict[str, Any]:
    message = body.message.strip()
    lowered = message.lower()
    prior = conversation_messages[body.conversation_id]
    if not message:
        return {"action": "wait", "wait_seconds": 900, "rationale": "Empty reply."}
    if re.search(r"\b(stop|no|unsubscribe|spam)\b|not interested|don't message|do not message", lowered):
        return {"action": "end", "rationale": "Merchant opted out or expressed hostility."}
    if is_auto_reply(message):
        auto_count = sum(is_auto_reply(item) for item in prior) + 1
        prior.append(message)
        if auto_count >= 2:
            return {"action": "end", "rationale": "Repeated automated reply detected; ending to avoid wasting turns."}
        return {"action": "wait", "wait_seconds": 1800, "rationale": "Likely automated reply; waiting for a human response."}
    if re.search(r"\b(later|tomorrow|busy|wait)\b", lowered):
        return {"action": "wait", "wait_seconds": 1800, "rationale": "The recipient asked for time."}
    if re.search(r"\b(gst|loan|weather|movie|joke)\b", lowered):
        return {"action": "end", "rationale": "Request is outside merchant engagement scope."}
    if re.search(r"\byes\b", lowered) and re.search(r"\b(if|but|unless|provided)\b", lowered):
        return {"action": "send", "body": "Thanks. What condition would you like us to address before proceeding?", "cta": "open_ended", "rationale": "Clarifying a conditional response."}
    if re.search(r"\byes\b|\blet'?s do it\b|\bproceed\b|\bgo ahead\b", lowered):
        response = "Done — I’m moving this into action mode. I’ll prepare the draft/checklist from the context already shared; reply with any one detail you want changed."
        prior.append(response)
        return {"action": "send", "body": response, "cta": "open_ended", "rationale": "Clear commitment detected, so the bot switches from qualification to action."}
    if any(word in lowered for word in ("gst", "loan", "weather", "movie", "joke")):
        return {"action": "end", "rationale": "Request is outside merchant-profile and engagement scope."}
    response = "Thanks — I can help with your profile, offers, customer follow-ups, or the update I just shared. Which one should we tackle?"
    prior.append(response)
    return {"action": "send", "body": response, "cta": "open_ended", "rationale": "Keeps an ambiguous reply within Vera’s supported scope."}
