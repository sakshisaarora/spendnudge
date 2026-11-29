# spec.md

Turns `intent.md` into decisions. Where `intent.md` lists options, this file picks one. Sections describe v1 behaviour; parts designed but deferred are listed in section 17.

## 1. Scope
One user. Captures payment SMS (ICICI, HDFC, plus a generic fallback) and chat entries, stores categorized transactions, sends rule-based nudges and a daily report on Telegram. Runs locally; phone forwarding goes through an iOS Shortcut and an ngrok static domain. A simulator covers tests, demos and offline periods.

Out of scope: WhatsApp, Gmail, scraping, screenshots, web dashboard, nutrition, any action on a financial account.

## 2. Stack
Python 3.11+, FastAPI, SQLite (WAL), APScheduler, python-telegram-bot (long polling), pytest, ruff. LLM: `gemini-3.5-flash-lite` (pinned) behind a thin client; Ollama optional offline fallback. No agent framework.

## 3. Ingestion
1. `POST /sms`, `text/plain` body up to 2 KB, header `X-Webhook-Secret`. 401 missing/wrong secret; 400 empty body; 413 too large. 200 `{"status": "duplicate", "message_id": n}` when the same text already arrived; otherwise 202 `{"status": "received" | "filtered", "message_id": n}`.
2. **In memory, before anything is written:** compute the dedupe hash (section 6) from the original text; detect OTP/promo; map account/card digits to own-account labels from config.
3. **Redact** account/card numbers, balances and OTP codes, replaced by tokens (`[ACCT]`, `[BAL]`, `[CODE]`) so the text still parses. Only account-shaped patterns (`XX1234`, `A/c *1234`, card formats) are masked, never bare numbers, so amounts and the 12-digit UPI reference survive in both SMS and chat text.
4. **Store the redacted message** (immutable) with `received_at` (UTC), dedupe hash, account label and status: `filtered` with reason `otp` | `promo` (kept only to measure filter precision; never becomes a transaction), or `received`.
5. **Reply and continue in the background.** Status moves to `processed`, `failed`, or `duplicate` (reference number already stored); the scheduler retries failed or stuck messages.
6. **Parse** the redacted text: the registry tries ICICI, then HDFC, then generic, extracting amount (integer paise), direction, merchant, reference number and parser name. Amount and direction always come from regex, never the LLM.
7. **Classify kind** (section 4).
8. **Resolve category** for `spend` and `refund`: alias table first, LLM for unknown merchants (merchant string only, category enum, temperature 0). The result is cached as `llm`; a user correction overrides it as `user`.
9. **Store the transaction**, one per message, with `source` (sms | chat), `kind`, `parse_method` (regex | llm | user), `confidence`, `status` (confirmed | needs_review | rejected), `parser`, `account_label`, message id.
10. **Evaluate rules and notify** (section 8).

Chat entries ("spent 3000 on Zomato") enter at step 6 with `source = chat`.

`parse_method` records how the category or kind was decided: `regex` (code, including a known alias and chat parsed by code), `llm`, or `user` (a review answer, which also sets confidence to high). Amount and direction are always regex.

## 4. Kinds and categories
Kind, for every debit and credit, decided at classification time:

| Kind | v1 rule |
|---|---|
| `self_transfer` | Debit to, or credit from, an own name/VPA in config |
| `card_bill_payment` | Matches card-bill wording ("credit card", "card bill", "CC payment", "received on your ... card") on either the bank side or the card side |
| `refund` | Credit with refund/reversal wording |
| `income` | Any other credit |
| `spend` | Any other debit |

Only `spend` minus `refund` counts toward totals, budgets, alerts and reports; the other kinds are recorded for audit.

Category, for `spend` and `refund` only: `food_delivery`, `eating_out`, `groceries`, `shopping`, `transport`, `bills`, `entertainment`, `other`.

## 5. Confidence and review
Confidence is a label derived from the path taken, not the model's own score (the model reports high confidence even when wrong).

| Path | Confidence | Status |
|---|---|---|
| Bank parser + known alias, or user answer | high | confirmed |
| Bank parser + LLM category (not `other`) | medium | confirmed, shown as "guessed" |
| Any review trigger below | low | needs_review |

Review triggers (deterministic): only the generic parser matched; merchant missing; person-to-person UPI debit not to an own name/VPA; LLM returned `other`, was unavailable, or gave invalid output; near-duplicate (section 6). A row stores one `review_reason`; `possible_duplicate` wins, and after "two payments" the other triggers are re-checked.

Review flow: the bot asks "Rs 899 to XYZ, what was this?" with category buttons, plus "my own transfer" for person-to-person debits. The answer updates the transaction and the alias table, so the same merchant is automatic next time.

`needs_review` amounts count toward totals and budgets, because the amount is reliable even when the category is not. They appear as "unreviewed" until answered.

## 6. Dedupe
| Tier | Key | Action |
|---|---|---|
| Exact | HMAC-SHA256 of the normalized original text (unique) | Drop silently |
| Reference | 12-digit UPI reference, unique across banks and apps (shorter bank-internal refs are not stored) | Message marked `duplicate`, no transaction |
| Near-duplicate | SMS vs chat entry, see below | Store as `needs_review`, ask "keep both?" |

The exact hash is computed in memory before redaction, keyed with `DEDUPE_HMAC_KEY` from `.env`. Hashing the redacted text would collapse two real same-amount payments whose only difference is a redacted field; the key stops anyone with the database from confirming a guessed SMS by hashing it.

Near-duplicate (v1): a chat entry and an SMS transaction match when `amount_paise` and `direction` are equal and they fall on the same IST date. Nothing is merged automatically: the newer row is stored with `review_reason = possible_duplicate` and `duplicate_of = <earlier id>`, and both count until answered. "Same payment" marks the newer row `rejected` (removed from totals; not restorable in v1); "two payments" marks it `confirmed`.

