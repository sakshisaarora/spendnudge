-- Requires SQLite 3.37+ (STRICT). The connection sets foreign_keys=ON, journal_mode=WAL, busy_timeout=5000.
-- Timestamps are UTC 'YYYY-MM-DDTHH:MM:SSZ'; the CHECK rejects any other shape so text order stays time order.

CREATE TABLE messages (
    id            INTEGER PRIMARY KEY,
    source        TEXT    NOT NULL CHECK (source IN ('sms', 'chat')),
    -- Webhook caps input at 2048 bytes; redaction tokens can make the text slightly longer.
    redacted_text TEXT    NOT NULL CHECK (length(redacted_text) BETWEEN 1 AND 4096),
    -- sms: HMAC of the normalized original text; chat: HMAC of 'tg:<chat_id>:<message_id>', so Telegram redelivery dedupes.
    dedupe_hmac   TEXT    NOT NULL UNIQUE
                          CHECK (length(dedupe_hmac) = 64 AND dedupe_hmac NOT GLOB '*[^0-9a-f]*'),
    account_label TEXT    CHECK (account_label <> '' AND account_label NOT GLOB '*[0-9]*'),
    received_at   TEXT    NOT NULL CHECK (received_at = strftime('%Y-%m-%dT%H:%M:%SZ', received_at)),
    -- duplicate: dropped because its reference number already exists on another transaction.
    status        TEXT    NOT NULL CHECK (status IN ('received', 'processed', 'failed', 'filtered', 'duplicate')),
    filter_reason TEXT    CHECK (filter_reason IN ('otp', 'promo')),
    attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    -- Exception class or short code only; never message text.
    last_error    TEXT    CHECK (length(last_error) <= 200),
    CHECK ((status = 'filtered') = (filter_reason IS NOT NULL)),
    CHECK (status <> 'filtered' OR source = 'sms')
) STRICT;

CREATE TABLE transactions (
    id            INTEGER PRIMARY KEY,
    message_id    INTEGER NOT NULL UNIQUE REFERENCES messages (id),
    -- Effect on spend: refunds negative, every other kind positive, so SUM over spend+refund is net spend.
    amount_paise  INTEGER NOT NULL CHECK (amount_paise <> 0),
    direction     TEXT    NOT NULL CHECK (direction IN ('debit', 'credit')),
    kind          TEXT    NOT NULL
                          CHECK (kind IN ('spend', 'refund', 'self_transfer', 'card_bill_payment', 'income')),
    category      TEXT    CHECK (category IN ('food_delivery', 'eating_out', 'groceries', 'shopping',
                                              'transport', 'bills', 'entertainment', 'other')),
    merchant_raw  TEXT    CHECK (merchant_raw <> ''),
    merchant_norm TEXT    CHECK (merchant_norm <> ''),
    -- Only the 12-digit UPI reference (shared by bank and UPI-app SMS); short bank-internal refs are not stored.
    reference_no  TEXT    UNIQUE CHECK (length(reference_no) = 12 AND reference_no NOT GLOB '*[^0-9]*'),
    parser        TEXT    CHECK (parser <> ''),
    -- How the category or kind was decided: regex (code, incl. known alias), llm, or user.
    parse_method  TEXT    NOT NULL CHECK (parse_method IN ('regex', 'llm', 'user')),
    confidence    TEXT    NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
    status        TEXT    NOT NULL CHECK (status IN ('confirmed', 'needs_review', 'rejected')),
    review_reason TEXT    CHECK (review_reason IN ('generic_parser', 'missing_merchant', 'person_to_person',
                                                   'llm_other', 'llm_unavailable', 'llm_invalid',
                                                   'possible_duplicate')),
    duplicate_of  INTEGER REFERENCES transactions (id),
    -- Copy of messages.received_at, written once at insert: rules and IST buckets read one indexed column.
    occurred_at   TEXT    NOT NULL CHECK (occurred_at = strftime('%Y-%m-%dT%H:%M:%SZ', occurred_at)),
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                          CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%SZ', created_at)),
    CHECK ((kind = 'refund') = (amount_paise < 0)),
    CHECK (   (kind = 'spend' AND direction = 'debit')
           OR (kind IN ('refund', 'income') AND direction = 'credit')
           OR kind IN ('self_transfer', 'card_bill_payment')),
    CHECK (category IS NULL OR kind IN ('spend', 'refund')),
    CHECK (category IS NOT NULL OR kind NOT IN ('spend', 'refund') OR status <> 'confirmed'),
    CHECK (merchant_norm IS NULL OR merchant_raw IS NOT NULL),
    CHECK (status <> 'needs_review' OR (review_reason IS NOT NULL AND confidence = 'low')),
    CHECK ((review_reason IS 'possible_duplicate') = (duplicate_of IS NOT NULL))
) STRICT;

