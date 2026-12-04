"""Document lifecycle: upload, approve, effective/obsolete, issue, print, return."""
import os

from . import db, features, numbering
from .security import require
from .stamp import stamp_pdf

DOC_TYPES = ("QC format", "BPCR", "SOP")
SET_STATUSES = ("Used", "Partly used", "Unused", "Lost or damaged")


class WarningRequired(Exception):
    """Raised before a version is obsoleted. info lists what will be affected."""
    def __init__(self, info):
        super().__init__("Confirmation required")
        self.info = info


def _today(today):
    return today or db.now().date()


def _get(conn, sql, args, what):
    r = conn.execute(sql, args).fetchone()
    if r is None:
        raise LookupError(f"{what} not found")
    return r


def _role_for(doc_type):
    return "Manufacturing" if doc_type == "BPCR" else ("QA" if doc_type == "SOP" else "QC")


def _ts():
    return db.now().strftime("%Y-%m-%d %H:%M:%S")


# ---- masters -------------------------------------------------------------
def add_product(s, name, code):
    require(s, "QA")
    name, code = name.strip(), code.strip().upper()
    if not name or not code:
        raise ValueError("Product name and code are required")
    with db.tx(s.conn):
        s.conn.execute("INSERT INTO products(name,code) VALUES(?,?)", (name, code))
        db.audit(s.conn, s.username, "ADD_PRODUCT", code, name)


def list_products(conn):
    return [dict(r) for r in conn.execute("SELECT name,code FROM products WHERE active=1 ORDER BY name")]


# ---- upload, approve, effective -------------------------------------------
def upload_document(s, doc_type, product_code, doc_code, cc_no, file_path, stage=""):
    require(s, "QA", "QC", "Manufacturing")
    if doc_type not in DOC_TYPES:
        raise ValueError(f"Document type must be one of {DOC_TYPES}")
    if not doc_code.strip() or not cc_no.strip():
        raise ValueError("Document code and change control number are mandatory")
    if not os.path.exists(file_path):
        raise FileNotFoundError(file_path)
    conn = s.conn
    p = conn.execute("SELECT id FROM products WHERE code=? AND active=1", (product_code.upper(),)).fetchone()
    if p is None:
        raise ValueError("Product is not in the master. QA must add it first")
    with db.tx(conn):
        d = conn.execute("SELECT id,doc_type,product_id FROM documents WHERE doc_code=?", (doc_code,)).fetchone()
        if d is None:
            doc_id = conn.execute("INSERT INTO documents(doc_type,doc_code,product_id,stage) VALUES(?,?,?,?)",
                                  (doc_type, doc_code, p["id"], stage)).lastrowid
        else:
            if d["doc_type"] != doc_type or d["product_id"] != p["id"]:
                raise ValueError("Document code already exists for another product or type")
            doc_id = d["id"]
        ver = conn.execute("SELECT COALESCE(MAX(version),0)+1 n FROM versions WHERE document_id=?", (doc_id,)).fetchone()["n"]
        vid = conn.execute("INSERT INTO versions(document_id,version,cc_no,file_path,uploaded_by) VALUES(?,?,?,?,?)",
                           (doc_id, ver, cc_no.strip(), file_path, s.username)).lastrowid
        db.audit(conn, s.username, "UPLOAD", f"version:{vid}", f"{doc_code} v{ver:02d} {cc_no}")
    return vid


def approve_version(s, version_id):
    require(s, "QA")
    v = _get(s.conn, "SELECT * FROM versions WHERE id=?", (version_id,), "Version")
    if v["status"] != "Draft":
        raise ValueError("Only a draft version can be approved")
    if v["uploaded_by"] == s.username:
        raise PermissionError("The uploader cannot approve their own document")
    with db.tx(s.conn):
        s.conn.execute("UPDATE versions SET status='Approved', approved_by=?, approved_at=? WHERE id=?",
                       (s.username, _ts(), version_id))
        db.audit(s.conn, s.username, "APPROVE_VERSION", f"version:{version_id}")


def _open_copies(conn, version_id):
    return [r["set_no"] for r in conn.execute(
        "SELECT s.set_no FROM sets s JOIN issues i ON i.id=s.issue_id "
        "WHERE i.version_id=? AND s.status='Issued' ORDER BY s.id", (version_id,))]


def _activate(conn, user, v, eff_date):
    prev = conn.execute("SELECT id FROM versions WHERE document_id=? AND status='Effective' AND id<>?",
                        (v["document_id"], v["id"])).fetchone()
    if prev:
        conn.execute("UPDATE versions SET status='Obsolete', obsoleted_at=? WHERE id=?", (eff_date, prev["id"]))
        db.audit(conn, user, "OBSOLETE", f"version:{prev['id']}", f"auto, replaced by v{v['version']:02d}")
    conn.execute("UPDATE versions SET status='Effective' WHERE id=?", (v["id"],))
    db.audit(conn, user, "EFFECTIVE", f"version:{v['id']}", eff_date)


