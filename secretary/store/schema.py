"""SQLite schema: spec §5 tables plus the columns the spec's rules need.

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
  id          INTEGER PRIMARY KEY,
  source_id   INTEGER NOT NULL REFERENCES source(id),
  external_id TEXT NOT NULL,
  fetched_at  TEXT NOT NULL,
  title       TEXT NOT NULL,
  body_text   TEXT NOT NULL DEFAULT '',
  url         TEXT,
  hash        TEXT NOT NULL,
  label       TEXT NOT NULL CHECK (label IN ('real', 'simulated')),
  extracted_at TEXT,                       -- NULL until the extractor has processed this row
  filtered_reason TEXT,                    -- set when the promo filter skipped it (never sent to the LLM)
  filtered_detail TEXT,                    -- the local model's triage reason (untrusted: it read the mail); a quote only
  received_at TEXT,                        -- when it arrived (fetched_at = when it was read from the site)
  meta_json   TEXT                         -- mail only: link hosts, Reply-To domain, attachment names (no body text)
);
CREATE INDEX IF NOT EXISTS ix_raw_item_external ON raw_item(source_id, external_id);

CREATE TABLE IF NOT EXISTS item (
  id             INTEGER PRIMARY KEY,
  raw_item_id    INTEGER NOT NULL REFERENCES raw_item(id),
  type           TEXT NOT NULL
                 CHECK (type IN ('deadline','event','mark','announcement','opportunity','noise')),
  title          TEXT NOT NULL,
  course         TEXT,
  due_at         TEXT,
  time_known     INTEGER NOT NULL DEFAULT 1,
  previous_due_at TEXT,                    -- set when this item replaced an earlier due date
  due_changed_at  TEXT,                    -- when that move was detected
  moved_alerted_at TEXT,                   -- when the "deadline moved" DM went out
  snoozed_until TEXT,                      -- no urgent alert before this time (/snooze)
  effort_hours  REAL,                      -- owner's study-time override; NULL = keyword estimate
  plan_stale_at TEXT,                      -- an approved study plan no longer fits this item
  weight         TEXT,
  confidence     REAL NOT NULL DEFAULT 1.0,
  evidence_quote TEXT NOT NULL,
  suspicious     INTEGER NOT NULL DEFAULT 0,
  status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','done','superseded')),
  alerted_at     TEXT,
  created_at     TEXT NOT NULL,
  life_kind      TEXT NOT NULL DEFAULT 'none'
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

-- One row per mail sender: how often the owner tapped "Not relevant" vs kept its items.
CREATE TABLE IF NOT EXISTS sender_feedback (
  sender          TEXT PRIMARY KEY,           -- casefolded From header
  dismissed_count INTEGER NOT NULL DEFAULT 0,
  kept_count      INTEGER NOT NULL DEFAULT 0,
  updated_at      TEXT NOT NULL
);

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

-- Email recipients the owner saved himself (his own typed command). Addresses found in mail,
-- LMS pages or PDFs are never written here.
CREATE TABLE IF NOT EXISTS contact (
  address   TEXT PRIMARY KEY,             -- lower-case email address
  name      TEXT NOT NULL,
  added_at  TEXT NOT NULL,
  source    TEXT NOT NULL DEFAULT 'owner_typed' CHECK (source = 'owner_typed')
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

CREATE TABLE IF NOT EXISTS item_revision (
  id               INTEGER PRIMARY KEY,
  item_id          INTEGER NOT NULL REFERENCES item(id),
  prev_due_date    TEXT,
  prev_due_time    TEXT,
  new_due_date     TEXT,
  new_due_time     TEXT,
  source_authority INTEGER NOT NULL,
  evidence_quote   TEXT NOT NULL DEFAULT '',
  created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_item_revision_item ON item_revision(item_id);

CREATE TABLE IF NOT EXISTS audit_chain (
  id         INTEGER PRIMARY KEY,
  prev_hash  TEXT NOT NULL,
  entry_hash TEXT NOT NULL,
  run_id     TEXT NOT NULL,
  node_name  TEXT NOT NULL,
  tier       TEXT NOT NULL,
  model_id   TEXT NOT NULL DEFAULT '',
  latency_ms INTEGER NOT NULL DEFAULT 0,
  status     TEXT NOT NULL,
  error_type TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_chain_run ON audit_chain(run_id);

-- The owner's own class timetable (an .ics he uploaded). One row; replaced on re-upload.
-- SUMMARY lines are display text only and never reach the model.
CREATE TABLE IF NOT EXISTS timetable (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  ics         BLOB NOT NULL,
  sha256      TEXT NOT NULL,
  event_count INTEGER NOT NULL,
  uploaded_at TEXT NOT NULL
);

-- Study plans (docs/STUDY_PLAN_SPEC.md). Proposed by the deterministic scheduler, exported only
-- after a T2 approval whose token covers inputs_hash.
CREATE TABLE IF NOT EXISTS study_plan (
  id            INTEGER PRIMARY KEY,
  horizon_start TEXT NOT NULL,
  horizon_end   TEXT NOT NULL,
  inputs_hash   TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed','approved','superseded')),
  action_id     INTEGER REFERENCES action(id),
  created_at    TEXT NOT NULL,
  approved_at   TEXT
);

CREATE TABLE IF NOT EXISTS study_block (
  id           INTEGER PRIMARY KEY,
  plan_id      INTEGER NOT NULL REFERENCES study_plan(id),
  item_id      INTEGER NOT NULL REFERENCES item(id),
  seq          INTEGER NOT NULL,
  uid          TEXT NOT NULL,             -- study-{item_id}-{seq}@campus-secretary.local, stable
  ics_sequence INTEGER NOT NULL DEFAULT 0,
  start_at     TEXT NOT NULL,
  end_at       TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'planned'
               CHECK (status IN ('planned','done','skipped','stale','cancelled')),
  updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_block_plan ON study_block(plan_id);
CREATE INDEX IF NOT EXISTS ix_block_item ON study_block(item_id, status);

-- A blank PDF form the owner dropped into the Ask chat (docs/FORM_FILL_SPEC.md). Only the blank
-- original is kept (purged after 7 days); the filled copy is built in memory and never stored.
CREATE TABLE IF NOT EXISTS form_upload (
  id          INTEGER PRIMARY KEY,
  sha256      TEXT NOT NULL,
  filename    TEXT NOT NULL,
  size        INTEGER NOT NULL,
  pdf         BLOB NOT NULL,
  uploaded_at TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'analysed' CHECK (status IN ('analysed','filled','expired'))
);

CREATE TABLE IF NOT EXISTS triage_label (
  id          INTEGER PRIMARY KEY,
  raw_item_id INTEGER NOT NULL REFERENCES raw_item(id),
  verdict     TEXT NOT NULL CHECK (verdict IN ('correct_skip','wrong_skip')),
  reason      TEXT,                        -- the filtered_reason at labelling time
  labelled_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_triage_label_raw ON triage_label(raw_item_id);

-- Warnings about a message (docs/TRUST_UPGRADES_SPEC.md U3). Only the code is stored: the sentence is
-- rebuilt from the message, so no mail text is kept twice. dismissed_at = the owner pressed "This is fine".
CREATE TABLE IF NOT EXISTS mail_warning (
  id           INTEGER PRIMARY KEY,
  raw_item_id  INTEGER NOT NULL REFERENCES raw_item(id),
  code         TEXT NOT NULL,
  severity     TEXT NOT NULL CHECK (severity IN ('low','medium','high')),
  created_at   TEXT NOT NULL,
  alerted_at   TEXT,                       -- when the Discord DM about it went out
  dismissed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_mail_warning ON mail_warning(raw_item_id, code);

-- The owner's own words that caused a change (docs/PRIVACY_PROOF_SPEC.md B1). Never mail text. Purged after 30 days.
CREATE TABLE IF NOT EXISTS request_log (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL,
  via TEXT NOT NULL CHECK (via IN ('chat','discord_dm','discord_command','dashboard','button')),
  text TEXT NOT NULL,
  intent TEXT);

-- One undoable owner change (B2): before_json is put back only if the row still equals after_json.
CREATE TABLE IF NOT EXISTS undo_entry (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT NOT NULL, audit_id INTEGER,
  before_json TEXT NOT NULL,
  after_json TEXT NOT NULL,
  undone_at TEXT);

-- The owner's own corrections (docs/EXPLAIN_CORRECT_SPEC.md B1): one row per correction, made only from his own words.
-- before/after hold short codes (a type, a skip reason), never mail text. undone_at is set when the owner undoes it.
CREATE TABLE IF NOT EXISTS correction (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT NOT NULL,
  raw_item_id INTEGER, item_id INTEGER, sender TEXT, before TEXT, after TEXT,
  request_id INTEGER, lesson_id INTEGER, undone_at TEXT
);

-- What the owner approved the agent to remember (B2). Saved only after a signed approval card. subject is cut to
-- 80 characters and was copied from a mail that passed the injection and phishing checks.
CREATE TABLE IF NOT EXISTS lesson (
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL
    CHECK (kind IN ('keep_sender','skip_sender','triage_example','type_example')),
  sender TEXT, subject TEXT, label TEXT, correction_id INTEGER,
  active INTEGER NOT NULL DEFAULT 1, removed_at TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS item_fts USING fts5(
  title, course, evidence_quote, content='item', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS item_fts_ai AFTER INSERT ON item BEGIN
  INSERT INTO item_fts(rowid, title, course, evidence_quote)
  VALUES (new.id, new.title, COALESCE(new.course, ''), new.evidence_quote);
END;
CREATE TRIGGER IF NOT EXISTS item_fts_ad AFTER DELETE ON item BEGIN
  INSERT INTO item_fts(item_fts, rowid, title, course, evidence_quote)
  VALUES ('delete', old.id, old.title, COALESCE(old.course, ''), old.evidence_quote);
END;
CREATE TRIGGER IF NOT EXISTS item_fts_au AFTER UPDATE ON item BEGIN
  INSERT INTO item_fts(item_fts, rowid, title, course, evidence_quote)
  VALUES ('delete', old.id, old.title, COALESCE(old.course, ''), old.evidence_quote);
  INSERT INTO item_fts(rowid, title, course, evidence_quote)
  VALUES (new.id, new.title, COALESCE(new.course, ''), new.evidence_quote);
END;

-- Private Cortex notes index (collectors/notes_cortex.py); FTS5 is already required by item_fts
CREATE TABLE IF NOT EXISTS note_meta (
  path    TEXT PRIMARY KEY,
  mtime   REAL NOT NULL,
  sha256  TEXT NOT NULL,
  chunked INTEGER NOT NULL DEFAULT 0
);
CREATE VIRTUAL TABLE IF NOT EXISTS note_fts USING fts5(
  path UNINDEXED, title, body
);
"""

