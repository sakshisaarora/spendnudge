# spec.md

Turns `intent.md` into decisions. Where `intent.md` lists options, this file picks one.

## 1. Scope
One user. Captures payment SMS (ICICI, HDFC, plus a generic fallback) and chat entries, stores categorized transactions, sends rule-based nudges and a daily report on Telegram. Runs locally; phone forwarding goes through an iOS Shortcut and an ngrok static domain. A simulator covers tests, demos and offline periods.

Out of scope: WhatsApp, Gmail, scraping, screenshots, web dashboard, nutrition, any action on a financial account.

## 2. Stack
Python 3.11+, FastAPI, SQLite (WAL), APScheduler, python-telegram-bot (long polling), pytest, ruff. LLM: `gemini-3.5-flash-lite` (pinned) behind a thin client; Ollama optional offline fallback. No agent framework.

## 3. Ingestion
1. `POST /sms` with header `X-Webhook-Secret`. Missing or wrong secret: 401. Empty body: 400.
2. **Filter before storage.** OTPs, promotional messages and non-spend credits (salary, interest) are dropped and not stored. Only debits and refunds/reversals continue.
3. **Redact.** Balances and account/card numbers are removed before the raw text is stored.
4. **Raw store.** The redacted text goes into an immutable raw message table with receive time (UTC) and a hash of the normalized text.
5. **Parse.** The parser registry tries ICICI, then HDFC, then generic. The parser extracts amount (integer paise), direction, merchant string, reference number if present and the parser name. Amount and direction always come from regex, never the LLM.
6. **Resolve merchant.** Alias table first. Unknown merchants go to the LLM (merchant string only, category enum, temperature 0). The result is cached in the alias table as `llm`; a user correction overrides it as `user`.
7. **Store transaction** with `source` (sms | chat), `parse_method` (regex | llm | user), `confidence`, `status` (confirmed | needs_review | rejected), `parser`, linked raw message id.
8. **Evaluate rules and notify.**

Chat entries ("spent 3000 on Zomato") enter at step 5 with `source = chat`.

## 4. Categories
`food_delivery`, `eating_out`, `groceries`, `shopping`, `transport`, `bills`, `entertainment`, `other`, `card_bill_payment`, `self_transfer`.

`card_bill_payment` and `self_transfer` are recorded but excluded from totals, budgets, alerts and reports. Self-transfer is matched against the user's own names/VPAs in config.

## 5. Confidence and review
Confidence is set by the path taken, not by the model's own score (the model reports high confidence even when wrong).

| Path | Confidence | Status |
|---|---|---|
| Bank parser + known alias | 0.95 | confirmed |
| Bank parser + LLM category (not `other`) | 0.70 | confirmed, shown as "guessed" |
| User answer | 1.00 | confirmed |
| Any review trigger below | as above | needs_review |

Review triggers (deterministic): only the generic parser matched; merchant missing; person-to-person UPI; LLM returned `other`, timed out, or gave invalid output after bounded retries; near-duplicate (section 6).

Review flow: the bot asks "Rs 899 to XYZ, what was this?" with category buttons. The answer updates the transaction and the alias table, so the same merchant is automatic next time.

`needs_review` amounts count toward totals and alerts, because the amount is reliable even when the category is not. They appear as "unreviewed" until answered.

## 6. Dedupe
| Tier | Key | Action |
|---|---|---|
| Exact | Hash of normalized SMS text (unique) | Drop silently |
| Reference | UPI/bank reference number (unique when present) | Drop silently |
| Near-duplicate | Same amount + direction + merchant within 2 min of receive time, or SMS vs chat entry with the same amount on the same IST day | Store as `needs_review`, ask "keep both?" |

Certain duplicates are dropped; probable ones are asked about, never merged on a guess.

## 7. Refunds
A refund/reversal SMS is stored as a negative-amount transaction. It is linked to the original when amount and merchant match within 30 days; otherwise it stays unlinked and still reduces that category's total.

## 8. Rules and alerts
All rules are deterministic code. The LLM only words the message, with a template fallback.

- Monthly budget thresholds: 50%, 80%, 100%.
- Second `food_delivery` order in the same IST day.
- Late-night order: 23:00 to 04:00 IST.
- Single spend of Rs 1000 or more.

Each alert has a unique key (rule + period + threshold) in a sent-alerts log, so it fires at most once. The alert is logged as pending before sending and marked sent after Telegram confirms. A failed send is retried; the unique key prevents a double send.

Budget unset: no budget alerts, and the report says "no budget set". Budget changed mid-month: thresholds are re-checked against the new amount; thresholds already sent this month are not resent.

## 9. Daily report
Sent at 22:00 IST (before the late-night window, so it can still nudge). Contents: today's total, top categories, month-to-date vs budget, count of items awaiting review. Roast mode is opt-in (`/roast on|off`, default off), playful, never about body or health.

## 10. Time and money
Money is integer paise. Timestamps are stored in UTC; "today", "month" and "late night" are computed in Asia/Kolkata. A payment at 23:58 IST belongs to that IST day.

## 11. LLM usage
- Input: merchant string only. Never full SMS, amounts, balances or account numbers.
- Output validated against a JSON schema with a category enum.
- Timeout, bounded retries with backoff (the free tier returns 429 under bursts). If retries run out, the transaction goes to review; it is never lost and never guessed.
- Every call is logged: model, tokens, cost, latency, outcome.
- SMS and chat text are untrusted. The merchant string is passed as data, not as instructions; the enum output limits what an injected message can achieve.

## 12. Telegram
Long polling. Notifier behind an interface. Commands: `/budget <amount>`, `/today`, `/month`, `/roast on|off`. Category buttons for review. Only the configured chat id is answered.

## 13. Evaluation
Eval set of 30+ anonymized and synthetic messages with expected fields. One command reports parse accuracy, category accuracy, review rate and cost per message, broken down by parser. Calls are throttled to stay under the rate limit.

## 14. Deployment
Local process plus ngrok static domain. A cloud deploy is optional and the first thing cut.

## 15. Cut order
Deploy, Docker/CI, per-category budgets, Zomato email enrichment, nutrition, LLM wording for roast (templates stay).
Never cut: dedupe, review flow, failure handling, eval number.

## 16. Failure modes covered
| Failure | Handling |
|---|---|
| Duplicate SMS, or SMS plus chat | Section 6 |
| OTP/promo reaches webhook | Filtered before storage |
| Unparseable bank format | Generic parser, review; raw kept for re-parse |
| Unknown merchant | LLM with fixed confidence, or review |
| LLM timeout or invalid JSON | Retries, then review |
| Missing/wrong webhook secret | 401 |
| Empty body | 400 |
| Refund/reversal | Linked negative (section 7) |
| Budget unset or changed | Section 8 |
| Telegram send failure | Pending log, retry, unique key |
| 23:58 IST order | IST bucketing (section 10) |
