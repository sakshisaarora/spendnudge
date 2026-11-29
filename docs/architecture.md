# Architecture

One FastAPI process, one SQLite file. Pure logic in `domain/` has no I/O; adapters sit at the edges; `pipeline.py` runs one message end to end. Decisions behind each part are in `docs/spec.md`.

## Components

```mermaid
flowchart LR
    subgraph Outside["Outside (untrusted)"]
        Phone["iPhone Shortcut"]
        Sim["simulate_sms.py"]
        User["Telegram user"]
        Gemini["Gemini API"]
        TG["Telegram API"]
    end

    subgraph App["spendnudge process"]
        API["main.py<br/>/sms: filter, redact, store, 202"]
        Bot["bot/handlers.py<br/>commands, chat entries, review buttons"]
        Pipe["pipeline.py"]
        subgraph Domain["domain/ (pure)"]
            Filters["filters"]
            Dedupe["dedupe"]
            Money["money"]
            Rules["rules"]
        end
        Parsers["parsers/<br/>ICICI, HDFC, generic"]
        LLM["llm/client.py"]
        Repo["storage/repository.py"]
        Notify["notify/telegram.py"]
        Jobs["jobs/<br/>retry sweep, alert resend, daily report"]
        subgraph Obs["Observability"]
            Logs["structured JSON logs"]
            LLMLog["llm_calls table"]
            Eval["eval/run_eval.py"]
        end
    end

    DB[("SQLite")]

    Phone -->|"POST + secret"| API
    Sim -->|"POST + secret"| API
    User <-->|"long polling"| Bot
    API --> Repo
    API -->|"store, then background"| Pipe
    Bot --> Pipe
    Pipe --> Filters
    Pipe --> Parsers
    Pipe --> Dedupe
    Pipe --> LLM
    Pipe --> Rules
    Pipe --> Repo
    Pipe --> Notify
    Pipe --> Logs
    Rules --> Money
    LLM -->|"merchant string only"| Gemini
    LLM --> LLMLog
    Notify --> TG
    Jobs --> Pipe
    Jobs --> Repo
    Jobs --> Notify
    Eval -->|"replays fixtures"| Pipe
    Repo --> DB
```

## Data flow: one SMS to one nudge

```mermaid
sequenceDiagram
    participant P as Phone
    participant W as /sms
    participant DB as SQLite
    participant BG as background
    participant L as LLM
    participant T as Telegram

    P->>W: POST text + X-Webhook-Secret
    W-->>P: 401 bad secret / 400 empty / 413 over 2 KB
    W->>W: in memory: HMAC of original text, detect OTP/promo, map account digits to own-account label
    W->>W: redact account numbers, balances, OTP codes
    W->>DB: insert redacted message, received_at, HMAC (unique)
    W-->>P: 200 duplicate (hash exists)
    W-->>P: 202 filtered (status=filtered, reason) / 202 received
    W->>BG: message id
    BG->>BG: parse redacted text: amount, direction, merchant, ref, parser
    BG->>BG: classify kind: own name/VPA list, card-bill patterns, refund wording
    BG->>DB: alias lookup (spend and refund only)
    alt merchant unknown
        BG->>L: merchant string
        L-->>BG: category, or failure
    end
    BG->>BG: confidence label by path, review triggers, near-duplicate check
    BG->>DB: insert transaction (unique per message, ref unique), message processed
    BG->>BG: rules on spend minus refunds, IST buckets by received_at
    alt P2P debit awaiting review, or processed over 60 min after received_at
        BG->>BG: no real-time alert (rules re-run on review answer; daily report covers late ones)
    else
        BG->>DB: insert alert pending (alert key unique)
        BG->>T: send
        BG->>DB: mark sent
    end
```

Rules also re-run when a transaction's category or kind changes; alert keys make re-runs safe, and sent alerts are never retracted.

Message status: `filtered` at ingest, otherwise `received`, then `processed`, `failed`, or `duplicate` (its UPI reference already exists). Chat entries enter at the parse step with `source = chat`.

## Kinds and exclusions
Bank and account: the matching parser is recorded as `parser` (bank name only). Last-4 digits found in memory are mapped to an own-account label from config (e.g. `hdfc_savings`, `icici_card`) and stored as `account_label`; the digits are never stored. Card-bill matching uses this label.

Every stored debit and credit gets one kind at classification time (v1 rules; deferred designs are in `docs/spec.md` section 17):

| Kind | v1 rule | In budgets and alerts |
|---|---|---|
| `self_transfer` | Debit to, or credit from, an own name/VPA in config; or the user taps "my own transfer" on a person-to-person debit | No |
| `card_bill_payment` | Card-bill patterns ("credit card", "CC payment") or an own card label; also the card-side "payment received" credit | No |
| `refund` | Credit with refund/reversal wording; unlinked negative | Reduces spend |
| `income` | Any other credit | No |
| `spend` | Any other debit | Yes |

