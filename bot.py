                # The full grounded first-touch message is supplied as parameter 1.
                "template_params": [action["body"]],
            }
        )

        actions.append(action)
        sent_suppressions.add(suppression)
        conversation_messages[conversation_id].append(action["body"])

    return {"actions": actions}


@app.post("/v1/reply")
async def reply(body: ReplyBody) -> dict[str, Any]:
    message = body.message.strip()
    if not message:
        return {
            "action": "wait",
            "wait_seconds": 900,
            "rationale": "Received an empty reply; waiting for a meaningful response.",
        }

    history = conversation_messages[body.conversation_id]
    history.append(message)
    role = (body.from_role or "merchant").lower()
    actor = "customer" if role == "customer" or body.customer_id else "merchant"

    # Opt-outs and clear refusals always take precedence over positive keywords.
    if is_opt_out(message) or is_hard_no(message):
        return {
            "action": "end",
            "rationale": f"The {actor} declined or opted out; ending the conversation respectfully.",
        }

    if is_auto_reply(message):
        consecutive_auto_replies = 0
        for item in reversed(history):
            if is_auto_reply(item):
                consecutive_auto_replies += 1
            elif item != message:
                break
        if consecutive_auto_replies >= 2:
            return {
                "action": "end",
                "rationale": "Repeated automated replies detected; ending to avoid an unproductive loop.",
            }
        return {
            "action": "wait",
            "wait_seconds": 1800,
            "rationale": "Likely automated reply; waiting 30 minutes for a human response.",
        }

    if is_off_topic(message):
        return {
            "action": "end",
            "rationale": "The request is outside Vera's merchant-profile and engagement scope.",
        }

    if is_clear_yes(message):
        response = (
            "Absolutely. I'll move this into action mode and prepare the draft or checklist "
            "using the context already shared. If a detail needs changing, tell me and I'll adjust it."
        )
        history.append(response)
        return {
            "action": "send",
            "body": response,
            "cta": "open_ended",
            "rationale": f"The {actor} gave a clear positive signal; moving directly from qualification to action.",
        }

    if re.search(r"\b(later|tomorrow|busy|occupied|give me time|need time)\b", message.lower()):
        return {
            "action": "wait",
            "wait_seconds": 1800,
            "rationale": f"The {actor} indicated that now is not a good time; backing off for 30 minutes.",
        }

    response = (
        "Thanks for the context. I can help with the profile, offers, customer follow-ups, "
        "or the update I just shared. Which part would you like to work on first?"
    )
    history.append(response)
    return {
        "action": "send",
        "body": response,
        "cta": "open_ended",
        "rationale": f"The {actor}'s reply is not yet a clear yes or no; asking one focused follow-up.",
    }
