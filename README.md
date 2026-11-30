# SpendNudge

A spend-awareness agent for one person. Payment SMS from my bank are forwarded to a small local server, parsed, stored and checked against rules, and I get Telegram messages while I'm spending: a confirmation per payment, a question when the system is unsure, a nudge when a rule fires, and a daily report.

## The problem

I order food 1-2 times a day. Each order is Rs 150-600, so none of them feels big, and I only see the total when I check my balance around day 15-20, when it's too late to change anything. My bank shows "Zomato Rs 412", but nothing tells me how often, how late, or how close I am to my budget, and nothing speaks up while it's happening. Existing apps and trackers report after the fact. The gap is timing, not data.

What makes it harder than it looks:
- Every bank words its SMS differently, and merchant names are cryptic.
- OTPs, promos and autopay reminders look almost like payments.
- Not every debit is spending: paying a card bill or moving money to my own account would double count.
- The same payment can arrive twice (a repeated SMS, or an SMS plus a manual chat entry).
- It has to be zero effort, or I'd stop using it within a week.

## How it works

```mermaid
flowchart LR
  SMS[Bank SMS on iPhone] -->|Shortcut: POST + secret| W["/sms webhook<br/>dedupe, filter, redact, store"]
  Chat[Telegram chat<br/>'spent 120 on chai'] --> P
  W -->|202, then background| P[Parse -> kind -> review check]
  P --> A{Merchant known?}
  A -->|alias table| C[Category]
  A -->|unknown| L[Gemini: merchant name only<br/>-> one of 8 categories]
  L --> C
  L -->|fails or 'other'| R[Ask me on Telegram]
  C --> Rules[Rules: budget 50/80/100%,<br/>2nd food order, late night, large spend]
  Rules --> T[Telegram nudge]
  S[22:00 IST scheduler] --> Report[Daily report]
```

**The core rule: code makes every decision, and the LLM only names merchants.** Amounts (integer paise), OTP and promo filtering, dedupe, confidence, budgets and whether to alert are all deterministic code. The LLM is called only for a merchant the system hasn't seen. It receives only the merchant string, never the SMS, amount, account or balance, and must answer with one category from a fixed list. If it fails or isn't sure, I'm asked instead of it guessing, and my answer is remembered.

One process (FastAPI + Telegram bot + scheduler) and one SQLite file. Pure business logic in `src/spendnudge/domain/` has no I/O; the webhook, Telegram, Gemini and the database are adapters at the edges; `pipeline.py` runs one message end to end.

More detail: [`docs/architecture.md`](docs/architecture.md) (components, data flow, trust boundaries), [`docs/DESIGN.md`](docs/DESIGN.md) (key tradeoffs and failure handling), [`docs/spec.md`](docs/spec.md) (full spec).

## Run it in 5 minutes

No phone, Telegram bot or API key needed. Requires Python 3.11+.

```bash
git clone https://github.com/sakshisaarora/spendnudge.git
cd spendnudge
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                 # Windows: copy .env.example .env
```

In `.env`, set `WEBHOOK_SECRET` and `DEDUPE_HMAC_KEY` to random strings of 16+ characters:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Start the server, then send synthetic SMS from a second terminal:

```bash
uvicorn spendnudge.main:run --factory
python scripts/simulate_sms.py
```

The simulator posts 8 synthetic payments (ICICI, HDFC, a card bill, a refund, a salary credit, an unknown bank) and 6 failure cases (wrong secret, empty, oversized, OTP, duplicate), and checks each response. Results are stored in `data/app.db`.

Optional, to see the full experience:
- **Telegram:** set `TELEGRAM_BOT_TOKEN` (from @BotFather) and `TELEGRAM_CHAT_ID`. Without them, messages are logged instead of sent.
- **LLM:** set `LLM_API_KEY` (Google Gemini). Without it, every unknown merchant goes to review instead of being categorized.

### Other commands

