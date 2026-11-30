# Design: key tradeoffs and failure handling

How the main decisions were made: what I chose, what I rejected, and what would change my mind. Component and data-flow diagrams are in [`architecture.md`](architecture.md); the full spec is in [`spec.md`](spec.md).

## Principles

1. **LLM for understanding, code for decisions.** Money, dedupe, budgets, thresholds and alerts are deterministic code.
2. **Never guess silently.** When the evidence is weak, ask the user, and remember the answer.
3. **Simplest thing that works.** Every component must survive "why did you need this?"
4. **Make failure visible.** Every failure ends in an explicit state, never a lost payment.

## Key decisions

### 1. Capture: forward the bank SMS automatically
- **Chose:** an iOS Shortcuts automation that POSTs each payment SMS to a webhook, plus manual chat logging in Telegram as the fallback.
- **Over:** a screenshot after every payment (an extra step each time, which I'd abandon); Gmail OAuth (only one of my three food apps sends emails; restricted scopes need verification); scraping apps (fragile, against terms); WhatsApp (needs business verification).
- **Cost:** no item-level detail, and capture only works while the server and tunnel are up.
- **Revisit if:** SMS forwarding proves unreliable; then the chat path becomes primary.

### 2. The LLM only names unknown merchants
- **Chose:** bank parsers (regex) for amount, direction, merchant and reference. An alias table for known merchants. Gemini only for unknown merchants, receiving the merchant string alone and returning one category from a fixed enum (JSON schema, temperature 0, 6 few-shot examples).
- **Over:** LLM-first parsing of the full SMS.
- **Why, measured before building:**

  | Run | Input | Result |
  |---|---|---|
  | Local 3B model | Full SMS (13 messages) | 1/13 categories right, 25.5 s per SMS, 0.95-1.0 confidence while wrong, called an OTP a payment |
  | Local 3B model | Merchant only (18) | 11/18 (61%), 4.9 s warm |
  | Gemini flash-lite | Merchant only (same 18) | 17/18 (94%), ~0.8 s; the one miss answered "other", which goes to review |

  I set the bar (80% accuracy, under 5 s) before running. The model's own confidence was useless, so it's ignored.
- **Cost:** a hosted dependency and free-tier rate limits (a real 429 was seen in testing, hence bounded retries). On the free tier inputs may be used by the provider, which is acceptable because only business names are sent.
- **Revisit if:** a local model clears 80% in under 5 s.

### 3. Confidence comes from the path, not the model
- **Chose:** bank parser + known merchant = high (plain confirmation). Bank parser + LLM category = medium, shown as "guessed". Generic parser, missing merchant, person-to-person, LLM failure or "other", or a possible duplicate = low, and the user is asked with buttons.
- **Over:** trusting the model's self-reported confidence (measured as unreliable above).
- **Cost:** a 32% review rate in the eval, about half of it unnecessary. In exchange, zero silent errors.
- **Revisit if:** the review rate stays high in real use; tune the triggers using the eval's unnecessary-review cases.

### 4. Ask, don't guess, for payments to people
- **Chose:** a UPI ID with no payment-gateway marker, or a 2-4 word personal name, is treated as person-to-person and always asked about. Its alerts are held until answered, because it might be my own transfer.
- **Over:** letting the LLM guess a category for a person's name.
- **Cost:** some two-word shop names are asked about. One tap saves the answer, so each payee is asked once.

### 5. Three tiers of dedupe
- **Chose:** (1) exact: a keyed HMAC of the original text, unique in the database, dropped silently. (2) reference: the same UPI reference number, dropped silently. (3) probable: an SMS and a chat entry with the same amount on the same day are stored and the user is asked "same payment?".
- **Over:** "same amount within one minute is one payment" (my first proposal). Rejected because two real Rs 20 teas a minute apart would silently merge, and an SMS and a chat entry hours apart would be missed.
- **Cost:** an occasional extra tap. Nothing is ever merged on a guess.
- **Revisit if:** tier-3 questions become frequent noise.

### 6. Only real spending counts
- **Chose:** every debit and credit gets a kind. Spend counts; refunds reduce it; card bill payments, transfers to my own names or UPI IDs, and income are recorded but never counted.
- **Why:** paying a card bill would otherwise count every card purchase twice.
- **Cost:** card-bill detection is by wording, so a bill paid through a third-party app can be missed (one kind error in the eval).

### 7. Store first, answer fast, process in the background
- **Chose:** the webhook checks the secret and size, computes the dedupe key, filters, redacts and stores, then replies 202 within milliseconds. Parsing, the LLM and Telegram run in a background task; a status column plus a retry sweep recovers anything stuck.
- **Over:** synchronous processing (the phone automation would wait on the LLM and Telegram, and a timeout could strand a message); a job queue such as Celery and Redis (extra infrastructure for one user).
- **Cost:** a crash mid-processing leaves a message `received` until the sweep picks it up (every minute, after 5 minutes).

### 8. Alerts: deterministic rules, unique keys, at-least-once delivery
- **Chose:** four rules in pure code (budget 50/80/100%, second food order per IST day, late-night food order, single spend of Rs 1,000 or more). Each alert has a unique key (e.g. `budget_threshold:2026-11:50`), so re-running rules never creates a second alert. Alerts are stored as pending, then sent outside the database transaction; a failed send is retried by a resend job for up to an hour. Wording comes from templates; roast mode only changes the wording.
- **Over:** exactly-once delivery (impossible without an idempotency key on Telegram's side); LLM-written alerts (cut for v1; templates are predictable and testable).
- **Cost:** a crash between Telegram accepting a message and it being marked sent can repeat one nudge. A repeated nudge is better than a missed budget warning.
- **Also:** a nudge more than 60 minutes after the payment arrived is skipped as noise; the payment still appears in the daily report.

### 9. One process, one SQLite file
- **Chose:** one FastAPI process that also runs the Telegram bot (long polling) and the scheduler; SQLite in WAL mode.
- **Over:** Postgres, separate worker and bot processes, a Telegram webhook.
- **Why:** one user and a few hundred rows a month; zero operations, easy to test and inspect. Long polling needs no second public URL.
- **Cost:** a crash takes down the webhook, bot and scheduler together. The status columns mean nothing is lost, and restarting resumes.
- **Revisit if:** multiple users, concurrent writers, or a hosted deploy that needs separate workers.

### 10. Money and time
- **Chose:** integer paise for money. Timestamps stored in UTC and bucketed in IST. Rules use the time the message was received, not when it was processed, so a retried 11:58 PM order stays in the right day.
- **Over:** floats (rounding errors); processing time (a retry after midnight would move the order to the next day).
- **Revisit if:** the phone starts sending the SMS timestamp; then that becomes the payment time.

## Designed, then simplified for v1

| Full design | v1 ships | Why it was safe to simplify |
|---|---|---|
| Pair a debit and credit across my own accounts within 10 minutes | Own names and UPI IDs from config, plus a "my own transfer" button | Covers my real transfers; the button covers the rest |
| Link a refund to its original payment | An unlinked negative amount in the category | Month totals are still right |
| Near-duplicates between two SMS (bank and UPI app) | Exact hash and reference number; near-duplicates only for SMS vs chat | Most duplicate pairs share a reference number |
| Hourly retry of failed LLM categorization | Stays in review for me to answer | Never lost, just asked |
| LLM-written messages | Templates | Predictable and testable |

These were cut to protect what must not fail: dedupe, the review flow, failure handling and the eval.

## Failure handling

| Failure | What the system does |
|---|---|
| Wrong or missing webhook secret | 401, nothing stored |
| Empty, oversized (over 2 KB) or non-UTF-8 body | 400 or 413, nothing stored |
| Same SMS twice | Same HMAC key: 200 duplicate, one transaction |
| Same payment, different wording | Same UPI reference: marked duplicate |
| SMS plus a chat entry for one payment | Stored and asked "same payment?" |
| OTP or promo | Filtered (OTP checked first, so an OTP quoting an amount is still an OTP), code redacted, kept as a redacted record to measure the filter |
| Unknown bank format | Generic parser reads the amount and direction; sent to review |
| Unknown merchant | Gemini category, shown as "guessed", saved as an alias |
| LLM rate-limited, down or timing out | Up to 3 retries with backoff (or Retry-After), then review; the payment is stored |
| LLM returns invalid output | Schema check fails: review, no retry (temperature 0 would repeat it) |
| Hostile SMS (prompt injection) | Only the merchant string is sent, labelled as untrusted data, and the answer is limited to 8 categories |
| Refund | Negative amount; the month total nets it |
| Budget unset or changed mid-month | No budget alert when unset; after a change, thresholds already sent are not repeated |
| Telegram down while sending an alert | Alert stays pending; the resend job retries it after 2 minutes, then every minute for up to an hour |
| Crash mid-processing | Message stays `received`; the retry sweep reprocesses it (up to 5 attempts) |
| Order at 11:58 PM IST | Counted in that IST day and that night's late-night window |
| Laptop or tunnel off | The SMS is lost; the phone doesn't retry. Recovery: replay with the simulator or log via chat |

`python scripts/demo_failures.py` replays 11 of these offline and prints the result of each.
