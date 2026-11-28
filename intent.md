# intent.md

> Why this project exists and what it must achieve. It does not prescribe architecture. Where options are listed, `spec.md` must choose one and justify it.

## 1. Context
I am a software engineer living in a PG (no kitchen) in Bengaluru, so most meals are ordered out: Zomato, Blinkit, Swiggy Bistro. This is my submission for Damco's "Build at Damco" assessment (FDE, Engineer track): pick a real problem I have personally experienced, build a system, push to a public repo, record a 5-10 minute video (problem framing, system design, tradeoffs, failure modes), then a code review and a 20-minute live discussion.

## 2. The problem
- I know my salary and roughly what I should spend, but I order out 1-2 times a day, plus Blinkit.
- Each order feels small (Rs 150-600), so I never feel the total.
- 15-20 days later I check my balance and am shocked.
- Bank/UPI apps show "Zomato Rs 412". Nothing shows frequency, late-night orders, fees, or progress against a budget, and nothing warns me WHILE I overspend.
- Every existing tool is retrospective (reports, charts). The gap is awareness and timing.

## 3. What we are solving
A **spend-awareness agent** that:
1. **Captures passively** (zero daily effort): payment SMS forwarded to a webhook. Manual chat logging ("spent 3000 on Zomato") covers cash and misses.
2. **Understands** each payment: amount, merchant, category, time, confidence.
3. **Asks when unsure** ("Rs 899 to XYZ, what was this?") and remembers my answer.
4. **Speaks up early** using deterministic rules: budget progress, second order in a day, late-night order, single large spend.
5. **Reports daily** on Telegram: today's total, top categories, month-to-date vs budget.
6. **Has a personality**: opt-in "roast mode" (playful, never about body or health). Rules decide WHEN to speak; the LLM decides only HOW to word it.

Scope is ALL spending, with food delivery as the primary lens. Primary value: spending awareness. Food-habit/nutrition insight is secondary and cut first.

## 4. Facts about my data
- Payments produce bank/UPI SMS with amount and merchant text, often cryptic (e.g. "BIRLA PAYMENTS"). No item-level detail.
- Zomato sends "order delivered" emails with invoices (optional enrichment). Blinkit and Bistro send nothing.
- Screenshot-after-every-payment was rejected: too much effort, I would abandon it. (A tradeoff to explain in the video.)
- Open: Android or iPhone (decides SMS forwarding method). **The design must work without live forwarding**, via a simulator and a paste/chat path.

## 5. Success criteria
1. Fake or real SMS in -> stored, categorized transaction -> Telegram reply, end to end.
2. A measured parse/categorization accuracy number on a test set of 30+ messages (own, anonymized).
3. A budget warning fires BEFORE month end, exactly once per threshold.
4. The system never silently guesses: low confidence goes to a review flow.
5. Every failure mode in section 8 is demonstrable on demand.
6. I can explain every file, table and decision in the live discussion.

## 6. Non-goals
Not a bill splitter or full finance app. No WhatsApp (needs business verification). No scraping apps or private APIs. No Gmail OAuth. No automated actions on any account. No medical or diet advice. Single user only. No web dashboard unless time remains.

## 7. Constraints
- About 2.5 days: Sat night to Tue, built by one person with AI assistance.
- Everything must run locally; a cloud deploy is a bonus, not a dependency.
- Privacy: only synthetic or anonymized data in the repo and video. Filter OTP and non-payment SMS. Never store balances or account numbers.
- Low cost: tiny LLM calls, cache merchant decisions, log cost per call.

## 8. Failure modes the design must handle
Duplicate SMS or SMS plus chat entry for the same payment; OTP or promo SMS reaching the webhook; unparseable bank format; unknown merchant; LLM timeout or invalid JSON; webhook without valid secret; refund/reversal; budget unset or changed mid-month; Telegram API failure while sending an alert (retry, no double-send); timezone edge (order at 11:58 PM IST).

## 9. Design principles
1. LLM for understanding messy text; code for money, budgets, dedupe, rules.
2. Honest uncertainty: every parse carries source, method and confidence.
3. Simplest thing that works. Every added component must survive "why did you need this?"
4. Make failure visible and demonstrable.
5. Intervene early. Timely feedback is the product.

## 10. Open questions for the spec (decide, justify, log in DECISIONS.md)
Stack and framework; schema (raw message separate from parsed transaction); dedupe key; parser registry vs LLM-first; confidence thresholds; review flow; alert dedupe; Telegram polling vs webhook; scheduler; eval method and test-set size; deployment; what is cut first.

## 11. What I want from Claude Code
Work in small phases. Before coding each phase, explain the plan in plain English. Record each design decision with alternatives and tradeoffs. Ask clarifying questions rather than assuming.