def make_effective(s, version_id, effective_date, confirm=False, today=None):
    """QA sets the effective date. The old version is obsoleted automatically, but only
    after the warning (WarningRequired) has been confirmed."""
    require(s, "QA")
    conn, today = s.conn, _today(today)
    v = _get(conn, "SELECT * FROM versions WHERE id=?", (version_id,), "Version")
    if v["status"] != "Approved":
        raise ValueError("Only an approved version can be made effective")
    prev = conn.execute("SELECT id,version FROM versions WHERE document_id=? AND status='Effective'",
                        (v["document_id"],)).fetchone()
    info = {"obsoletes": prev["version"] if prev else None,
            "open_copies": _open_copies(conn, prev["id"]) if prev else []}
    if prev and not confirm:
        raise WarningRequired(info)
    with db.tx(conn):
        conn.execute("UPDATE versions SET effective_date=? WHERE id=?", (effective_date.isoformat(), version_id))
        if effective_date <= today:
            _activate(conn, s.username, v, effective_date.isoformat())
            info["status"] = "Effective"
        else:
            conn.execute("UPDATE versions SET status='Scheduled' WHERE id=?", (version_id,))
            db.audit(conn, s.username, "SCHEDULE_EFFECTIVE", f"version:{version_id}", effective_date.isoformat())
            info["status"] = "Scheduled"
    return info


def apply_scheduled(s, today=None):
    """Run at start-up and daily: activate versions whose effective date has arrived."""
    conn, today = s.conn, _today(today)
    due = conn.execute("SELECT * FROM versions WHERE status='Scheduled' AND effective_date<=?",
                       (today.isoformat(),)).fetchall()
    with db.tx(conn):
        for v in due:
            _activate(conn, s.username, v, v["effective_date"])
    return len(due)


def retrieval_list(s, version_id):
    """Open copies that must come back when a version is obsolete."""
    return _open_copies(s.conn, version_id)


# ---- issue request, approval, print ----------------------------------------
def request_issue(s, version_id, sets):
    conn = s.conn
    v = _get(conn, "SELECT v.id,v.status,d.doc_type,p.code pcode,p.id pid FROM versions v "
             "JOIN documents d ON d.id=v.document_id JOIN products p ON p.id=d.product_id WHERE v.id=?",
             (version_id,), "Version")
    if v["status"] != "Effective":
        raise ValueError("Only an effective version can be issued")
    require(s, _role_for(v["doc_type"]))
    if not 1 <= int(sets) <= 99:
        raise ValueError("Number of sets must be 1 to 99")
    with db.tx(conn):
        batch_no = batch_id = None
        if v["doc_type"] == "BPCR":
            batch_no, batch_id = numbering.reserve_batch(conn, v["pcode"], db.now().date(), v["pid"])
        iid = conn.execute("INSERT INTO issues(version_id,sets_requested,requested_by,requested_at,batch_id) "
                           "VALUES(?,?,?,?,?)", (version_id, int(sets), s.username, _ts(), batch_id)).lastrowid
        db.audit(conn, s.username, "REQUEST_ISSUE", f"issue:{iid}", f"{sets} set(s) batch={batch_no}")
    return {"issue_id": iid, "batch_no": batch_no}


def reject_issue(s, issue_id, reason):
    require(s, "QA")
    if not reason.strip():
        raise ValueError("A reason is required to reject")
    i = _get(s.conn, "SELECT i.*, b.batch_no FROM issues i LEFT JOIN batches b ON b.id=i.batch_id WHERE i.id=?",
             (issue_id,), "Issue request")
    if i["status"] != "Requested":
        raise ValueError("Only a pending request can be rejected")
    with db.tx(s.conn):
        s.conn.execute("UPDATE issues SET status='Rejected', reject_reason=? WHERE id=?", (reason.strip(), issue_id))
        if i["batch_no"]:
            numbering.void_batch(s.conn, i["batch_no"], f"Indent rejected: {reason.strip()}", s.username)
        db.audit(s.conn, s.username, "REJECT_ISSUE", f"issue:{issue_id}", reason.strip())