CREATE TABLE merchant_aliases (
    merchant_norm TEXT NOT NULL PRIMARY KEY CHECK (merchant_norm <> ''),
    category      TEXT NOT NULL CHECK (category IN ('food_delivery', 'eating_out', 'groceries', 'shopping',
                                                    'transport', 'bills', 'entertainment', 'other')),
    -- A 'user' row is never overwritten by 'llm'; enforced by the repository upsert's WHERE clause.
    source        TEXT NOT NULL CHECK (source IN ('llm', 'user')),
    updated_at    TEXT NOT NULL CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', updated_at))
) STRICT;

CREATE TABLE alerts (
    id             INTEGER PRIMARY KEY,
    -- e.g. 'budget_threshold:2026-11:80', 'food_delivery_2nd:2026-11-29', 'large_spend:42', 'daily_report:2026-11-29'.
    alert_key      TEXT    NOT NULL UNIQUE CHECK (alert_key <> ''),
    rule           TEXT    NOT NULL CHECK (rule IN ('budget_threshold', 'food_delivery_2nd', 'late_night',
                                                    'large_spend', 'daily_report')),
    transaction_id INTEGER REFERENCES transactions (id),
    -- Rendered text, so the resend sweep sends exactly what was decided without re-running rules.
    body           TEXT    NOT NULL CHECK (length(body) BETWEEN 1 AND 4096),
    status         TEXT    NOT NULL CHECK (status IN ('pending', 'sent')),
    attempts       INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    created_at     TEXT    NOT NULL CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%SZ', created_at)),
    sent_at        TEXT    CHECK (sent_at = strftime('%Y-%m-%dT%H:%M:%SZ', sent_at)),
    CHECK ((status = 'sent') = (sent_at IS NOT NULL))
) STRICT;

-- One row per HTTP attempt, so tokens, cost and latency of failed attempts are counted.
CREATE TABLE llm_calls (
    id              INTEGER PRIMARY KEY,
    message_id      INTEGER REFERENCES messages (id),
    model           TEXT    NOT NULL CHECK (model <> ''),
    attempt         INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 4),
    input_tokens    INTEGER CHECK (input_tokens >= 0),
    output_tokens   INTEGER CHECK (output_tokens >= 0),
    -- Micro-USD: the provider bills in USD and one call costs far less than a cent.
    cost_usd_micros INTEGER CHECK (cost_usd_micros >= 0),
    latency_ms      INTEGER NOT NULL CHECK (latency_ms >= 0),
    outcome         TEXT    NOT NULL CHECK (outcome IN ('ok', 'rate_limited', 'timeout', 'invalid', 'error')),
    created_at      TEXT    NOT NULL CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%SZ', created_at)),
    CHECK (outcome <> 'ok' OR (input_tokens IS NOT NULL AND output_tokens IS NOT NULL
                               AND cost_usd_micros IS NOT NULL))
) STRICT;

CREATE TABLE settings (
    id                   INTEGER PRIMARY KEY CHECK (id = 1),
    monthly_budget_paise INTEGER CHECK (monthly_budget_paise > 0),
    roast_mode           INTEGER NOT NULL DEFAULT 0 CHECK (roast_mode IN (0, 1)),
    updated_at           TEXT    NOT NULL CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', updated_at))
) STRICT;

INSERT INTO settings (id, monthly_budget_paise, roast_mode, updated_at)
VALUES (1, NULL, 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));

-- Totals, rules and the SMS-vs-chat check query occurred_at ranges; UTC bounds for IST days are computed in code.
CREATE INDEX transactions_occurred_at ON transactions (occurred_at);
CREATE INDEX transactions_status_occurred_at ON transactions (status, occurred_at);
CREATE INDEX messages_status_received_at ON messages (status, received_at);
CREATE INDEX alerts_status_created_at ON alerts (status, created_at);
