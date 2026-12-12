-- ground/schema.sql: match ledger, 8 tables (plan section 4). Idempotent.
-- Apply: psql "$PG_DSN" -f ground/schema.sql

CREATE TABLE IF NOT EXISTS stream_packets (
  stream_epoch   INTEGER     NOT NULL,
  local_recovery INTEGER     NOT NULL DEFAULT 0,
  seq            BIGINT      NOT NULL,
  company_id     TEXT        NOT NULL,
  tick           INTEGER,
  kind           TEXT        NOT NULL,
  packet         JSONB       NOT NULL,          -- raw packet {seq,tick,kind,data}
  source         TEXT        NOT NULL DEFAULT 'unknown',
  received_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (stream_epoch, local_recovery, seq)
);
CREATE INDEX IF NOT EXISTS stream_packets_kind_tick ON stream_packets (kind, tick);

-- last_seq = contiguous cursor (last seq received with no hole before it); gaps = JSON array of
-- {from_seq,to_seq,reason,tick,at}; hello = last hello-equivalent frame verbatim.
CREATE TABLE IF NOT EXISTS stream_cursor (
  company_id     TEXT        NOT NULL,
  stream_epoch   INTEGER     NOT NULL,
  local_recovery INTEGER     NOT NULL DEFAULT 0,
  last_seq       BIGINT      NOT NULL DEFAULT 0,
  hello          JSONB,
  gaps           JSONB       NOT NULL DEFAULT '[]'::jsonb,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (company_id, stream_epoch, local_recovery)
);

CREATE TABLE IF NOT EXISTS action_batches (
  id               BIGSERIAL PRIMARY KEY,
  idem_key         TEXT        NOT NULL UNIQUE,
  task_id          TEXT,
  step             TEXT,
  rule_id          TEXT,
  planned_tick     INTEGER,
  actions          JSONB       NOT NULL,
  lock_key         TEXT,                       -- one open batch per lock (asset or commodity)
  state            TEXT        NOT NULL DEFAULT 'KEYED',
  attempts         INTEGER     NOT NULL DEFAULT 0,
  j1_replay_count  INTEGER     NOT NULL DEFAULT 0,
  stream_epoch     INTEGER,                    -- epoch at first send, never changed
  first_send_tick  INTEGER,
  last_send_tick   INTEGER,
  expect_exec_tick INTEGER,                    -- first_send_tick + 1, never changed
  queue_execute_tick INTEGER,                  -- from command_queued / deferred receipt
  command_id       TEXT,
  last_http        JSONB,
  http_log         JSONB       NOT NULL DEFAULT '[]'::jsonb,
  receipts         JSONB       NOT NULL DEFAULT '[]'::jsonb,
  claimed_seqs     BIGINT[]    NOT NULL DEFAULT '{}',
  receipt_epoch    INTEGER,
  receipt_local_recovery INTEGER,
  receipt_seq      BIGINT,
  receipt_tick     INTEGER,
  est_spend_usd    NUMERIC     NOT NULL DEFAULT 0,
  note             TEXT,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- one receipt claims at most one batch
CREATE UNIQUE INDEX IF NOT EXISTS action_batches_receipt_claim
  ON action_batches (receipt_epoch, receipt_local_recovery, receipt_seq) WHERE receipt_seq IS NOT NULL;
CREATE INDEX IF NOT EXISTS action_batches_receipt_tick
  ON action_batches (receipt_tick) WHERE state = 'RECEIPT_OK';
-- same asset/commodity: at most one unfinished batch
CREATE UNIQUE INDEX IF NOT EXISTS action_batches_open_lock
  ON action_batches (lock_key)
  WHERE lock_key IS NOT NULL
    AND state IN ('KEYED','SENT','QUEUED','DEFERRED','UNKNOWN','RECONCILING','INCIDENT');

CREATE TABLE IF NOT EXISTS snapshots (
  id           BIGSERIAL PRIMARY KEY,
  tick         INTEGER     NOT NULL,
  compact      BOOLEAN     NOT NULL,
  status       TEXT        NOT NULL DEFAULT 'RESERVED',   -- RESERVED | OK | UNKNOWN | FAILED
  requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at  TIMESTAMPTZ,
  data         JSONB,                                      -- raw response
  cash_before  NUMERIC,
  cash_after   NUMERIC,
  charged_usd  NUMERIC,                                    -- only if provable, else NULL
  note         TEXT
);
CREATE INDEX IF NOT EXISTS snapshots_compact_tick ON snapshots (compact, tick);

-- append-only: every intent/evidence is a new version of the task; latest version = current step.
CREATE TABLE IF NOT EXISTS fsm (
  id          BIGSERIAL PRIMARY KEY,
  task_id     TEXT        NOT NULL,
  version     INTEGER     NOT NULL,
  kind        TEXT        NOT NULL DEFAULT 'task',        -- task | stand (M11) | ...
  step        TEXT        NOT NULL,
  evidence_id TEXT,
  tick        INTEGER,
  payload     JSONB       NOT NULL DEFAULT '{}'::jsonb,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (task_id, version)
);
CREATE OR REPLACE FUNCTION fsm_append_only() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'fsm is append-only'; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS fsm_no_change ON fsm;
CREATE TRIGGER fsm_no_change BEFORE UPDATE OR DELETE ON fsm
  FOR EACH ROW EXECUTE FUNCTION fsm_append_only();

CREATE TABLE IF NOT EXISTS decisions (
  id           BIGSERIAL PRIMARY KEY,
  event_id     TEXT        NOT NULL UNIQUE,                -- one row per event
  role         TEXT        NOT NULL,
  candidate_id TEXT,
  reason       TEXT,
  workflow_id  TEXT,                                       -- NULL when Durable is not connected
  tick         INTEGER,
  payload      JSONB       NOT NULL DEFAULT '{}'::jsonb,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS decisions_role_id ON decisions (role, id DESC);

CREATE TABLE IF NOT EXISTS human_requests (
  id          BIGSERIAL PRIMARY KEY,
  kind        TEXT        NOT NULL,                       -- question | problem | incident | approval ...
  title       TEXT        NOT NULL,
  body        JSONB       NOT NULL DEFAULT '{}'::jsonb,
  options     JSONB,
  status      TEXT        NOT NULL DEFAULT 'open',        -- open | answered | closed
  answer      JSONB,
  tick        INTEGER,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  answered_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS human_requests_status ON human_requests (status, id);

CREATE TABLE IF NOT EXISTS meta (
  key        TEXT PRIMARY KEY,
  value      JSONB       NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- advisory lock number used by the single writer (manual now, daemon after J4)
INSERT INTO meta (key, value) VALUES ('writer_lock', '{"lock_id": 7210213}'::jsonb)
  ON CONFLICT (key) DO NOTHING;