def approve_issue(s, issue_id, print_fn):
    """QA approves. Set numbers are assigned, then each set is printed with date and time.
    print_fn(set_no, header, master_path) -> bool. 'Print successful' only if every print is True."""
    require(s, "QA")
    conn = s.conn
    i = _get(conn, "SELECT i.*, v.status vstatus, v.version, v.file_path, d.doc_code FROM issues i "
             "JOIN versions v ON v.id=i.version_id JOIN documents d ON d.id=v.document_id WHERE i.id=?",
             (issue_id,), "Issue request")
    if i["status"] != "Requested":
        raise ValueError("Only a pending request can be approved")
    if i["requested_by"] == s.username:
        raise PermissionError("The requester cannot approve their own request")
    if i["vstatus"] != "Effective":
        raise ValueError("This version is no longer effective")
    today, nos = db.now().date(), []
    with db.tx(conn):
        for _ in range(i["sets_requested"]):
            no = numbering.next_set_no(conn, today)
            conn.execute("INSERT INTO sets(issue_id,set_no) VALUES(?,?)", (issue_id, no))
            nos.append(no)
        conn.execute("UPDATE issues SET status='Approved', approved_by=?, approved_at=? WHERE id=?",
                     (s.username, _ts(), issue_id))
        db.audit(conn, s.username, "APPROVE_ISSUE", f"issue:{issue_id}", ",".join(nos))
    failed = 0
    for no in nos:
        t = db.now()
        header = f"{i['doc_code']} v{i['version']:02d} | Set No: {no} | Printed: {t:%d %b %Y %H:%M}"
        try:
            ok = bool(print_fn(no, header, i["file_path"]))
        except Exception:
            ok = False
        with db.tx(conn):
            if ok:
                conn.execute("UPDATE sets SET printed_at=? WHERE set_no=?", (t.strftime("%Y-%m-%d %H:%M:%S"), no))
                db.audit(conn, s.username, "PRINT", no, header)
            else:
                failed += 1
                conn.execute("UPDATE sets SET status='PrintFailed' WHERE set_no=?", (no,))
                db.audit(conn, s.username, "PRINT_FAILED", no)
    with db.tx(conn):
        conn.execute("UPDATE issues SET status=? WHERE id=?", ("Printed" if not failed else "PartlyPrinted", issue_id))
        if i["batch_id"] and failed < len(nos):
            conn.execute("UPDATE batches SET status='Issued' WHERE id=?", (i["batch_id"],))
    return {"sets": nos, "failed": failed,
            "message": "Print successful" if not failed else f"Print failed for {failed} set(s)"}


# ---- re-print --------------------------------------------------------------
def request_reprint(s, set_no, reason="", edition="Base"):
    """Ask for another print of an issued set (damaged, illegible or failed print).
    The reason is optional in Base and mandatory in Pro, MaxPro and Trial."""
    conn = s.conn
    row = _get(conn, "SELECT st.id sid, st.status sstatus, v.status vstatus, d.doc_type FROM sets st "
               "JOIN issues i ON i.id=st.issue_id JOIN versions v ON v.id=i.version_id "
               "JOIN documents d ON d.id=v.document_id WHERE st.set_no=?", (set_no,), "Set")
    require(s, _role_for(row["doc_type"]))
    if row["sstatus"] not in ("Issued", "PrintFailed"):
        raise ValueError(f"Set {set_no} is {row['sstatus']}. Only an issued set can be re-printed")
    if row["vstatus"] != "Effective":
        raise ValueError("This version is no longer effective. A re-print cannot be requested")
    reason = reason.strip()
    if features.has(edition, "reprint_reason_mandatory") and not reason:
        raise ValueError("A reason is required for a re-print request")
    if conn.execute("SELECT 1 FROM reprints WHERE set_id=? AND status IN ('Requested','PrintFailed')",
                    (row["sid"],)).fetchone():
        raise ValueError("A re-print request is already open for this set")
    with db.tx(conn):
        rid = conn.execute("INSERT INTO reprints(set_id,requested_by,requested_at,reason) VALUES(?,?,?,?)",
                           (row["sid"], s.username, _ts(), reason)).lastrowid
        db.audit(conn, s.username, "REQUEST_REPRINT", set_no, reason or "(no reason given)")
    return rid


def _reprint_row(conn, reprint_id):
    return _get(conn, "SELECT rp.*, st.set_no, st.id sid, st.status sstatus, v.status vstatus, v.version, "
                "v.file_path, d.doc_code FROM reprints rp JOIN sets st ON st.id=rp.set_id "
                "JOIN issues i ON i.id=st.issue_id JOIN versions v ON v.id=i.version_id "
                "JOIN documents d ON d.id=v.document_id WHERE rp.id=?", (reprint_id,), "Re-print request")


