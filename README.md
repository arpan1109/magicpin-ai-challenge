# VeraForge — magicpin Vera AI Challenge

## Approach

VeraForge is a deterministic FastAPI merchant-engagement bot. It stores versioned category, merchant, customer, and trigger contexts in memory, then composes grounded WhatsApp-ready messages from the facts provided by the evaluator. The composer routes each trigger family to a category-aware template, uses real performance, offer, customer, and research details where available, and avoids inventing unsupported claims.

The API implements the required context, tick, reply, health, and metadata endpoints. It also supports teardown to clear in-memory test data after an evaluation run. Proactive messages are suppression-keyed to avoid repeats. Reply handling detects opt-outs, automated replies, action intent, and off-topic requests.

## Trade-offs

The composer is rule-based rather than an external runtime LLM. This makes output deterministic, fast, inexpensive, and resilient to API outages, but it is less flexible for unseen free-form phrasing. The routing layer includes a safe fallback for newly injected trigger shapes.

## Most valuable additional context

Fresh merchant conversation history, verified offer validity, capacity constraints, and customer consent/preferences would allow even more precise recommendations and follow-ups.

## Run locally

```powershell
pip install -r requirements.txt
uvicorn bot:app --host 127.0.0.1 --port 8080
```

Generate the 30 canonical submission messages:

```powershell
python preview_submission.py
```

## Deploy on Render

Push this folder to a private GitHub repository, then create a new **Blueprint**
on Render and select the repository. Render reads `render.yaml`, installs the
requirements, and starts the API. Once deployed, verify:

```text
https://YOUR-RENDER-URL/v1/healthz
https://YOUR-RENDER-URL/docs
```

Submit the public base URL (without `/docs`) in the challenge portal.
