"""Downtime handling: sets photocopied from the contingency master and stamped by hand are
registered afterwards, so every copy stays traceable."""
import datetime as dt
import re

from . import db, features
from .security import require
from .workflow import _get, _need_sign, _sign, _ts

OFFLINE_RE = re.compile(r"OFF-(\d{4})/(\d{2})")
DEFAULT_LATE_HOURS = 24


def get_late_hours(conn):
    r = conn.execute("SELECT value FROM settings WHERE key='offline_late_hours'").fetchone()
    return int(r["value"]) if r else DEFAULT_LATE_HOURS


def set_late_hours(s, hours):
    require(s, "Admin")
    if not 1 <= int(hours) <= 720:
        raise ValueError("Hours must be between 1 and 720")
    with db.tx(s.conn):
        s.conn.execute("INSERT INTO settings(key,value) VALUES('offline_late_hours',?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(int(hours)),))
        db.audit(s.conn, s.username, "SET_OFFLINE_LATE_HOURS", "settings", str(int(hours)))


def _check_feature(edition):
    if not features.has(edition, "offline_registration"):
        raise PermissionError("Offline registration is not part of this edition")


def _normalise(offline_no):
    no = offline_no.strip().upper()
    m = OFFLINE_RE.fullmatch(no)
    if not m or int(m.group(1)) == 0:
        raise ValueError("Offline set numbers look like OFF-0001/26")
    return no, int(m.group(1)), m.group(2)


def register_offline_set(s, offline_no, version_id, issued_to, dept, issued_at, downtime_ref,
                         edition="Base", password=""):
    """Back-entry of one manually stamped copy. Actual issue time and entry time are kept apart."""
    require(s, "QA")
    _check_feature(edition)
    conn = s.conn
    no, _, yy = _normalise(offline_no)
    issued_to, dept, downtime_ref = issued_to.strip(), dept.strip(), downtime_ref.strip()
    if not (issued_to and dept and downtime_ref):
        raise ValueError("Issued to, department and downtime reference are mandatory")
    now = db.now()
    if issued_at > now:
        raise ValueError("The issue date and time cannot be in the future")
    if issued_at.strftime("%y") != yy:
        raise ValueError("The year in the number must match the issue date")
    v = _get(conn, "SELECT v.effective_date, v.obsoleted_at, v.version, d.doc_code FROM versions v "
             "JOIN documents d ON d.id=v.document_id WHERE v.id=?", (version_id,), "Version")
    day = issued_at.date().isoformat()
    if not v["effective_date"] or day < v["effective_date"] or (v["obsoleted_at"] and day > v["obsoleted_at"]):
        raise ValueError("This version was not effective on the date of issue")
    if conn.execute("SELECT 1 FROM offline_voids WHERE offline_no=?", (no,)).fetchone():
        raise ValueError(f"{no} was accounted for as unused")
    if conn.execute("SELECT 1 FROM sets WHERE set_no=?", (no,)).fetchone():
        raise ValueError(f"{no} is already registered")
    _need_sign(s, edition, password)
    late = int((now - issued_at) > dt.timedelta(hours=get_late_hours(conn)))
    with db.tx(conn):
        iid = conn.execute(
            "INSERT INTO issues(version_id,sets_requested,requested_by,requested_at,status,approved_by,approved_at,kind) "
            "VALUES(?,?,?,?,'Printed',?,?,'Offline')", (version_id, 1, s.username, _ts(), s.username, _ts())).lastrowid
        sid = conn.execute("INSERT INTO sets(issue_id,set_no,printed_at) VALUES(?,?,?)",
                           (iid, no, issued_at.strftime("%Y-%m-%d %H:%M:%S"))).lastrowid
        conn.execute("INSERT INTO offline_sets(set_id,offline_no,issued_to,dept,issued_at,entered_at,entered_by,"
                     "downtime_ref,late) VALUES(?,?,?,?,?,?,?,?,?)",
                     (sid, no, issued_to, dept, issued_at.strftime("%Y-%m-%d %H:%M:%S"), _ts(), s.username,
                      downtime_ref, late))
        db.audit(conn, s.username, "REGISTER_OFFLINE", no,
                 f"{v['doc_code']} v{v['version']:02d} to {issued_to} ({dept}), downtime {downtime_ref}"
                 + (", LATE ENTRY" if late else ""))
        _sign(s, edition, "Registered offline issue", no, downtime_ref)
    return {"offline_no": no, "late": bool(late)}


def verify_offline_set(s, offline_no, edition="Base", password=""):
    """MaxPro: a second QA user verifies the back-entry."""
    require(s, "QA")
    if not features.has(edition, "dual_sign"):
        raise PermissionError("Dual verification is not part of this edition")
    r = _get(s.conn, "SELECT entered_by, verified_by FROM offline_sets WHERE offline_no=?", (offline_no.strip().upper(),),
             "Offline set")
    if r["verified_by"]:
        raise ValueError("This entry is already verified")
    if r["entered_by"] == s.username:
        raise PermissionError("The person who entered it cannot verify it")
    _need_sign(s, edition, password)
    with db.tx(s.conn):
        s.conn.execute("UPDATE offline_sets SET verified_by=?, verified_at=? WHERE offline_no=?",
                       (s.username, _ts(), offline_no.strip().upper()))
        db.audit(s.conn, s.username, "VERIFY_OFFLINE", offline_no.strip().upper())
        _sign(s, edition, "Verified back-entry", offline_no.strip().upper())


def void_offline_number(s, offline_no, reason, edition="Base"):
    """Account for a number from the paper series that was spoiled or never used."""
    require(s, "QA")
    _check_feature(edition)
    no, _, _ = _normalise(offline_no)
    if not reason.strip():
        raise ValueError("A reason is required")
    if s.conn.execute("SELECT 1 FROM sets WHERE set_no=?", (no,)).fetchone():
        raise ValueError(f"{no} is registered and cannot be voided")
    with db.tx(s.conn):
        s.conn.execute("INSERT OR FAIL INTO offline_voids(offline_no,reason,voided_by,voided_at) VALUES(?,?,?,?)",
                       (no, reason.strip(), s.username, _ts()))
        db.audit(s.conn, s.username, "VOID_OFFLINE", no, reason.strip())


def offline_gaps(conn):
    """Numbers missing from the paper series: neither registered nor accounted for."""
    seen = {}
    for r in conn.execute("SELECT offline_no FROM offline_sets UNION SELECT offline_no FROM offline_voids"):
        _, n, yy = _normalise(r["offline_no"])
        seen.setdefault(yy, set()).add(n)
    return [f"OFF-{n:04d}/{yy}" for yy, nums in sorted(seen.items())
            for n in range(1, max(nums) + 1) if n not in nums]


def offline_register(conn):
    return [dict(r) for r in conn.execute(
        "SELECT o.offline_no, d.doc_code, v.version, o.issued_to, o.dept, o.issued_at, o.entered_at, o.entered_by, "
        "o.downtime_ref, o.late, o.verified_by, st.status FROM offline_sets o JOIN sets st ON st.id=o.set_id "
        "JOIN issues i ON i.id=st.issue_id JOIN versions v ON v.id=i.version_id JOIN documents d ON d.id=v.document_id "
        "ORDER BY o.id")]