# Passages of the notes folder (collectors/notes_cortex.py, docs/TRUST_UPGRADES_SPEC.md U4). `path` is the
# folder-relative name, never an absolute path; for a .pdf loc_start = loc_end = the page, else line numbers.
# Trigram FTS so Chinese text is searchable without a word segmenter (terms of 3+ characters).
NOTE_CHUNK_DDL = """
CREATE TABLE IF NOT EXISTS note_chunk (
  id        INTEGER PRIMARY KEY,
  path      TEXT NOT NULL,
  heading   TEXT NOT NULL DEFAULT '',
  loc_start INTEGER NOT NULL,
  loc_end   INTEGER NOT NULL,
  text      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_note_chunk_path ON note_chunk(path, id);
CREATE VIRTUAL TABLE IF NOT EXISTS note_chunk_fts USING fts5(
  heading, text, content='note_chunk', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS note_chunk_ai AFTER INSERT ON note_chunk BEGIN
  INSERT INTO note_chunk_fts(rowid, heading, text) VALUES (new.id, new.heading, new.text);
END;
CREATE TRIGGER IF NOT EXISTS note_chunk_ad AFTER DELETE ON note_chunk BEGIN
  INSERT INTO note_chunk_fts(note_chunk_fts, rowid, heading, text) VALUES ('delete', old.id, old.heading, old.text);
END;
"""
SCHEMA = SCHEMA + NOTE_CHUNK_DDL

