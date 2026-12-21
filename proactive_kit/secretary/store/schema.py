"""SQLite schema: spec §5 tables plus proactive triage, sender memory, and deadline-change columns.

Times are UTC ISO-8601 text, e.g. 2026-11-28T15:59:00+00:00.
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS source (
  id        INTEGER PRIMARY KEY,
  kind      TEXT NOT NULL,                 -- ics | outlook | blackboard | canvas | web
  name      TEXT NOT NULL UNIQUE,
  last_run  TEXT,
  status    TEXT NOT NULL DEFAULT 'new'
);

CREATE TABLE IF NOT EXISTS raw_item (
  id              INTEGER PRIMARY KEY,
  source_id       INTEGER NOT NULL REFERENCES source(id),
  external_id     TEXT NOT NULL,
  fetched_at      TEXT NOT NULL,
  title           TEXT NOT NULL,
  body_text       TEXT NOT NULL DEFAULT '',
  url             TEXT,
  hash            TEXT NOT NULL,
  label           TEXT NOT NULL CHECK (label IN ('real', 'simulated')),
  extracted_at    TEXT,                    -- NULL until the extractor has processed this row
  filtered_reason TEXT,                    -- set when rules or Stage-1 triage skipped it
  triage_bucket   TEXT CHECK (triage_bucket IS NULL OR triage_bucket IN ('course_or_deadline','opportunity','promo_or_fyi')),
  triage_reason   TEXT
);
CREATE INDEX IF NOT EXISTS ix_raw_item_external ON raw_item(source_id, external_id);

CREATE TABLE IF NOT EXISTS item (
  id              INTEGER PRIMARY KEY,
  raw_item_id     INTEGER NOT NULL REFERENCES raw_item(id),
  type            TEXT NOT NULL
                  CHECK (type IN ('deadline','event','mark','announcement','opportunity','noise')),
  title           TEXT NOT NULL,
  course          TEXT,
  due_at          TEXT,
  time_known      INTEGER NOT NULL DEFAULT 1,
  previous_due_at TEXT,                    -- set when a deadline moved from an earlier active item
  due_changed_at  TEXT,                    -- UTC ISO-8601 when the deadline move was detected
  weight          TEXT,
  confidence      REAL NOT NULL DEFAULT 1.0,
  evidence_quote  TEXT NOT NULL,
  suspicious      INTEGER NOT NULL DEFAULT 0,
  status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','done','superseded')),
  alerted_at      TEXT,
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_item_status_due ON item(status, due_at);

CREATE TABLE IF NOT EXISTS opportunity (
  id                  INTEGER PRIMARY KEY,
  item_id             INTEGER REFERENCES item(id),
  name                TEXT NOT NULL,
  organiser           TEXT,
  official_url        TEXT,
  deadline            TEXT,
  deadline_time_known INTEGER NOT NULL DEFAULT 0,
  eligibility_json    TEXT NOT NULL DEFAULT '[]',
  deliverables_json   TEXT NOT NULL DEFAULT '[]',
  prizes_json         TEXT NOT NULL DEFAULT '[]',
  conflicts_json      TEXT NOT NULL DEFAULT '[]',
  missing_json        TEXT NOT NULL DEFAULT '[]',
  fit_score           REAL,
  fit_reason          TEXT,
  status              TEXT NOT NULL DEFAULT 'new'
                      CHECK (status IN ('new','interested','registered','submitted','result','dropped'))
);

CREATE TABLE IF NOT EXISTS sender_feedback (
  sender          TEXT PRIMARY KEY,
  dismissed_count INTEGER NOT NULL DEFAULT 0,
  kept_count      INTEGER NOT NULL DEFAULT 0,
  auto_muted      INTEGER NOT NULL DEFAULT 0,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS triage_example (
  id          INTEGER PRIMARY KEY,
  sender      TEXT NOT NULL,
  title       TEXT NOT NULL,
  snippet     TEXT NOT NULL DEFAULT '',
  label       TEXT NOT NULL CHECK (label IN ('course_or_deadline','opportunity','promo_or_fyi')),
  reason      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_triage_example_created ON triage_example(created_at DESC);

CREATE TABLE IF NOT EXISTS profile (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS action (
  id           INTEGER PRIMARY KEY,
  kind         TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  proposed_at  TEXT NOT NULL,
  decision     TEXT NOT NULL DEFAULT 'pending'
               CHECK (decision IN ('pending','approved','rejected','snoozed')),
  decided_at   TEXT,
  executed_at  TEXT,
  result       TEXT
);

CREATE TABLE IF NOT EXISTS portfolio_entry (
  id             INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunity(id),
  role           TEXT,
  outcome        TEXT,
  evidence_url   TEXT,
  notes          TEXT
);

CREATE TABLE IF NOT EXISTS run_log (
  id         INTEGER PRIMARY KEY,
  started    TEXT NOT NULL,
  finished   TEXT NOT NULL,
  step       TEXT NOT NULL,
  tokens_in  INTEGER,
  tokens_out INTEGER,
  model      TEXT,
  ms         INTEGER NOT NULL,
  error      TEXT
);

CREATE TABLE IF NOT EXISTS audit (
  id     INTEGER PRIMARY KEY,
  ts     TEXT NOT NULL,
  actor  TEXT NOT NULL,
  event  TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}'
);
"""

# Idempotent ALTER TABLE upgrades for existing SQLite databases created with older schema.py.
MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("raw_item", "triage_bucket", "ALTER TABLE raw_item ADD COLUMN triage_bucket TEXT"),
    ("raw_item", "triage_reason", "ALTER TABLE raw_item ADD COLUMN triage_reason TEXT"),
    ("item", "previous_due_at", "ALTER TABLE item ADD COLUMN previous_due_at TEXT"),
    ("item", "due_changed_at", "ALTER TABLE item ADD COLUMN due_changed_at TEXT"),
)
