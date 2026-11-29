# Eval results

Run 2026-11-29 17:39 IST, model `gemini-3.5-flash-lite`, 40 messages (31 payments). Produced by `python -m eval.run_eval`.

| Metric | Result |
|---|---|
| Filter precision (kept messages that are payments) | 31/31 (100%) |
| Filter recall (payments that were kept) | 31/31 (100%) |
| Parse accuracy (amount, direction, merchant) | 31/31 (100%) |
| Kind accuracy (spend, refund, income, transfer, card bill) | 30/31 (96%) |
| Category accuracy when decided automatically | 14/14 (100%) |
| Category coverage (decided without asking) | 14/19 (73%) |
| Silent errors (confirmed without asking, wrong) | 0 |
| Review rate | 10/31 (32%) |
| Review decision matches the label | 26/31 (83%) |
| LLM calls (outcomes) | 12 (ok 12) |
| Tokens per successful call | 128 in / 11 out |
| Cost | 0 micro-USD total, 0.0 per message |
| Average LLM latency (successful calls) | 750 ms |

## By parser

| Parser | Payments | Parse ok | Kind ok | Sent to review |
|---|---|---|---|---|
| icici | 9 | 9 | 9 | 3 |
| hdfc | 18 | 18 | 17 | 5 |
| generic | 4 | 4 | 4 | 2 |

## Cases to look at

- Silent errors: none
- Unnecessary reviews: `icici_dominos`, `hdfc_netflix_autopay`, `hdfc_card_decathlon`, `hdfc_sent_chai`, `hdfc_sent_cred`
- Missed reviews: none
- Filter mistakes: none
- Parse mistakes: none
- Kind mistakes: `hdfc_sent_cred`
- Category mistakes: none