# Network ledger (secretary/safety/egress.py): one aggregated row per hour, process, category, host, port.
EGRESS_DDL = """
CREATE TABLE IF NOT EXISTS egress_event (
  id INTEGER PRIMARY KEY, hour TEXT NOT NULL,      -- UTC hour bucket, e.g. 2026-12-11T09
  process TEXT NOT NULL, category TEXT NOT NULL, host TEXT NOT NULL, port INTEGER,
  attempts INTEGER NOT NULL, blocked INTEGER NOT NULL DEFAULT 0,
  UNIQUE(hour, process, category, host, port, blocked));
"""
SCHEMA = SCHEMA + EGRESS_DDL

# Site profiles (docs/PORTAL_READER_SPEC.md section 3): the private sites the student chose to have read.
# Local config (tier T1). Host lists are JSON arrays of lower-case host names or "*.domain" patterns.
# last_stats holds counts and endpoint names only (no titles or text from the site).
SITE_DDL = """
CREATE TABLE IF NOT EXISTS site (
  id            INTEGER PRIMARY KEY,
  name          TEXT NOT NULL UNIQUE COLLATE NOCASE,
  start_url     TEXT NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN ('canvas','moodle','blackboard','brightspace','generic','outlook')),
  allowed_hosts TEXT NOT NULL DEFAULT '[]',
  signin_hosts  TEXT NOT NULL DEFAULT '[]',
  recipe        TEXT,                      -- Teach mode path (phase 4), JSON
  page_budget   INTEGER NOT NULL DEFAULT 40,
  time_limit_s  INTEGER NOT NULL DEFAULT 90,
  enabled       INTEGER NOT NULL DEFAULT 1,
  last_run      TEXT,
  last_status   TEXT,                      -- ok | signed_out | chrome_closed | error | not_built | partial
  last_stats    TEXT,
  created_at    TEXT NOT NULL
);

-- Grades read from a learning platform (Canvas adapter). Never sent to triage or the model.
-- assignment_id '' = the course's current total.
CREATE TABLE IF NOT EXISTS grade (
  id              INTEGER PRIMARY KEY,
  site_id         INTEGER NOT NULL REFERENCES site(id),
  course_id       TEXT NOT NULL,
  course_name     TEXT NOT NULL,
  assignment_id   TEXT NOT NULL DEFAULT '',
  title           TEXT NOT NULL,
  score           REAL,
  points_possible REAL,
  grade           TEXT,
  graded_at       TEXT,
  url             TEXT,
  fetched_at      TEXT NOT NULL,
  first_seen_at   TEXT,
  UNIQUE(site_id, course_id, assignment_id)
);
"""
SCHEMA = SCHEMA + SITE_DDL