Certain duplicates are dropped; probable ones are asked about, never merged on a guess.

## 7. Refunds
A refund/reversal is stored as kind `refund` with a negative amount. In v1 it is not linked to the original payment; it reduces its category's total.

## 8. Rules and alerts
All rules are deterministic code.

- Monthly budget thresholds: 50%, 80%, 100%.
- Second `food_delivery` order in the same IST day.
- Late-night order: 23:00 to 04:00 IST.
- Single spend of Rs 1000 or more.

**When rules run.** After a transaction is stored, and again whenever its category or kind changes (review answer or correction). Re-runs are safe because of alert keys. Alerts already sent are never retracted.

**When a real-time alert is allowed.**
- Deferred while the transaction is a person-to-person debit awaiting review, because it may turn out to be a self-transfer. Rules re-run when the review is answered.
- Suppressed when processing happens more than 60 min after `received_at` (a stale nudge is noise); the transaction still appears in the daily report. A budget threshold skipped this way fires on the next on-time transaction, since its alert key was never created.

**Delivery.** Each alert has a unique key (rule + period + threshold), so a rule creates it at most once. Delivery is **at least once**: the alert is logged as pending, sent, then marked sent, and the scheduler resends pending alerts. A crash after Telegram accepts but before "mark sent" can deliver it twice, because Telegram has no idempotency key. That is acceptable: a repeated nudge is a minor annoyance, a missed budget warning defeats the product.

Budget unset: no budget alerts, and the report says "no budget set". Budget changed mid-month: the new amount applies from the next check; thresholds already sent this month are not resent.

Message wording uses templates (gentle or roast).

## 9. Daily report
Sent at 22:00 IST (before the late-night window, so it can still nudge). Contents: today's total, top categories, month-to-date vs budget, count of items awaiting review. Roast mode is opt-in (`/roast on|off`, default off), playful, never about body or health.

## 10. Time and money
Money is integer paise. Timestamps are stored in UTC; "today", "month" and "late night" are computed in Asia/Kolkata. Rules use `received_at`, not processing time, so a retried message keeps its original IST day; a payment received at 23:58 IST belongs to that day. Chat entries use the Telegram message date.

## 11. LLM usage
- Input: merchant string only. Never full SMS, amounts, balances or account numbers.
- Output validated against a JSON schema with a category enum.
- Transient failures (429, 5xx, timeout, connection error): up to 3 retries with exponential backoff; if exhausted, `needs_review` with reason `llm_unavailable` and the user is asked.
- Invalid output (fails the schema or category outside the enum): not retried, since temperature 0 would repeat it; `needs_review` with reason `llm_invalid`.
- Either way the transaction is stored; it is never lost and never guessed.
- Every call is logged: model, tokens, cost, latency, outcome.
- SMS and chat text are untrusted. The merchant string is passed as data, not as instructions; the enum output limits what an injected message can achieve.

## 12. Telegram
Long polling. Notifier behind an interface. Commands: `/budget <amount>`, `/today`, `/month`, `/roast on|off`. Category buttons for review. Only the configured chat id is answered.

## 13. Evaluation
Eval set of 30+ anonymized and synthetic messages with expected fields, including OTP/promo look-alikes that are real payments. One command reports filter precision and recall, parse accuracy, kind accuracy, category accuracy, review rate and cost per message, broken down by parser. Calls are throttled to stay under the rate limit.

## 14. Deployment
Local process plus ngrok static domain. A cloud deploy is optional and the first thing cut.

## 15. Cut order
Deploy, Docker/CI, per-category budgets, Zomato email enrichment, nutrition, then the deferred items in section 17.
Never cut: dedupe, review flow, failure handling, eval number.

## 16. Failure modes covered
| Failure | Handling |
|---|---|
| Duplicate SMS, or SMS plus chat | Section 6 |
| OTP/promo reaches webhook | Stored redacted as `filtered` with reason; never a transaction |
| Unparseable bank format | Generic parser, review; redacted message kept for re-parse |
| Unknown merchant | LLM (medium confidence), or review |
| LLM 429 or timeout | Backoff retries, then review |
| LLM invalid JSON | Straight to review |
| Crash during background processing | Message stays `received`/`failed`; sweep retries; one transaction per message |
| Missing/wrong webhook secret | 401 |
| Empty or oversized body | 400 / 413 |
| Refund/reversal | `refund` kind, negative amount (section 7) |
| Card bill or self-transfer | Excluded kinds (section 4) |
| Person-to-person debit that may be a self-transfer | Review with "my own transfer"; alerts deferred until answered |
| Message processed long after arrival | No real-time alert after 60 min; daily report |
| Budget unset or changed | Section 8 |
| Telegram send failure | Pending log, resend sweep, unique key |
| 23:58 IST order | IST bucketing (section 10) |

## 17. v1 simplifications (designed, deferred)
Each item has a design; v1 ships the simpler rule shown. Built only if time remains, in this order.

| Deferred design | v1 instead |
|---|---|
| Self-transfer pairing: debit and credit of the same amount within 10 min, both on own-account labels | Own name/VPA list at classification; "my own transfer" review button |
| Refund linking to the original payment (amount + merchant within 30 days) | Unlinked negative in the category |
| Near-duplicate between SMS messages (same amount, direction, merchant within 120 s) | Exact hash and reference number for SMS; near-duplicate only SMS vs chat |
| Hourly job retrying `llm_unavailable` categorization | Stays in review; the user answers |
| Immediate threshold re-check when the budget changes | New budget applies from the next check |
| LLM wording for roast and gentle messages | Templates |
