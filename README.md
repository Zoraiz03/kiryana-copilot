# Kiryana Copilot

A local WhatsApp-style ordering desk for a kiryana/wholesale shop. Customers send messy text, voice notes, and shopping-list photos; the owner sees clear orders, live stock, and decisions requiring approval.

Built for HackShpere Round 2 at COMSATS University Attock.

## Run on your laptop

Requires Python 3.11 or newer (tested with Python 3.12).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. On the original Mac, double-click `run.command` after dependencies are installed. If port 8000 is already running, use that existing app rather than starting another copy.

`requirements.lock.txt` records the versions used in validation; `requirements.txt` provides compatible dependency ranges.

## Enable real language, voice and image extraction

1. Create a Gemini API key at https://aistudio.google.com/apikey using a project eligible for the free tier.
2. In **Setup & imports**, enter the key and model, save, then click **Test connection**.
3. The default model is `gemini-3.5-flash`. Model availability and free-tier quotas vary; change it in Setup if your project needs a different supported model.
4. Upload an actual voice note or handwritten image to validate multimodal performance with your key before judging.

The server stores credentials in an ignored local `.env` file with owner-only filesystem permissions. Environment variables `GEMINI_API_KEY` and `GEMINI_MODEL` override that file. Credentials are never returned in state, traces, or exports. Messages/media and relevant shop context are sent to Google when Gemini is enabled. Google free-tier data handling and quotas apply; see https://aistudio.google.com/docs/pricing.

Without a key, the interface explicitly shows **Limited text mode**. The fallback is a generic alias/number parser, not an LLM. It cannot transcribe audio or read photos, and broad natural-language understanding is not claimed. API failures are reported without inventing extraction results or token usage.

## Features

- Text, voice recording/upload, and photo upload (15 MB maximum; recording capped at 60 seconds).
- Structured extraction: item, quantity, unit, brand, confidence, language, intent and previous-order references.
- Decimal arithmetic for unit normalization, bulk pricing, invoices, inventory and credit.
- Catalog aliases, fuzzy matching, semantic SKU hints, customer history, and persistent owner corrections.
- One clarification at a time for missing quantities, units, uncertain readings, price-changing ambiguity and substitutes.
- Live stock recheck at confirmation. A quote does not reserve stock; confirmation atomically deducts it.
- Revisions with affected-line changes, stock restoration, credit ledger deltas and highlighted invoice changes. Unedited lines retain their confirmed unit prices.
- Packed orders cannot silently change; the owner must approve reopening, followed by customer confirmation.
- Exact repeated-message detection per customer within 120 seconds, quantity sanity checks, credit-limit enforcement and complaint routing.
- Owner order board, decision queue, low-stock indicators, sales summary and saved alias corrections.
- Downloadable English/Urdu PDF invoices using an included OFL-licensed Arabic font.
- Stock, daily sales and customer credit CSV exports; full trace JSON export.
- WhatsApp share links and copyable confirmation text.

## WhatsApp delivery

When an order is confirmed (or a confirmed order is revised), the final grocery list is generated as a PDF and sent to the customer through the **Meta WhatsApp Cloud API**.

Setup: put `WHATSAPP_TOKEN` and `WHATSAPP_PHONE_NUMBER_ID` in `.env` (see `.env.example`). Without them the app still works and shows "WhatsApp not connected"; the manual "Share on WhatsApp" link remains.

Handled cases (shown on the order panel, with a Retry button, and recorded in Traces):
- **Invalid number** (not E.164, or a malformed Pakistani mobile): rejected locally, nothing is sent.
- **Number not on WhatsApp** (Meta error 131026, reported synchronously or via webhook): marked `not_on_whatsapp`; the order stays confirmed and the PDF can still be downloaded.
- Test-mode recipient not allow-listed, 24-hour window closed, rate limits, expired token, timeouts: each gets a specific message; retryable ones can be retried.
- Each confirmed revision is sent at most once automatically; resends are manual.

Optional webhook `/webhooks/whatsapp` (needs `WHATSAPP_APP_SECRET` and `WHATSAPP_VERIFY_TOKEN`, plus a public tunnel) receives asynchronous failures and delivered/read receipts. It verifies Meta's HMAC signature. Inbound customer messages are still entered through the demo inbox.

## Architecture

```text
Browser inbox / uploads
        |
FastAPI /api/chat
        |
Gemini extraction (or explicitly labeled local text parser)
        |
Deterministic engine
  normalize -> match/history -> one question -> risk/stock/credit
        |
SQLite write transaction
  order revision + inventory delta + credit delta + ledger
        |
Owner dashboard / invoice / confirmation / CSV / trace
```