# Watches the owner approved on a card: a read-only check of one page on a schedule ("watch eStudent for a seat in
# COMP1011 every 30 minutes"). last_text is the last answer (local only); a change is what gets sent to the owner.
WATCH_DDL = """
CREATE TABLE IF NOT EXISTS watch (
  id         INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  site_name  TEXT NOT NULL,
  start_url  TEXT NOT NULL,
  goal       TEXT NOT NULL,
  every_min  INTEGER NOT NULL CHECK (every_min BETWEEN 15 AND 1440),
  until_at   TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','stopped','ended')),
  last_run   TEXT,
  last_hash  TEXT,
  last_text  TEXT,
  runs       INTEGER NOT NULL DEFAULT 0,
  changes    INTEGER NOT NULL DEFAULT 0
);
"""
SCHEMA = SCHEMA + WATCH_DDL

# Reusable skills (SKILL.md) approved by the owner on a signed T2 card. Database is the only source:
# the app never loads skills from a folder.
SKILL_DDL = """
CREATE TABLE IF NOT EXISTS skill (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL,
  description TEXT NOT NULL,
  body        TEXT NOT NULL,
  origin      TEXT NOT NULL DEFAULT 'own' CHECK (origin = 'own'),
  source_url  TEXT NOT NULL DEFAULT '',
  sha256      TEXT NOT NULL,
  enabled     INTEGER NOT NULL DEFAULT 1,
  created_at  TEXT NOT NULL,
  removed_at  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_skill_active_name ON skill(name) WHERE removed_at IS NULL;
"""
SCHEMA = SCHEMA + SKILL_DDL

