-- daemon/schema_daemon.sql: daemon-owned tables (budget reservations, M11 stand ledger). Idempotent.
-- Apply AFTER ground/schema.sql:  psql "$PG_DSN" -f daemon/schema_daemon.sql
-- The budget row itself lives in meta (key 'budget', JSONB) per CONTRACT.md; see daemon/budget.py.

-- One row per paid intent. status: open (held; includes charged-but-not-yet-covered-by-cash),
-- settled (a cash reading with a later tick covers the charge), released (explicitly not charged).
-- Rows are never deleted: settled rows keep counting toward the rolling hour and the stand fund.
CREATE TABLE IF NOT EXISTS budget_reservations (
  id              BIGSERIAL PRIMARY KEY,
  key             TEXT        NOT NULL UNIQUE,     -- same key => same reservation
  kind            TEXT        NOT NULL CHECK (kind IN ('flight_stand','site_stand','action')),
  usd             NUMERIC(14,2) NOT NULL CHECK (usd >= 0),   -- conservative quote held
  status          TEXT        NOT NULL DEFAULT 'open' CHECK (status IN ('open','settled','released')),
  created_tick    INTEGER     NOT NULL,
  charge_tick     INTEGER,                         -- tick of the charging receipt / stand response
  charged_at      TIMESTAMPTZ,                     -- DB clock when the charge was recorded
  fee_charged_usd NUMERIC(14,2),                   -- actual charge when known (else usd counts)
  ref             TEXT,                            -- stand req_id or action idem_key
  note            TEXT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at       TIMESTAMPTZ,
  closed_reason   TEXT
);
CREATE INDEX IF NOT EXISTS budget_reservations_open ON budget_reservations (status) WHERE status = 'open';

-- M11 ledger: one row per stand request id. A row exists => the HTTP call was (or may have been) made.
-- state: SENT (in flight; if it stays SENT after a crash it means UNKNOWN), PASSED, FAILED, UNKNOWN,
--        REJECTED (400, $0), NO_CASH (402, $0), WAIT (429, $0), REFUNDED (503 game JSON / never connected, $0)
CREATE TABLE IF NOT EXISTS stand_requests (
  req_id            TEXT        PRIMARY KEY,
  stand             TEXT        NOT NULL CHECK (stand IN ('flight','autonomy')),
  body              JSONB       NOT NULL,          -- request body as sent (no headers)
  body_sha256       TEXT        NOT NULL,
  reservation_id    BIGINT      REFERENCES budget_reservations(id),
  state             TEXT        NOT NULL,
  writer            TEXT,
  sent_tick         INTEGER,
  http_status       INTEGER,
  outcome           TEXT,
  fee_charged_usd   NUMERIC(14,2),
  response          JSONB,                         -- parsed response body
  response_text     TEXT,                          -- raw text when not JSON (truncated)
  error             TEXT,
  retry_after_ticks INTEGER,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at       TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS stand_requests_state ON stand_requests (state);
