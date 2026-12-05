# Demo rehearsal and judge Q&A

## Before the judges arrive

- Connect your own free-tier Gemini key and test it.
- Upload a real mixed-language voice note and a real handwritten shopping-list photo. Check the transcript, extracted JSON and confidence in Trace log.
- Import any supplied catalog, stock and customer data before the evaluation.
- Keep the app running and open the Inbox, Orders, Decisions and Trace log views once.
- Ensure the source commit is final and `git status --short` is empty.
- Do not commit or expose `.env` or your runtime database.

## Three-minute walkthrough

### 0:00–0:45 — Messy WhatsApp order

Explain: “This is our local WhatsApp-style inbox. The shop logic is real; automatic Meta delivery is not connected.”

Use Tariq's sample customer and send a voice note with rice, dedh dozen eggs and the milk from his previous order. Show the extracted transcript and structured JSON. Confirm the previous milk choice, then accept the available substitute with its exact price difference.

Using the sample seed prices, 2 kg Super Kernel rice + 1.5 dozen eggs + 1 Tarang pack totals Rs 1,450 after those choices. This number must come from the current catalog and may change with judge-supplied data.

### 0:45–1:20 — Confirmation and edit

Confirm the order, show deducted stock, and download a PDF. Ask to make the rice 5 kg and remove the eggs. Confirm the revised quote. Show the highlighted v2 invoice and restored egg stock.

Mark the order packed. Ask to deliver tomorrow. Show that the order remains unchanged while an owner decision is queued. Approve reopening and confirm the change.

### 1:20–2:15 — Guardrails

Use another conversation if needed. Send an unrealistic household quantity, repeat a message within two minutes, request credit from a new number, and report spoiled goods. Show one question at a time and the owner decision queue.

### 2:15–3:00 — Evidence and exports

Show the trace, current stock, daily ledger, English/Urdu PDF, and copyable WhatsApp confirmation. Explain that owner corrections are stored and used in later matches. Open Inventory and save an alias correction to demonstrate it.

## Questions every teammate should be able to answer

**Why not let the model calculate the bill?**
The model only extracts language. Decimal arithmetic in Python applies catalog prices, quantity conversions and discount thresholds. Its output cannot directly mutate stock, credit or approvals.

**What happens when stock changes between quote and confirmation?**
Confirmation rechecks live stock in the same SQLite write transaction that updates the order and ledger. A shortfall returns a new question; no stock is deducted.

**What if the price changes while the customer is deciding?**
The quote fingerprint changes and confirmation asks again. For later edits, unchanged confirmed lines retain their previous price while affected lines use current pricing.

**How do revisions avoid double billing?**
The engine applies old-versus-new stock deltas and sales/credit deltas rather than adding the entire invoice again. Versions retain line snapshots and diffs.

**What if the order is packed?**
The original remains untouched. An owner decision stores the proposed edit. Approval reopens it as a draft; customer confirmation is still required.

**How does customer memory work?**
The customer's phone identifies their previous confirmed order. History ranks ambiguous matches and fills explicit previous-order references, then asks for confirmation.

**How do you prevent duplicate orders?**
Normalized message text plus a media hash is checked against the same customer's previous order/edit messages for 120 seconds. This is exact duplicate detection, not a claim of semantic duplicate detection.

**What does “learning” mean here?**
An owner's corrected item alias is persisted as a catalog mapping. It is retrieved for future matching; the model itself is not retrained.

**What if AI is wrong or unavailable?**
Low confidence and missing money-affecting details trigger questions. Provider errors do not mutate orders. Offline text rules are visibly limited, and unavailable token usage is null rather than invented.

**Can this handle multiple stores in production?**
Not yet. It is a local single-shop prototype. Production needs authentication, isolated per-store records, normalized database tables, transport verification, privacy controls, and a verified WhatsApp integration.