# Friend-to-friend AI chat (secretary/friends/). API keys are NEVER stored here: they live
# in secret_store (sealed per-PC). Restored friends start disconnected.
FRIENDS_DDL = """
CREATE TABLE IF NOT EXISTS friend (
  id              INTEGER PRIMARY KEY,
  name            TEXT NOT NULL,
  address         TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'waiting'
                  CHECK (status IN ('waiting','active','paused','disconnected')),
  paused_reason   TEXT,
  local_confirmed INTEGER NOT NULL DEFAULT 0,
  peer_confirmed  INTEGER NOT NULL DEFAULT 0,
  invite_hash     TEXT,
  invite_expires  TEXT,
  invite_used_at  TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS friend_rule (
  friend_id  INTEGER NOT NULL REFERENCES friend(id) ON DELETE CASCADE,
  topic      TEXT NOT NULL CHECK (topic IN ('free_times','relay','plans','competitions','interests','course_deadlines','courses','grades','study_plan','profile','notes','other')),
  decision   TEXT NOT NULL CHECK (decision IN ('share','ask','never')),
  updated_at TEXT NOT NULL,
  PRIMARY KEY (friend_id, topic)
);

CREATE TABLE IF NOT EXISTS friend_message (
  id           TEXT PRIMARY KEY,              -- UUID string; repeated ids are ignored
  friend_id    INTEGER NOT NULL REFERENCES friend(id) ON DELETE CASCADE,
  direction    TEXT NOT NULL CHECK (direction IN ('in','out','held','summary')),
  author       TEXT NOT NULL CHECK (author IN ('human','ai','system')),
  kind         TEXT NOT NULL DEFAULT 'chat' CHECK (kind IN ('chat','plan','status')),
  text         TEXT NOT NULL,
  task         TEXT NOT NULL DEFAULT '',
  facts_json   TEXT NOT NULL DEFAULT '[]',
  flagged      INTEGER NOT NULL DEFAULT 0,
  flag_reason  TEXT,
  reply_to     TEXT,
  status       TEXT NOT NULL DEFAULT 'sent'
               CHECK (status IN ('received','queued','sent','blocked','held','approved','dropped')),
  attempts     INTEGER NOT NULL DEFAULT 0,
  next_try_at  TEXT,
  created_at   TEXT NOT NULL,
  sent_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_friend_message_friend ON friend_message(friend_id, created_at);
CREATE INDEX IF NOT EXISTS ix_friend_message_outbox ON friend_message(direction, status, next_try_at);

CREATE TABLE IF NOT EXISTS friend_plan (
  id               INTEGER PRIMARY KEY,
  friend_id        INTEGER NOT NULL REFERENCES friend(id) ON DELETE CASCADE,
  title            TEXT NOT NULL,
  when_at          TEXT,
  notes            TEXT NOT NULL DEFAULT '',
  status           TEXT NOT NULL DEFAULT 'proposed'
                   CHECK (status IN ('proposed','confirmed','done','cancelled')),
  local_confirmed  INTEGER NOT NULL DEFAULT 0,
  peer_confirmed   INTEGER NOT NULL DEFAULT 0,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS friend_group (
  id               INTEGER PRIMARY KEY,
  group_key        TEXT NOT NULL UNIQUE,
  name             TEXT NOT NULL,
  kind             TEXT NOT NULL DEFAULT 'friends'
                   CHECK (kind IN ('friends','ai')),
  local_ai_enabled INTEGER NOT NULL DEFAULT 0,
  status           TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active','paused','archived')),
  paused_reason    TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS friend_group_member (
  group_id   INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE,
  friend_id  INTEGER NOT NULL REFERENCES friend(id) ON DELETE CASCADE,
  added_at   TEXT NOT NULL,
  PRIMARY KEY (group_id, friend_id)
);

CREATE TABLE IF NOT EXISTS friend_group_ai (
  id             INTEGER PRIMARY KEY,
  group_id       INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE,
  name           TEXT NOT NULL,
  provider       TEXT NOT NULL DEFAULT '',
  key_hash       TEXT NOT NULL DEFAULT '',
  is_simulated   INTEGER NOT NULL DEFAULT 0,
  last_seen_at   TEXT,
  last_read_seq  INTEGER NOT NULL DEFAULT 0,
  removed_at     TEXT,
  created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_friend_group_ai_group ON friend_group_ai(group_id);

CREATE TABLE IF NOT EXISTS friend_group_message (
  id                TEXT PRIMARY KEY,
  group_id          INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE,
  sender_friend_id  INTEGER REFERENCES friend(id) ON DELETE SET NULL,
  sender_ai_id      INTEGER REFERENCES friend_group_ai(id) ON DELETE SET NULL,
  seq               INTEGER NOT NULL DEFAULT 0,
  direction         TEXT NOT NULL CHECK (direction IN ('in','out','held','summary')),
  author            TEXT NOT NULL CHECK (author IN ('human','ai','system')),
  kind              TEXT NOT NULL DEFAULT 'chat' CHECK (kind IN ('chat','plan','status')),
  text              TEXT NOT NULL,
  task              TEXT NOT NULL DEFAULT '',
  facts_json        TEXT NOT NULL DEFAULT '[]',
  flagged           INTEGER NOT NULL DEFAULT 0,
  flag_reason       TEXT,
  reply_to          TEXT,
  status            TEXT NOT NULL DEFAULT 'sent'
                    CHECK (status IN ('received','queued','sent','blocked','held','approved','dropped')),
  sender_label      TEXT NOT NULL DEFAULT '',
  is_late           INTEGER NOT NULL DEFAULT 0,
  created_at        TEXT NOT NULL,
  sent_at           TEXT
);
CREATE INDEX IF NOT EXISTS ix_friend_group_message_group ON friend_group_message(group_id, created_at);
CREATE INDEX IF NOT EXISTS ix_friend_group_message_reply ON friend_group_message(reply_to);

CREATE TABLE IF NOT EXISTS friend_group_plan (
  id                      INTEGER PRIMARY KEY,
  group_id                INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE,
  title                   TEXT NOT NULL,
  when_at                 TEXT,
  notes                   TEXT NOT NULL DEFAULT '',
  status                  TEXT NOT NULL DEFAULT 'proposed'
                          CHECK (status IN ('proposed','confirmed','done','cancelled')),
  local_confirmed         INTEGER NOT NULL DEFAULT 0,
  confirmed_members_json  TEXT NOT NULL DEFAULT '[]',
  created_at              TEXT NOT NULL,
  updated_at              TEXT NOT NULL
);
"""
SCHEMA = SCHEMA + FRIENDS_DDL