def approve_reprint(s, reprint_id, print_fn):
    """QA approves and prints. The set number stays the same; the copy is marked REPRINT n
    with date and time. A failed print can be retried by approving again."""
    require(s, "QA")
    conn = s.conn
    r = _reprint_row(conn, reprint_id)
    if r["status"] not in ("Requested", "PrintFailed"):
        raise ValueError("Only an open re-print request can be approved")
    if r["requested_by"] == s.username:
        raise PermissionError("The requester cannot approve their own request")
    if r["vstatus"] != "Effective":
        raise ValueError("This version is no longer effective")
    n = conn.execute("SELECT COUNT(*)+1 FROM reprints WHERE set_id=? AND status='Printed'", (r["sid"],)).fetchone()[0]
    t = db.now()
    header = f"{r['doc_code']} v{r['version']:02d} | Set No: {r['set_no']} | REPRINT {n} | Printed: {t:%d %b %Y %H:%M}"
    try:
        ok = bool(print_fn(r["set_no"], header, r["file_path"]))
    except Exception:
        ok = False
    stamp_t = t.strftime("%Y-%m-%d %H:%M:%S")
    with db.tx(conn):
        if ok:
            conn.execute("UPDATE reprints SET status='Printed', approved_by=?, approved_at=?, printed_at=?, copy_no=? "
                         "WHERE id=?", (s.username, _ts(), stamp_t, n, reprint_id))
            if r["sstatus"] == "PrintFailed":
                conn.execute("UPDATE sets SET status='Issued', printed_at=? WHERE id=?", (stamp_t, r["sid"]))
            db.audit(conn, s.username, "REPRINT", r["set_no"], header)
        else:
            conn.execute("UPDATE reprints SET status='PrintFailed', approved_by=?, approved_at=? WHERE id=?",
                         (s.username, _ts(), reprint_id))
            db.audit(conn, s.username, "REPRINT_FAILED", r["set_no"])
    return {"set_no": r["set_no"], "copy": n, "message": "Print successful" if ok else "Print failed"}


def reject_reprint(s, reprint_id, reason):
    require(s, "QA")
    if not reason.strip():
        raise ValueError("A reason is required to reject")
    r = _reprint_row(s.conn, reprint_id)
    if r["status"] not in ("Requested", "PrintFailed"):
        raise ValueError("Only an open re-print request can be rejected")
    with db.tx(s.conn):
        s.conn.execute("UPDATE reprints SET status='Rejected', reject_reason=? WHERE id=?", (reason.strip(), reprint_id))
        db.audit(s.conn, s.username, "REJECT_REPRINT", r["set_no"], reason.strip())


# ---- return and batch mapping ----------------------------------------------
def return_set(s, set_no, status, batch_no=None):
    require(s, "QA")
    if status not in SET_STATUSES:
        raise ValueError(f"Status must be one of {SET_STATUSES}")
    row = _get(s.conn, "SELECT status FROM sets WHERE set_no=?", (set_no,), "Set")
    if row["status"] != "Issued":
        raise ValueError(f"Set {set_no} is {row['status']} and cannot be returned")
    if status in ("Used", "Partly used"):
        if not batch_no:
            raise ValueError("A batch number is required for a used set")
        b = s.conn.execute("SELECT status FROM batches WHERE batch_no=?", (batch_no,)).fetchone()
        if b is None or b["status"] != "Issued":
            raise ValueError("Batch number is not in the batch register")
    else:
        batch_no = None
    with db.tx(s.conn):
        s.conn.execute("UPDATE sets SET status=?, batch_no=?, returned_at=?, received_by=? WHERE set_no=?",
                       (status, batch_no, _ts(), s.username, set_no))
        db.audit(s.conn, s.username, "RETURN_SET", set_no, f"{status} batch={batch_no}")


# ---- copies and reports -----------------------------------------------------
def uncontrolled_copy(s, version_id, out_path, trial=False):
    v = _get(s.conn, "SELECT v.status,v.file_path,v.version,d.doc_code FROM versions v "
             "JOIN documents d ON d.id=v.document_id WHERE v.id=?", (version_id,), "Version")
    if v["status"] != "Effective":
        raise ValueError("Only an effective version can be downloaded")
    t = db.now()
    header = f"UNCONTROLLED COPY | {v['doc_code']} v{v['version']:02d} | {s.username} | {t:%d %b %Y %H:%M}"
    stamp_pdf(v["file_path"], out_path, header=header, diagonal="TRIAL" if trial else "UNCONTROLLED")
    with db.tx(s.conn):
        db.audit(s.conn, s.username, "DOWNLOAD_UNCONTROLLED", f"version:{version_id}", header)


def issue_register(conn):
    return [dict(r) for r in conn.execute(
        "SELECT s.set_no, d.doc_code, v.version, s.status, s.batch_no, s.printed_at, i.requested_by, "
        "(SELECT COUNT(*) FROM reprints rp WHERE rp.set_id=s.id AND rp.status='Printed') AS reprints "
        "FROM sets s JOIN issues i ON i.id=s.issue_id JOIN versions v ON v.id=i.version_id "
        "JOIN documents d ON d.id=v.document_id ORDER BY s.id")]