- `app/language.py`: provider call, constrained JSON schema, local fallback.
- `app/engine.py`: deterministic business rules and order state transitions.
- `app/store.py`: persisted state in SQLite with `BEGIN IMMEDIATE` write transactions.
- `app/main.py`: API, uploads, data import/export, local settings.
- `app/invoices.py`: bilingual PDF generation and revision highlights.
- `static/`: framework-free responsive interface.
- `data/`: editable catalog and customer seed records from the brief, with extra language aliases.
- `tests/`: isolated engine and API tests; fixtures are not used as runtime answer lookups.

State is a JSON document inside a SQLite row, chosen to keep the two-hour implementation inspectable. Mutations are atomic but serialize; this is a single-shop local prototype, not a horizontally scaled production service. Model requests are serialized locally to preserve chat order. The server binds to loopback and rejects foreign hosts and cross-origin writes. There is no multi-user authentication, so do not expose it directly to the internet.

## Input files and judge data

Use **Setup & imports** to import JSON arrays shaped like `data/catalog.json` or `data/customers.json`. Matching SKUs/phone numbers are updated and other records are preserved. New products and prices do not require source-code changes. Input data is validated before the transaction commits.

Catalog prices and stock are authoritative input values, not hardcoded answer tables. Stock in an import is the currently available quantity (already excluding any existing reservations). Import judge data before starting the evaluation. Avoid replacing customer balances halfway through active credit orders.

Money and quantity fields are decimal strings. Supported base units are `kg`, `dozen`, `pack`, and `piece`. Common local inputs normalize to those units; unsupported combinations trigger clarification. Thresholds are general policies: household mass above 50 kg, eggs above 10 dozen, other household quantities above 100 units, or wholesale quantities above 10,000 units need confirmation. Every over-limit credit request needs approval. New customers start with a zero credit limit.

The stock engine deducts on confirmation, not on delivery. Sales are confirmed-order totals adjusted by revision deltas. CSV sales export defaults to the current Asia/Karachi date; pass `?date=YYYY-MM-DD` for another day. Customer credit export is the current outstanding balance snapshot. Partial payments and refunds are outside this prototype.

## Validation

```bash
python -m pytest -q
node --check static/app.js
```

Tests cover: mixed order/memory/substitution, unit normalization, bulk thresholds, price ambiguity, wrong quantities, duplicate messages, new-customer credit, existing credit limits, stock races, repeated confirmations, packed edits, cancelled draft edits, approval invalidation, unchanged-line pricing, unseen catalog records, malformed numbers, transaction rollback, PDF generation, HTTP workflows, imports, missing-key media behavior, and origin protection.

Real Gemini transcription/OCR accuracy requires a live key and representative audio/images. Unit/API tests do not pretend to establish model accuracy.

## Three-minute demo

See `DEMO.md` for the walkthrough and architecture questions. Use real voice/photo inputs with the model connected; never present local text mode as multimodal AI.

## Submission

The repository intentionally excludes `.env`, runtime database/customer messages, virtual environments, generated invoices and temporary files. Only source, tests, sample seed data and the licensed font should be committed.

The brief has conflicting cutoff times (1:15 PM in the schedule, 1:25 PM in the disqualification note). Confirm the actual cutoff with organizers and stop changes at their announced freeze. Before submission run tests, commit final changes, and record:

```bash
git status --short
git log -1 --format=%H
```

## Font license

Noto Naskh Arabic is distributed under the SIL Open Font License. See `assets/OFL.txt`.

## Public deployment (Render)

The app refuses non-local hosts unless `KIRYANA_PUBLIC=1` and `KIRYANA_ACCESS_PASSWORD` (8+ characters) are set; it then requires that password via HTTP Basic auth (any username). `/healthz` and the Meta webhook `/webhooks/whatsapp` stay open (the webhook verifies Meta's signature). `render.yaml` defines a Docker web service with a 1 GB persistent disk at `/data` for the SQLite database. Set the secret variables (Gemini and WhatsApp keys) in the Render dashboard, then point the Meta webhook to `https://<your-service>.onrender.com/webhooks/whatsapp`.

### GitHub Codespaces

Add the secrets listed in `.devcontainer/devcontainer.json` (at minimum `KIRYANA_ACCESS_PASSWORD`) under GitHub → Settings → Codespaces → Secrets, scoped to this repo. Create a Codespace; the app starts on port 8000. In the **Ports** tab, right-click port 8000 → **Port Visibility → Public**, then open the forwarded URL and log in with the password (any username). The URL only works while the Codespace is running.