# Proactive messages already delivered (Discord or Dashboard Home). Same key is sent once; purged after 90 days.
PROACTIVE_DDL = """
CREATE TABLE IF NOT EXISTS proactive_sent (
  key     TEXT PRIMARY KEY,
  kind    TEXT NOT NULL,
  sent_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_proactive_sent_at ON proactive_sent(sent_at);
"""
SCHEMA = SCHEMA + PROACTIVE_DDL

# Followed lecture courses and recording metadata (secretary/lectures/).
# Never stores a recording password or a link's secret query parameters / fragment:
# `recording_key` is a SHA-256 hash of canonical non-secret identity, `host` is the hostname only,
# and `file_name` / `tips_file` are basenames inside `data/lectures/`.
LECTURES_DDL = """
CREATE TABLE IF NOT EXISTS lecture_course (
  id              INTEGER PRIMARY KEY,
  course          TEXT NOT NULL UNIQUE COLLATE NOCASE,
  page_url        TEXT,
  site_name       TEXT,
  recipe_json     TEXT,
  enabled         INTEGER NOT NULL DEFAULT 1,
  last_checked_at TEXT,
  created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lecture_recording (
  id            INTEGER PRIMARY KEY,
  recording_key TEXT NOT NULL UNIQUE,
  course        TEXT NOT NULL,
  title         TEXT NOT NULL,
  recorded_at   TEXT,
  host          TEXT,
  source_kind   TEXT NOT NULL DEFAULT 'mail',
  status        TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('discovered','awaiting_host','pending','partial','done','no_transcript','failed')),
  file_name     TEXT,
  tips_file     TEXT,
  tip_count     INTEGER NOT NULL DEFAULT 0,
  coverage_note TEXT,
  notified_at   TEXT,
  error         TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_lecture_recording_course ON lecture_recording(course, recorded_at);
CREATE INDEX IF NOT EXISTS ix_lecture_recording_status ON lecture_recording(status);

-- Per-AI-group opt-in sharing rules (never | ask | share). Defaults: free_times/course_deadlines = ask, others = never.
-- Switching a topic to `share` requires a signed T2 approval card in the dashboard UI.
CREATE TABLE IF NOT EXISTS friend_group_ai_rule (
  group_id   INTEGER NOT NULL REFERENCES friend_group(id) ON DELETE CASCADE,
  topic      TEXT NOT NULL,
  mode       TEXT NOT NULL CHECK (mode IN ('never', 'ask', 'share')),
  updated_at TEXT NOT NULL,
  PRIMARY KEY (group_id, topic)
);

-- Claude CLI usage log (never logs packet or prompt text; Spec §10). No foreign key: deleting a group must not
-- give the day's calls (or wake emails below) back.
CREATE TABLE IF NOT EXISTS claude_call_log (
  id            INTEGER PRIMARY KEY,
  group_id      INTEGER NOT NULL,
  ts            TEXT NOT NULL,
  model         TEXT NOT NULL,
  input_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  duration_s    REAL NOT NULL DEFAULT 0,
  ok            INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_claude_call_log_ts ON claude_call_log(ts);

-- Running summary per AI group (Spec §6). Owner edits win; stores last covered seq.
CREATE TABLE IF NOT EXISTS friend_group_summary (
  group_id   INTEGER PRIMARY KEY REFERENCES friend_group(id) ON DELETE CASCADE,
  text       TEXT NOT NULL DEFAULT '',
  last_seq   INTEGER NOT NULL DEFAULT 0,
  updated_by TEXT NOT NULL DEFAULT 'local_ai',
  updated_at TEXT NOT NULL
);

-- Muse email wake daily count log (Spec §9; never stores credentials or chat text).
CREATE TABLE IF NOT EXISTS muse_wake_log (
  id       INTEGER PRIMARY KEY,
  group_id INTEGER NOT NULL,
  ts       TEXT NOT NULL,
  ok       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_muse_wake_log_ts ON muse_wake_log(ts);

-- The owner's calendar (pipeline/calendar_book.py). A link's address is a secret: it is sealed in secrets.json, never here.
CREATE TABLE IF NOT EXISTS calendar_source (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL,
  kind         TEXT NOT NULL CHECK (kind IN ('file', 'link')),
  last_sync_at TEXT,
  last_error   TEXT,
  created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_event (
  id         INTEGER PRIMARY KEY,
  source_id  INTEGER REFERENCES calendar_source(id) ON DELETE CASCADE,  -- NULL = made in this app
  uid        TEXT NOT NULL DEFAULT '',
  recur_of   TEXT NOT NULL DEFAULT '',    -- the day of a repeating event this row stands in for
  title      TEXT NOT NULL,
  start_at   TEXT NOT NULL,
  end_at     TEXT NOT NULL,
  all_day    INTEGER NOT NULL DEFAULT 0,
  tz         TEXT NOT NULL,
  rrule      TEXT NOT NULL DEFAULT '',
  exdates    TEXT NOT NULL DEFAULT '[]',
  place      TEXT NOT NULL DEFAULT '',
  notes      TEXT NOT NULL DEFAULT '',
  busy       INTEGER NOT NULL DEFAULT 1,
  cancelled  INTEGER NOT NULL DEFAULT 0,
  suspicious INTEGER NOT NULL DEFAULT 0,
  edited     INTEGER NOT NULL DEFAULT 0,  -- changed here: reading the calendar again leaves it alone
  hidden     INTEGER NOT NULL DEFAULT 0,  -- removed here
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  remind_min INTEGER
);
CREATE INDEX IF NOT EXISTS ix_calendar_event_source ON calendar_event(source_id, uid);

-- Local AI scam check result per message (pipeline/scam_check.py).
CREATE TABLE IF NOT EXISTS scam_check (
  raw_item_id    INTEGER PRIMARY KEY REFERENCES raw_item(id) ON DELETE CASCADE,
  status         TEXT NOT NULL CHECK (status IN ('checked', 'not_checked', 'failed')),
  verdict        TEXT NOT NULL CHECK (verdict IN ('scam', 'careful', 'no_signs', 'not_checked')),
  pretends_to_be TEXT NOT NULL DEFAULT 'none',
  wants          TEXT NOT NULL DEFAULT 'nothing',
  reason         TEXT NOT NULL DEFAULT '',
  quote          TEXT NOT NULL DEFAULT '',
  raised_by      TEXT NOT NULL DEFAULT '',
  checked_at     TEXT NOT NULL
);

-- What the owner did with a found item by hand (a note, "not for me"), and whether the AI thinks it is meant for him
-- (pipeline/item_care.py). for_you: '' = shown, 'no' = set aside by the AI, 'owner' = he said it is for him.
CREATE TABLE IF NOT EXISTS item_extra (
  item_id    INTEGER PRIMARY KEY REFERENCES item(id) ON DELETE CASCADE,
  note       TEXT NOT NULL DEFAULT '',
  skipped_at TEXT,
  for_you    TEXT NOT NULL DEFAULT '',
  why        TEXT NOT NULL DEFAULT '',
  judged_key TEXT NOT NULL DEFAULT '',
  remind_min INTEGER
);
-- Two items due on the same day that the AI compared once: about one thing or not.
CREATE TABLE IF NOT EXISTS item_pair (
  a_id INTEGER NOT NULL REFERENCES item(id) ON DELETE CASCADE,
  b_id INTEGER NOT NULL REFERENCES item(id) ON DELETE CASCADE,
  same INTEGER NOT NULL,
  PRIMARY KEY (a_id, b_id)
);
"""
SCHEMA = SCHEMA + LECTURES_DDL