A person-to-person debit that is not to an own name/VPA is `spend` with status `needs_review`; its real-time alerts wait for the answer. `needs_review` spends count toward budgets: the amount comes from regex and is reliable; only the category is uncertain.

## Timestamps
`received_at` (UTC, set when `/sms` accepts the message) drives every rule and bucket, not processing time, so a message retried an hour later still lands in the right IST day and late-night window. Chat entries use the Telegram message date. A message processed more than 60 min after `received_at` sends no real-time alert; it shows in the daily report.

## Process model
- One uvicorn process. FastAPI lifespan starts the Telegram bot (long polling) and APScheduler on startup and stops both on shutdown.
- `/sms` does only fast, deterministic work before replying (secret, size, filter, account mapping, redact, store). The rest runs as a background task.
- Scheduler: every minute, retry messages still `received` after 5 min (longer than the LLM backoff, so the sweep does not race the background task) or `failed` (up to 5 attempts); every minute, resend pending alerts; 22:00 IST, daily report.
- Processing is idempotent: one transaction per message (unique key), so a background task and a sweep racing on the same message create one transaction.
- SQLite in WAL mode (readers don't block the writer), `busy_timeout` 5000 ms, short transactions: no LLM or Telegram call while a DB transaction is open. SQLite calls run in a worker thread so they don't block the bot's event loop.

## Observability
- `llm_calls` table, one row per HTTP attempt: model, attempt number, tokens, cost (micro-USD), latency, outcome (ok, rate_limited, timeout, invalid, error).
- Structured JSON logs with message id, stage and outcome; never message text or secrets.
- Message status counts (filtered, processed, failed) and filter reasons; stored redacted records let filter precision be checked.
- `eval/run_eval.py` replays the fixture set and reports accuracy per parser.

## Trust boundaries

| Boundary | What crosses it | Threat | Control |
|---|---|---|---|
| Phone/simulator to `/sms` | SMS text | Anyone can POST; spam, empty or huge bodies | Shared-secret header (constant-time compare), 400 empty, 413 over 2 KB |
| SMS text into the system | Bank and merchant text | OTP codes, account numbers, prompt injection | Account mapping in memory, then redaction before storage; text is data, never instructions |
| App to Gemini | Merchant string | Data leak, injected instructions, junk output | Merchant string only; enum schema; 429/timeouts retried with backoff; invalid output to review |
| Telegram to bot | Commands, chat entries, button taps | Messages from other users, hostile text | Only the configured chat id is answered; chat text parsed by code |
| App to Telegram | Alerts, reports | Send failure, double send | Pending log, resend sweep, unique alert key (at least once) |
| App to SQLite | Redacted messages, transactions | Secrets or real data in the repo; guessing SMS from stored hashes | DB file gitignored; only redacted text stored (no balances, account numbers or OTP codes); dedupe hash is a keyed HMAC |

## Module rules
- `domain/` imports nothing from FastAPI, Telegram, the LLM client or storage.
- Only `pipeline.py` and `jobs/` combine adapters.
- The `/sms` handler never calls the LLM or Telegram.
- Parsers return a parsed result or nothing; they never call the LLM.
- The LLM client returns a validated category or a failure; it never sees amounts and never decides alerts.

## Known limits
- SMS arriving while the laptop or tunnel is off are lost; the Shortcut does not retry.
- Capture depends on the ngrok static domain and an iOS Shortcut; if either changes, capture stops until the Shortcut is updated.
- No SMS timestamp is sent, so `received_at` is when the message reached us, not when the payment happened.
- Single user, single process; one SQLite writer is enough for that and not designed for more.
- Alert delivery is at least once (`docs/spec.md` section 8).
- v1 does not catch the same payment reported by two different SMS (bank and UPI app) unless both carry the same reference number.
- Rotating `DEDUPE_HMAC_KEY` disables exact dedupe against messages stored before the rotation.
- "My own transfer" is not remembered: aliases store categories, not kinds, so the next payment to the same person is asked again.
- A rejected transaction cannot be restored in v1.

## Schema
`src/spendnudge/storage/schema.sql`, six tables: `messages` (redacted input, dedupe HMAC, retry state), `transactions` (one per message), `merchant_aliases`, `alerts` (outbox with unique key, also used for the daily report), `llm_calls` (one row per attempt, no text), `settings` (single row: budget, roast mode).
- Simplifications that are designed but deferred are listed in `docs/spec.md` section 17.
