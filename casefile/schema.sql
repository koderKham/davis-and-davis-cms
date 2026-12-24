-- One schema for both databases. db.py translates the few types that differ on Postgres.
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,             -- always stored in lower case
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','attorney','staff')),
  rate_cents BIGINT NOT NULL DEFAULT 0,
  password_hash TEXT NOT NULL,
  must_change_password INTEGER NOT NULL DEFAULT 1,
  totp_secret BLOB,                       -- encrypted with DATA_KEY
  totp_enabled INTEGER NOT NULL DEFAULT 0,
  totp_last_step INTEGER NOT NULL DEFAULT 0,
  session_version INTEGER NOT NULL DEFAULT 1,
  feed_token_hash TEXT,
  timer_matter_id INTEGER,                -- a matters.id
  timer_started_at TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE recovery_codes (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  code_hash TEXT NOT NULL
);
CREATE TABLE login_failures (id INTEGER PRIMARY KEY, email TEXT NOT NULL, ip TEXT NOT NULL, at BIGINT NOT NULL);
CREATE INDEX ix_login_failures ON login_failures(at);

CREATE TABLE clients (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('person','organization')),
  name TEXT NOT NULL,
  aliases TEXT NOT NULL DEFAULT '',       -- one per line; used by conflict checks
  email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE matters (
  id INTEGER PRIMARY KEY,
  number TEXT NOT NULL UNIQUE,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  title TEXT NOT NULL,
  practice_area TEXT NOT NULL,
  stage TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'intake' CHECK (status IN ('intake','open','on_hold','closed','declined')),
  responsible_id INTEGER NOT NULL REFERENCES users(id),
  restricted INTEGER NOT NULL DEFAULT 0,
  court TEXT NOT NULL DEFAULT '', docket TEXT NOT NULL DEFAULT '', judge TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  limitations_date TEXT,
  fee_type TEXT NOT NULL CHECK (fee_type IN ('hourly','flat','contingency')),
  rate_cents BIGINT,                     -- overrides each person's rate when set
  fee_terms TEXT NOT NULL DEFAULT '',
  details TEXT NOT NULL DEFAULT '{}',     -- practice-area fields, see practice.py
  opened_on TEXT, closed_on TEXT, created_at TEXT NOT NULL
);
CREATE INDEX ix_matters_client ON matters(client_id);
CREATE TABLE matter_team (
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  PRIMARY KEY (matter_id, user_id)
);
CREATE TABLE parties (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  kind TEXT NOT NULL CHECK (kind IN ('person','organization')),
  name TEXT NOT NULL, role TEXT NOT NULL,
  email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_parties_matter ON parties(matter_id);

CREATE TABLE conflict_checks (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER REFERENCES matters(id),
  terms TEXT NOT NULL,                    -- JSON list of names searched
  results TEXT NOT NULL,                  -- JSON snapshot of what was found
  run_by INTEGER NOT NULL REFERENCES users(id), run_at TEXT NOT NULL,
  decision TEXT CHECK (decision IN ('clear','waived','conflict')),
  decision_note TEXT NOT NULL DEFAULT '',
  decided_by INTEGER REFERENCES users(id), decided_at TEXT
);

CREATE TABLE deadlines (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  kind TEXT NOT NULL, title TEXT NOT NULL,
  due_on TEXT NOT NULL, due_time TEXT NOT NULL DEFAULT '',
  location TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  assigned_id INTEGER REFERENCES users(id),
  critical INTEGER NOT NULL DEFAULT 0,
  auto INTEGER NOT NULL DEFAULT 0,        -- 1 = kept in step with matters.limitations_date
  done_at TEXT, done_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL
);
CREATE INDEX ix_deadlines_due ON deadlines(due_on);
CREATE TABLE reminders_sent (
  deadline_id INTEGER NOT NULL REFERENCES deadlines(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  due_on TEXT NOT NULL, threshold INTEGER NOT NULL,
  PRIMARY KEY (deadline_id, user_id, due_on, threshold)
);

CREATE TABLE notes (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE documents (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  title TEXT NOT NULL, category TEXT NOT NULL, deleted_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE document_versions (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id),
  version INTEGER NOT NULL,
  filename TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL,
  uploaded_by INTEGER NOT NULL REFERENCES users(id), uploaded_at TEXT NOT NULL,
  UNIQUE (document_id, version)
);
CREATE TABLE document_blobs (             -- kept apart so listing documents never loads their content
  version_id INTEGER PRIMARY KEY REFERENCES document_versions(id),
  content BLOB NOT NULL                   -- encrypted with DATA_KEY
);

CREATE TABLE invoices (
  id INTEGER PRIMARY KEY,
  number TEXT UNIQUE,                     -- assigned when issued
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','issued','void')),
  issued_on TEXT, due_on TEXT,
  bill_to TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  discount_cents BIGINT NOT NULL DEFAULT 0,
  created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL
);
CREATE TABLE time_entries (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  worked_on TEXT NOT NULL,
  hundredths INTEGER NOT NULL CHECK (hundredths > 0),  -- hours x 100
  rate_cents BIGINT NOT NULL,
  billable INTEGER NOT NULL DEFAULT 1,
  description TEXT NOT NULL,
  invoice_id INTEGER REFERENCES invoices(id), created_at TEXT NOT NULL
);
CREATE INDEX ix_time_matter ON time_entries(matter_id);
CREATE TABLE expenses (
  id INTEGER PRIMARY KEY,
  matter_id INTEGER NOT NULL REFERENCES matters(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  spent_on TEXT NOT NULL, amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
  billable INTEGER NOT NULL DEFAULT 1, description TEXT NOT NULL,
  invoice_id INTEGER REFERENCES invoices(id), created_at TEXT NOT NULL
);
CREATE TABLE invoice_lines (
  id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('time','expense','fee')),
  time_id INTEGER REFERENCES time_entries(id), expense_id INTEGER REFERENCES expenses(id),
  line_date TEXT NOT NULL, who TEXT NOT NULL DEFAULT '', description TEXT NOT NULL,
  hundredths INTEGER, rate_cents BIGINT, amount_cents BIGINT NOT NULL
);
CREATE TABLE payments (
  id INTEGER PRIMARY KEY,
  invoice_id INTEGER NOT NULL REFERENCES invoices(id),
  paid_on TEXT NOT NULL, amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
  method TEXT NOT NULL, reference TEXT NOT NULL DEFAULT '',
  recorded_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL
);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL,
  user_id INTEGER REFERENCES users(id), ip TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL, summary TEXT NOT NULL, matter_id INTEGER
);