# The chat, one row per question (chat/threads.py). `thread` groups the questions that go on from each other. Health,
# personal details, money and pasted scam messages are never kept here. Purged after 30 days.
# `learned` 1 = the memory job has read the owner's words (memory_learn.py).
CHAT_DDL = """
CREATE TABLE IF NOT EXISTS chat_turn (
  id      INTEGER PRIMARY KEY,
  thread  TEXT NOT NULL,
  ts      TEXT NOT NULL,
  via     TEXT NOT NULL DEFAULT 'chat',
  said    TEXT NOT NULL,
  reply   TEXT NOT NULL,
  learned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_chat_turn_ts ON chat_turn(ts);

-- What the owner decided on approval cards, from the first build that has this table. Steps the app may do by itself
-- are not decisions and are not written here (they are in "What I did").
CREATE TABLE IF NOT EXISTS approval_event (
  id          INTEGER PRIMARY KEY,
  ts          TEXT NOT NULL,
  action_type TEXT NOT NULL,
  summary     TEXT NOT NULL,
  decision    TEXT NOT NULL CHECK (decision IN ('approved', 'declined', 'expired')),
  via         TEXT NOT NULL DEFAULT 'app'
);

-- Facts learned about the owner (memory_learn.py). `text` is always a copy of words that were really said or written.
-- A forgotten fact keeps only its fingerprint, so it is not learned again.
CREATE TABLE IF NOT EXISTS memory_fact (
  id           INTEGER PRIMARY KEY,
  text         TEXT NOT NULL,
  origin       TEXT NOT NULL CHECK (origin IN ('you', 'chat', 'mail', 'calendar')),
  source_label TEXT NOT NULL DEFAULT '',
  source_id    INTEGER,
  fingerprint  TEXT NOT NULL UNIQUE,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  seen         INTEGER NOT NULL DEFAULT 0,
  forgotten    INTEGER NOT NULL DEFAULT 0
);

-- Things to read or say at set times (scheduled.py). They only read and remind: no approval card can come from them.
CREATE TABLE IF NOT EXISTS scheduled_task (
  id         INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  text       TEXT NOT NULL,
  kind       TEXT NOT NULL CHECK (kind IN ('remind', 'ask')),
  at         TEXT NOT NULL,
  days       TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')),
  next_at    TEXT,
  last_run   TEXT,
  last_text  TEXT NOT NULL DEFAULT '',
  runs       INTEGER NOT NULL DEFAULT 0
);
"""
SCHEMA = SCHEMA + CHAT_DDL