| Command | What it does |
|---|---|
| `pytest -q` | 393 tests (unit + integration, fake LLM and notifier, no network) |
| `ruff check src tests eval scripts` | Lint (also runs in CI on Python 3.11 and 3.13) |
| `python scripts/demo_failures.py` | Replays 11 failure modes offline and prints how each is handled |
| `python -m eval.run_eval --no-llm` | Runs the 40-message eval without Gemini (drop `--no-llm` to use a real key). Rewrites `eval/RESULTS.md` |
| `python scripts/simulate_sms.py --text "..."` | Sends one custom SMS |

### Telegram commands

`/today` and `/month` (spend by category vs budget), `/budget 15000`, `/roast on|off` (playful wording), `/review` (re-ask the oldest open question). Typing "spent 120 on chai" logs a cash or missed payment.

### Live capture from an iPhone (optional)

An iOS Shortcuts personal automation triggers on incoming messages containing "debited", runs without asking, and POSTs the message text to the server's `/sms` URL with an `X-Webhook-Secret` header. A tunnel such as ngrok exposes the local server. The phone sends only the message text, so the bank is detected from the wording and the payment time is when the server received it.

## Results

Eval on 40 labelled synthetic messages (31 payments, plus OTP, promo and reminder look-alikes). Full output: [`eval/RESULTS.md`](eval/RESULTS.md).

| Metric | Result |
|---|---|
| Filter precision / recall | 31/31 / 31/31 |
| Parse accuracy (amount, direction, merchant) | 31/31 |
| Kind accuracy (spend, refund, income, transfer, card bill) | 30/31 |
| Category accuracy when decided automatically | 14/14 |
| **Silent errors** (wrong, and confirmed without asking) | **0** |
| Review rate (the cost of never guessing) | 10/31 (32%) |
| LLM | 12 calls, ~128 tokens in / 11 out, ~750 ms, free tier |

## Privacy and safety

- Account numbers, balances and OTP codes are redacted before anything is stored. Account digits are mapped to a label (e.g. `hdfc_savings`) in memory.
- The dedupe key is a keyed HMAC of the original text, so a stored value can't be confirmed by hashing a guessed SMS.
- Only merchant names are sent to the LLM. SMS and chat text are treated as untrusted input; the model is told the merchant is data, not instructions, and can only answer with one of 8 categories.
- The webhook requires a shared secret. Secrets live only in `.env`.
- All data in the repo, tests and eval is synthetic. The system never takes actions on any account.

## What's broken, and what I'd do next

- **SMS are lost while the laptop or tunnel is off.** The phone doesn't retry. Recovery today: replay with the simulator, or log it in Telegram chat. Next: a small always-on deploy.
- **Phone capture depends on keyword triggers.** A message without "debited" in it is never forwarded. Next: more triggers on the phone, with the server filter doing the real filtering.
- **The review rate is high (32%).** Half of those questions were unnecessary, e.g. some two-word shop names look like people's names. Next: tune the person-to-person check using the eval's unnecessary-review cases.
- **Card bills paid through apps like CRED count as spend** (the one kind mistake in the eval). Next: a known-biller list.
- **Time is when the SMS reached the server,** not when I paid.
- **Two different SMS for one payment** (bank and UPI app) are caught only when they share a reference number.
- **The eval set is synthetic.** Next: add real anonymized messages.
- Single user and single process, by design.

## Project layout

```
src/spendnudge/
  main.py, config.py, pipeline.py   webhook, settings, one message end to end
  domain/     pure logic: filters, redaction, dedupe, classify, rules, totals, templates (no I/O)
  parsers/    ICICI, HDFC, generic fallback, chat entries
  llm/        Gemini client, prompt, response schema
  storage/    SQLite schema and repository
  notify/     notifier interface and Telegram
  bot/        Telegram commands, chat logging, review buttons
  jobs/       retry sweep, alert resend, daily report
tests/        unit and integration tests, synthetic SMS fixtures
eval/         labelled dataset, runner, results
scripts/      SMS simulator, failure-mode demo
docs/         spec, architecture, design tradeoffs
```
