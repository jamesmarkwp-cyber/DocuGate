"""Database schema, transactions and the tamper-evident audit trail."""
import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT,
  role TEXT NOT NULL, pw_hash TEXT NOT NULL, salt TEXT NOT NULL,
  failed INTEGER NOT NULL DEFAULT 0, locked INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, code TEXT UNIQUE NOT NULL,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, doc_type TEXT NOT NULL, doc_code TEXT UNIQUE NOT NULL,
  product_id INTEGER NOT NULL REFERENCES products(id), stage TEXT, scheme_name TEXT);
CREATE TABLE IF NOT EXISTS versions(
  id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
  version INTEGER NOT NULL, cc_no TEXT NOT NULL, file_path TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Draft', uploaded_by TEXT NOT NULL,
  approved_by TEXT, approved_at TEXT, effective_date TEXT, obsoleted_at TEXT,
  UNIQUE(document_id, version));
CREATE TABLE IF NOT EXISTS batches(
  id INTEGER PRIMARY KEY, batch_no TEXT UNIQUE NOT NULL, status TEXT NOT NULL,
  product_id INTEGER, void_reason TEXT, scheme_id INTEGER);
CREATE TABLE IF NOT EXISTS issues(
  id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL REFERENCES versions(id),
  sets_requested INTEGER NOT NULL, requested_by TEXT NOT NULL, requested_at TEXT NOT NULL,
  batch_id INTEGER REFERENCES batches(id), status TEXT NOT NULL DEFAULT 'Requested',
  approved_by TEXT, approved_at TEXT, reject_reason TEXT, kind TEXT NOT NULL DEFAULT 'Usage');
CREATE TABLE IF NOT EXISTS sets(
  id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES issues(id),
  set_no TEXT UNIQUE NOT NULL, printed_at TEXT, status TEXT NOT NULL DEFAULT 'Issued',
  batch_no TEXT, returned_at TEXT, received_by TEXT, usage_reason TEXT, incident_no TEXT, deviation_no TEXT,
  destroyed_at TEXT, destroyed_by TEXT, destruction_method TEXT, witness TEXT);
CREATE TABLE IF NOT EXISTS contingency_prints(
  id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL REFERENCES versions(id), printed_at TEXT NOT NULL,
  printed_by TEXT NOT NULL, ok INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reprints(
  id INTEGER PRIMARY KEY, set_id INTEGER NOT NULL REFERENCES sets(id), requested_by TEXT NOT NULL,
  requested_at TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'Requested',
  approved_by TEXT, approved_at TEXT, printed_at TEXT, copy_no INTEGER, reject_reason TEXT);
CREATE TABLE IF NOT EXISTS signatures(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, username TEXT NOT NULL, full_name TEXT NOT NULL,
  meaning TEXT NOT NULL, entity TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS training_auth(
  id INTEGER PRIMARY KEY, version_id INTEGER UNIQUE NOT NULL REFERENCES versions(id), pct REAL NOT NULL,
  reason TEXT NOT NULL DEFAULT '', authorised_by TEXT NOT NULL, authorised_at TEXT NOT NULL, second_by TEXT);
CREATE TABLE IF NOT EXISTS training_pending(
  id INTEGER PRIMARY KEY, auth_id INTEGER NOT NULL REFERENCES training_auth(id), emp_id TEXT NOT NULL,
  name TEXT NOT NULL, dept TEXT NOT NULL, reason TEXT NOT NULL, closed_at TEXT, closed_by TEXT);
CREATE TABLE IF NOT EXISTS offline_sets(
  id INTEGER PRIMARY KEY, set_id INTEGER UNIQUE NOT NULL REFERENCES sets(id), offline_no TEXT UNIQUE NOT NULL,
  issued_to TEXT NOT NULL, dept TEXT NOT NULL, issued_at TEXT NOT NULL, entered_at TEXT NOT NULL,
  entered_by TEXT NOT NULL, downtime_ref TEXT NOT NULL, late INTEGER NOT NULL DEFAULT 0,
  verified_by TEXT, verified_at TEXT);
CREATE TABLE IF NOT EXISTS offline_voids(
  offline_no TEXT PRIMARY KEY, reason TEXT NOT NULL, voided_by TEXT NOT NULL, voided_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS custom_fields(
  id INTEGER PRIMARY KEY, form TEXT NOT NULL, label TEXT NOT NULL, ftype TEXT NOT NULL, choices TEXT NOT NULL DEFAULT '',
  mandatory INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, cond_kind TEXT NOT NULL DEFAULT '',
  cond_value TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(form, label));
CREATE TABLE IF NOT EXISTS custom_values(
  id INTEGER PRIMARY KEY, form TEXT NOT NULL, entity_id INTEGER NOT NULL,
  field_id INTEGER NOT NULL REFERENCES custom_fields(id), value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS numbering_schemes(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL, prefix TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL DEFAULT '', use_product_code INTEGER NOT NULL, year TEXT NOT NULL DEFAULT '',
  month INTEGER NOT NULL DEFAULT 0, sep TEXT NOT NULL DEFAULT '-', pad INTEGER NOT NULL, reset TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Active', created_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(name, version));
CREATE TABLE IF NOT EXISTS counters(
  name TEXT PRIMARY KEY, period TEXT NOT NULL, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, user TEXT NOT NULL, action TEXT NOT NULL,
  entity TEXT NOT NULL, detail TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit trail is read-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit trail is read-only'); END;
"""


def now():
    """Single clock for the whole app (tests replace this)."""
    return datetime.now()


NEW_COLUMNS = {"documents": {"scheme_name": "TEXT"}, "batches": {"scheme_id": "INTEGER"},
               "issues": {"kind": "TEXT NOT NULL DEFAULT 'Usage'"}, "sets": {"usage_reason": "TEXT", "incident_no": "TEXT", "deviation_no": "TEXT", "destroyed_at": "TEXT",
                        "destroyed_by": "TEXT", "destruction_method": "TEXT", "witness": "TEXT"}}


def _ensure_columns(conn):
    """Bring a database made by an older version up to date."""
    for table, cols in NEW_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _ensure_columns(conn)
    return conn


def get_setting(conn, key, default=""):
    r = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(conn, key, value, user="system"):
    with tx(conn):
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, value))
        audit(conn, user, "SET_SETTING", key, value)


@contextmanager
def tx(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _digest(prev, ts, user, action, entity, detail):
    return hashlib.sha256("|".join([prev, ts, user, action, entity, detail]).encode()).hexdigest()


def audit(conn, user, action, entity="", detail=""):
    """Append one audit record. Call inside a transaction."""
    ts = now().strftime("%Y-%m-%d %H:%M:%S")
    row = conn.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else "GENESIS"
    conn.execute(
        "INSERT INTO audit(ts,user,action,entity,detail,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
        (ts, user, action, entity, detail, prev, _digest(prev, ts, user, action, entity, detail)))


def verify_audit(conn):
    """Return (True, None) if the chain is intact, else (False, id of first bad record)."""
    prev = "GENESIS"
    for r in conn.execute("SELECT * FROM audit ORDER BY id"):
        if r["prev_hash"] != prev or r["hash"] != _digest(
                prev, r["ts"], r["user"], r["action"], r["entity"], r["detail"]):
            return False, r["id"]
        prev = r["hash"]
    return True, None