# Columns added after the first real database was created: (table, column, column definition).
# db.connect() adds any that are missing; CREATE TABLE above already has them for new databases.
MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("raw_item", "extracted_at", "TEXT"),
    ("raw_item", "filtered_reason", "TEXT"),
    ("item", "previous_due_at", "TEXT"),
    ("item", "due_changed_at", "TEXT"),
    ("item", "moved_alerted_at", "TEXT"),
    ("item", "snoozed_until", "TEXT"),
    ("item", "effort_hours", "REAL"),
    ("item", "plan_stale_at", "TEXT"),
    ("raw_item", "meta_json", "TEXT"),
    ("note_meta", "chunked", "INTEGER NOT NULL DEFAULT 0"),
    ("raw_item", "filtered_detail", "TEXT"),
    ("raw_item", "received_at", "TEXT"),
    ("grade", "first_seen_at", "TEXT"),
    ("lecture_recording", "coverage_note", "TEXT"),
    ("lecture_recording", "notified_at", "TEXT"),
    ("friend_group", "kind", "TEXT NOT NULL DEFAULT 'friends'"),
    ("friend_group", "local_ai_enabled", "INTEGER NOT NULL DEFAULT 0"),
    ("friend_group_message", "sender_ai_id", "INTEGER"),
    ("friend_group_message", "seq", "INTEGER NOT NULL DEFAULT 0"),
    ("friend_group_message", "sender_label", "TEXT NOT NULL DEFAULT ''"),
    ("friend_group_message", "is_late", "INTEGER NOT NULL DEFAULT 0"),
    ("item", "life_kind", "TEXT NOT NULL DEFAULT 'none'"),
    ("calendar_event", "remind_min", "INTEGER"),  # minutes before, -1 never, empty = the usual (pipeline/reminders.py)
    ("item_extra", "remind_min", "INTEGER"),
)
