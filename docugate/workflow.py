"""Document lifecycle: upload, approve, effective/obsolete, issue, print, return."""
import datetime as dt
import os

from . import db, features, fields, numbering, security
from .security import require
from .stamp import stamp_pdf

DOC_TYPES = ("QC format", "BPCR", "SOP")
SET_STATUSES = ("Used", "Partly used", "Unused", "Lost or damaged")
USAGE_REASONS = ("Original", "Repeat", "Retest", "OOS investigation", "OOT investigation")
DESTRUCTION_METHODS = ("Shredding", "Incineration")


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


def _need_sign(s, edition, password):
    """Pro and above: the password is checked before anything is written."""
    if features.has(edition, "esign"):
        security.check_password(s, password)


def _sign(s, edition, meaning, entity, detail=""):
    if features.has(edition, "esign"):
        security.record_signature(s.conn, s, meaning, entity, detail)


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
def upload_document(s, doc_type, product_code, doc_code, cc_no, file_path, stage="", extras=None, scheme_name=None):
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
    clean = fields.validate(conn, "Upload", doc_type, product_code, extras)
    if scheme_name:
        if doc_type != "BPCR":
            raise ValueError("Batch numbering schemes apply to BPCR documents only")
        if numbering.load_scheme_by_name(conn, scheme_name) is None:
            raise ValueError(f"No active numbering scheme called '{scheme_name}'")
    with db.tx(conn):
        d = conn.execute("SELECT id,doc_type,product_id,scheme_name FROM documents WHERE doc_code=?", (doc_code,)).fetchone()
        if d is None:
            doc_id = conn.execute("INSERT INTO documents(doc_type,doc_code,product_id,stage,scheme_name) VALUES(?,?,?,?,?)",
                                  (doc_type, doc_code, p["id"], stage, scheme_name or None)).lastrowid
        else:
            if d["doc_type"] != doc_type or d["product_id"] != p["id"]:
                raise ValueError("Document code already exists for another product or type")
            if scheme_name and d["scheme_name"] and scheme_name != d["scheme_name"]:
                raise ValueError(f"This document already uses the '{d['scheme_name']}' numbering scheme")
            if scheme_name and not d["scheme_name"]:
                conn.execute("UPDATE documents SET scheme_name=? WHERE id=?", (scheme_name, d["id"]))
            doc_id = d["id"]
        ver = conn.execute("SELECT COALESCE(MAX(version),0)+1 n FROM versions WHERE document_id=?", (doc_id,)).fetchone()["n"]
        vid = conn.execute("INSERT INTO versions(document_id,version,cc_no,file_path,uploaded_by) VALUES(?,?,?,?,?)",
                           (doc_id, ver, cc_no.strip(), file_path, s.username)).lastrowid
        fields.store_values(conn, "Upload", vid, clean)
        db.audit(conn, s.username, "UPLOAD", f"version:{vid}", f"{doc_code} v{ver:02d} {cc_no}")
    return vid


def approve_version(s, version_id, edition="Base", password=""):
    require(s, "QA")
    v = _get(s.conn, "SELECT * FROM versions WHERE id=?", (version_id,), "Version")
    if v["status"] != "Draft":
        raise ValueError("Only a draft version can be approved")
    if v["uploaded_by"] == s.username:
        raise PermissionError("The uploader cannot approve their own document")
    _need_sign(s, edition, password)
    with db.tx(s.conn):
        s.conn.execute("UPDATE versions SET status='Approved', approved_by=?, approved_at=? WHERE id=?",
                       (s.username, _ts(), version_id))
        db.audit(s.conn, s.username, "APPROVE_VERSION", f"version:{version_id}")
        _sign(s, edition, "Approved", f"version:{version_id}")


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


def make_effective(s, version_id, effective_date, confirm=False, today=None, print_fn=None, edition="Base", password=""):
    """QA sets the effective date. The old version is obsoleted automatically, but only
    after the warning (WarningRequired) has been confirmed."""
    require(s, "QA")
    conn, today = s.conn, _today(today)
    v = _get(conn, "SELECT * FROM versions WHERE id=?", (version_id,), "Version")
    if v["status"] != "Approved":
        raise ValueError("Only an approved version can be made effective")
    if features.has(edition, "sop_training") and conn.execute(
            "SELECT 1 FROM versions v JOIN documents d ON d.id=v.document_id WHERE v.id=? AND d.doc_type='SOP'",
            (version_id,)).fetchone() and not conn.execute(
            "SELECT 1 FROM training_auth WHERE version_id=?", (version_id,)).fetchone():
        raise ValueError("Authorise usage (training) before making this SOP effective")
    prev = conn.execute("SELECT id,version FROM versions WHERE document_id=? AND status='Effective'",
                        (v["document_id"],)).fetchone()
    info = {"obsoletes": prev["version"] if prev else None,
            "open_copies": _open_copies(conn, prev["id"]) if prev else []}
    if prev and not confirm:
        raise WarningRequired(info)
    _need_sign(s, edition, password)
    with db.tx(conn):
        conn.execute("UPDATE versions SET effective_date=? WHERE id=?", (effective_date.isoformat(), version_id))
        _sign(s, edition, "Authorised effective date", f"version:{version_id}", effective_date.isoformat())
        if effective_date <= today:
            _activate(conn, s.username, v, effective_date.isoformat())
            info["status"] = "Effective"
        else:
            conn.execute("UPDATE versions SET status='Scheduled' WHERE id=?", (version_id,))
            db.audit(conn, s.username, "SCHEDULE_EFFECTIVE", f"version:{version_id}", effective_date.isoformat())
            info["status"] = "Scheduled"
    if info["status"] == "Effective":
        info["contingency"] = _print_contingency(conn, s.username, version_id, print_fn) if print_fn else "not requested"
    else:
        info["contingency"] = "after activation"
    return info


def _print_contingency(conn, user, version_id, print_fn):
    """One master copy kept on paper for use while the application is down."""
    v = _get(conn, "SELECT v.version, v.file_path, v.effective_date, d.doc_code FROM versions v "
             "JOIN documents d ON d.id=v.document_id WHERE v.id=?", (version_id,), "Version")
    t = db.now()
    header = (f"CONTINGENCY MASTER | {v['doc_code']} v{v['version']:02d} | Effective {v['effective_date']} | "
              f"Printed {t:%d %b %Y %H:%M}")
    try:
        ok = bool(print_fn(f"CM-{v['doc_code']}", header, v["file_path"]))
    except Exception:
        ok = False
    with db.tx(conn):
        conn.execute("INSERT INTO contingency_prints(version_id,printed_at,printed_by,ok) VALUES(?,?,?,?)",
                     (version_id, t.strftime("%Y-%m-%d %H:%M:%S"), user, int(ok)))
        db.audit(conn, user, "CONTINGENCY_MASTER" if ok else "CONTINGENCY_MASTER_FAILED", f"version:{version_id}", header)
    return "printed" if ok else "failed"


def print_contingency(s, version_id, print_fn):
    """Print the contingency master again (for example after a failed print)."""
    require(s, "QA")
    v = _get(s.conn, "SELECT status FROM versions WHERE id=?", (version_id,), "Version")
    if v["status"] != "Effective":
        raise ValueError("Only an effective version has a contingency master")
    return _print_contingency(s.conn, s.username, version_id, print_fn)


def apply_scheduled(s, today=None, print_fn=None):
    """Run at start-up and daily: activate versions whose effective date has arrived."""
    conn, today = s.conn, _today(today)
    due = conn.execute("SELECT * FROM versions WHERE status='Scheduled' AND effective_date<=?",
                       (today.isoformat(),)).fetchall()
    with db.tx(conn):
        for v in due:
            _activate(conn, s.username, v, v["effective_date"])
    if print_fn:
        for v in due:
            _print_contingency(conn, s.username, v["id"], print_fn)
    return len(due)


def retrieval_list(s, version_id):
    """Open copies that must come back when a version is obsolete."""
    return _open_copies(s.conn, version_id)


# ---- issue request, approval, print ----------------------------------------
def request_issue(s, version_id, sets, extras=None):
    conn = s.conn
    v = _get(conn, "SELECT v.id,v.status,d.doc_type,d.scheme_name,p.code pcode,p.id pid FROM versions v "
             "JOIN documents d ON d.id=v.document_id JOIN products p ON p.id=d.product_id WHERE v.id=?",
             (version_id,), "Version")
    if v["status"] != "Effective":
        raise ValueError("Only an effective version can be issued")
    require(s, _role_for(v["doc_type"]))
    if not 1 <= int(sets) <= 99:
        raise ValueError("Number of sets must be 1 to 99")
    clean = fields.validate(conn, "Indent", v["doc_type"], v["pcode"], extras)
    with db.tx(conn):
        batch_no = batch_id = None
        if v["doc_type"] == "BPCR":
            named = numbering.load_scheme_by_name(conn, v["scheme_name"]) if v["scheme_name"] else None
            if named:
                batch_no, batch_id = numbering.reserve_batch(conn, v["pcode"], db.now().date(), v["pid"],
                                                             scheme=named[1], key=f"scheme:{v['scheme_name']}",
                                                             scheme_id=named[0])
            else:
                batch_no, batch_id = numbering.reserve_batch(conn, v["pcode"], db.now().date(), v["pid"])
        iid = conn.execute("INSERT INTO issues(version_id,sets_requested,requested_by,requested_at,batch_id) "
                           "VALUES(?,?,?,?,?)", (version_id, int(sets), s.username, _ts(), batch_id)).lastrowid
        fields.store_values(conn, "Indent", iid, clean)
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


def approve_issue(s, issue_id, print_fn, edition="Base", password=""):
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
    _need_sign(s, edition, password)
    today, nos = db.now().date(), []
    with db.tx(conn):
        for _ in range(i["sets_requested"]):
            no = numbering.next_set_no(conn, today)
            conn.execute("INSERT INTO sets(issue_id,set_no) VALUES(?,?)", (issue_id, no))
            nos.append(no)
        conn.execute("UPDATE issues SET status='Approved', approved_by=?, approved_at=? WHERE id=?",
                     (s.username, _ts(), issue_id))
        db.audit(conn, s.username, "APPROVE_ISSUE", f"issue:{issue_id}", ",".join(nos))
        _sign(s, edition, "Approved issue", f"issue:{issue_id}", ",".join(nos))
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


def approve_reprint(s, reprint_id, print_fn, edition="Base", password=""):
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
    _need_sign(s, edition, password)
    n = conn.execute("SELECT COUNT(*)+1 FROM reprints WHERE set_id=? AND status='Printed'", (r["sid"],)).fetchone()[0]
    t = db.now()
    header = f"{r['doc_code']} v{r['version']:02d} | Set No: {r['set_no']} | REPRINT {n} | Printed: {t:%d %b %Y %H:%M}"
    try:
        ok = bool(print_fn(r["set_no"], header, r["file_path"]))
    except Exception:
        ok = False
    stamp_t = t.strftime("%Y-%m-%d %H:%M:%S")
    with db.tx(conn):
        _sign(s, edition, "Approved re-print", r["set_no"], f"reprint {n}")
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
def return_set(s, set_no, status, batch_no=None, usage_reason="", incident_no="", deviation_no="", edition="Base", password=""):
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
    incident_no, deviation_no = incident_no.strip(), deviation_no.strip()
    if not features.has(edition, "incident_link"):
        incident_no = deviation_no = ""
    if status in ("Used", "Partly used") and features.has(edition, "usage_reason"):
        if usage_reason not in USAGE_REASONS:
            raise ValueError("Usage reason is required")
        if usage_reason != "Original" and not incident_no:
            raise ValueError(f"An incident number is required for {usage_reason}")
        if usage_reason == "Original" and s.conn.execute(
                "SELECT 1 FROM sets st JOIN issues i ON i.id=st.issue_id JOIN versions v ON v.id=i.version_id "
                "WHERE st.batch_no=? AND st.usage_reason='Original' AND v.document_id="
                "(SELECT v2.document_id FROM sets s2 JOIN issues i2 ON i2.id=s2.issue_id "
                "JOIN versions v2 ON v2.id=i2.version_id WHERE s2.set_no=?)", (batch_no, set_no)).fetchone():
            raise ValueError("This batch already has an Original set for this document. "
                             "Choose Repeat, Retest, OOS or OOT and give the incident number")
    else:
        usage_reason = ""
    if status == "Lost or damaged" and features.has(edition, "incident_link") and not deviation_no:
        raise ValueError("A deviation number is required for a lost or damaged set")
    _need_sign(s, edition, password)
    with db.tx(s.conn):
        s.conn.execute("UPDATE sets SET status=?, batch_no=?, returned_at=?, received_by=?, usage_reason=?, "
                       "incident_no=?, deviation_no=? WHERE set_no=?",
                       (status, batch_no, _ts(), s.username, usage_reason or None, incident_no or None,
                        deviation_no or None, set_no))
        db.audit(s.conn, s.username, "RETURN_SET", set_no,
                 f"{status} batch={batch_no} reason={usage_reason or '-'} incident={incident_no or '-'} "
                 f"deviation={deviation_no or '-'}")
        _sign(s, edition, "Received", set_no, status)


def retrieve_set(s, set_no):
    """QA takes back an open copy of an obsolete version."""
    require(s, "QA")
    row = _get(s.conn, "SELECT st.status, v.status vstatus FROM sets st JOIN issues i ON i.id=st.issue_id "
               "JOIN versions v ON v.id=i.version_id WHERE st.set_no=?", (set_no,), "Set")
    if row["status"] != "Issued":
        raise ValueError(f"Set {set_no} is {row['status']} and cannot be retrieved")
    if row["vstatus"] != "Obsolete":
        raise ValueError("Only copies of an obsolete version are retrieved. Use return for other sets")
    with db.tx(s.conn):
        s.conn.execute("UPDATE sets SET status='Retrieved', returned_at=?, received_by=? WHERE set_no=?",
                       (_ts(), s.username, set_no))
        db.audit(s.conn, s.username, "RETRIEVE_SET", set_no)


def record_destruction(s, set_nos, method, witness, edition="Base", password=""):
    """Destroy retrieved copies and blank returned sets, with a witness."""
    require(s, "QA")
    if not features.has(edition, "destruction"):
        raise PermissionError("Destruction records are not part of this edition")
    if not set_nos:
        raise ValueError("Select at least one copy")
    if method not in DESTRUCTION_METHODS:
        raise ValueError(f"Method must be one of {DESTRUCTION_METHODS}")
    witness = witness.strip()
    if not witness:
        raise ValueError("A witness is required")
    if witness.lower() == s.username.lower():
        raise PermissionError("The witness must be a different person")
    for no in set_nos:
        row = _get(s.conn, "SELECT status FROM sets WHERE set_no=?", (no,), "Set")
        if row["status"] not in ("Retrieved", "Unused"):
            raise ValueError(f"Set {no} is {row['status']} and cannot be destroyed")
    _need_sign(s, edition, password)
    with db.tx(s.conn):
        for no in set_nos:
            s.conn.execute("UPDATE sets SET status='Destroyed', destroyed_at=?, destroyed_by=?, "
                           "destruction_method=?, witness=? WHERE set_no=?", (_ts(), s.username, method, witness, no))
            db.audit(s.conn, s.username, "DESTROY_SET", no, f"{method}, witness {witness}")
        _sign(s, edition, "Destruction recorded", ", ".join(set_nos), f"{method}, witness {witness}")


# ---- SOP training ------------------------------------------------------------
def _sop_version(conn, version_id):
    v = _get(conn, "SELECT v.id, v.status, v.version, v.file_path, d.doc_type, d.doc_code FROM versions v "
             "JOIN documents d ON d.id=v.document_id WHERE v.id=?", (version_id,), "Version")
    if v["doc_type"] != "SOP":
        raise ValueError("This applies to SOPs only")
    return v


def issue_training_copy(s, version_id, copies, print_fn, edition="Base"):
    """After approval and before the SOP is effective, QA issues numbered training copies."""
    require(s, "QA")
    if not features.has(edition, "sop_training"):
        raise PermissionError("Training copies are not part of this edition")
    v = _sop_version(s.conn, version_id)
    if v["status"] != "Approved":
        raise ValueError("Issue training copies after approval and before the SOP is effective")
    if not 1 <= int(copies) <= 99:
        raise ValueError("Number of copies must be 1 to 99")
    today, nos = db.now().date(), []
    with db.tx(s.conn):
        iid = s.conn.execute(
            "INSERT INTO issues(version_id,sets_requested,requested_by,requested_at,status,approved_by,approved_at,kind) "
            "VALUES(?,?,?,?,'Approved',?,?,'Training')",
            (version_id, int(copies), s.username, _ts(), s.username, _ts())).lastrowid
        for _ in range(int(copies)):
            no = numbering.next_training_no(s.conn, today)
            s.conn.execute("INSERT INTO sets(issue_id,set_no) VALUES(?,?)", (iid, no))
            nos.append(no)
        db.audit(s.conn, s.username, "ISSUE_TRAINING_COPY", f"issue:{iid}", ",".join(nos))
    failed = 0
    for no in nos:
        t = db.now()
        header = f"TRAINING COPY | {v['doc_code']} v{v['version']:02d} | {no} | Printed: {t:%d %b %Y %H:%M}"
        try:
            ok = bool(print_fn(no, header, v["file_path"]))
        except Exception:
            ok = False
        with db.tx(s.conn):
            if ok:
                s.conn.execute("UPDATE sets SET printed_at=? WHERE set_no=?", (t.strftime("%Y-%m-%d %H:%M:%S"), no))
                db.audit(s.conn, s.username, "PRINT", no, header)
            else:
                failed += 1
                s.conn.execute("UPDATE sets SET status='PrintFailed' WHERE set_no=?", (no,))
                db.audit(s.conn, s.username, "PRINT_FAILED", no)
    with db.tx(s.conn):
        s.conn.execute("UPDATE issues SET status=? WHERE id=?", ("Printed" if not failed else "PartlyPrinted", iid))
    return {"sets": nos, "failed": failed,
            "message": "Print successful" if not failed else f"Print failed for {failed} set(s)"}


def authorise_usage(s, version_id, completion_pct, reason="", pending=(), second_user="", second_password="",
                    edition="Base", password=""):
    """QA authorises usage of a trained SOP. Training completion % is mandatory. Below 100%, the reason,
    the pending personnel and a second QA e-signature are mandatory."""
    require(s, "QA")
    conn = s.conn
    if not features.has(edition, "sop_training"):
        raise PermissionError("The training gate is not part of this edition")
    v = _sop_version(conn, version_id)
    if v["status"] != "Approved":
        raise ValueError("Authorise usage after approval and before the SOP is effective")
    if conn.execute("SELECT 1 FROM training_auth WHERE version_id=?", (version_id,)).fetchone():
        raise ValueError("Usage is already authorised for this version")
    try:
        pct = float(str(completion_pct).strip())
    except ValueError:
        raise ValueError("Training completion % is mandatory") from None
    if not 0 <= pct <= 100:
        raise ValueError("Training completion must be between 0 and 100")
    exception, clean, second = pct < 100, [], None
    if exception:
        if not reason.strip():
            raise ValueError("A reason is required when training is below 100%")
        if not pending:
            raise ValueError("List the pending personnel")
        for p in pending:
            row = {k: str(p.get(k, "")).strip() for k in ("emp_id", "name", "dept", "reason")}
            if not all(row.values()):
                raise ValueError("Employee ID, name, department and reason for excuse are mandatory for every person")
            clean.append(row)
        if not second_user or second_user == s.username:
            raise PermissionError("A second QA user must confirm the training exception")
        second = security.verify_user(conn, second_user, second_password)
        if second["role"] != "QA":
            raise PermissionError("The second signer must be a QA user")
    _need_sign(s, edition, password)
    with db.tx(conn):
        aid = conn.execute("INSERT INTO training_auth(version_id,pct,reason,authorised_by,authorised_at,second_by) "
                           "VALUES(?,?,?,?,?,?)", (version_id, pct, reason.strip(), s.username, _ts(),
                                                    second["username"] if second else None)).lastrowid
        for p in clean:
            conn.execute("INSERT INTO training_pending(auth_id,emp_id,name,dept,reason) VALUES(?,?,?,?,?)",
                         (aid, p["emp_id"], p["name"], p["dept"], p["reason"]))
        db.audit(conn, s.username, "AUTHORISE_USAGE", f"version:{version_id}",
                 f"training {pct:g}%" + (f", {len(clean)} pending, second QA {second['username']}" if second else ""))
        _sign(s, edition, "Authorised usage", f"version:{version_id}", f"training {pct:g}%")
        if second:
            security.record_signature(conn, security.Session(conn, second["username"], second["full_name"], second["role"]),
                                      "Confirmed training exception", f"version:{version_id}", reason.strip())
    return {"authorisation_id": aid, "exception": exception, "pending": len(clean)}


def pending_training(conn):
    """Staff still to be trained, until closed."""
    return [dict(r) for r in conn.execute(
        "SELECT tp.id, tp.emp_id, tp.name, tp.dept, tp.reason, d.doc_code, v.version FROM training_pending tp "
        "JOIN training_auth ta ON ta.id=tp.auth_id JOIN versions v ON v.id=ta.version_id "
        "JOIN documents d ON d.id=v.document_id WHERE tp.closed_at IS NULL ORDER BY tp.id")]


def close_pending_training(s, pending_id):
    require(s, "QA")
    r = _get(s.conn, "SELECT emp_id, closed_at FROM training_pending WHERE id=?", (pending_id,), "Pending person")
    if r["closed_at"]:
        raise ValueError("Training is already closed for this person")
    with db.tx(s.conn):
        s.conn.execute("UPDATE training_pending SET closed_at=?, closed_by=? WHERE id=?", (_ts(), s.username, pending_id))
        db.audit(s.conn, s.username, "CLOSE_TRAINING", r["emp_id"], f"pending {pending_id}")


def reconciliation(conn):
    """Per issue: issued = used + awaiting destruction + destroyed + lost + pending return."""
    out = []
    for i in conn.execute("SELECT i.id, d.doc_code, v.version FROM issues i JOIN versions v ON v.id=i.version_id "
                          "JOIN documents d ON d.id=v.document_id WHERE i.status IN ('Printed','PartlyPrinted') "
                          "ORDER BY i.id").fetchall():
        c = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) n FROM sets WHERE issue_id=? GROUP BY status", (i["id"],))}
        row = {"issue_id": i["id"], "doc_code": i["doc_code"], "version": i["version"],
               "issued": sum(c.values()) - c.get("PrintFailed", 0),
               "used": c.get("Used", 0) + c.get("Partly used", 0),
               "awaiting": c.get("Unused", 0) + c.get("Retrieved", 0),
               "destroyed": c.get("Destroyed", 0), "lost": c.get("Lost or damaged", 0), "pending": c.get("Issued", 0)}
        row["closed"] = row["pending"] == 0 and row["awaiting"] == 0
        out.append(row)
    return out


def batch_usage(conn):
    """Sets used per batch. More than one set is flagged for QA review."""
    rows = conn.execute(
        "SELECT batch_no, COUNT(*) n, GROUP_CONCAT(set_no, ', ') sets, "
        "GROUP_CONCAT(COALESCE(NULLIF(usage_reason,''),'Original'), ', ') reasons, "
        "GROUP_CONCAT(NULLIF(incident_no,''), ', ') incidents FROM sets "
        "WHERE batch_no IS NOT NULL AND status IN ('Used','Partly used') GROUP BY batch_no ORDER BY batch_no").fetchall()
    return [{"batch_no": r["batch_no"], "sets": r["n"], "set_nos": r["sets"], "reasons": r["reasons"],
             "incidents": r["incidents"] or "", "review": r["n"] > 1} for r in rows]


def pending_ageing(conn, today=None):
    """Open copies and how many days they have been out."""
    today, out = _today(today), []
    for r in conn.execute(
            "SELECT s.set_no, d.doc_code, v.version, v.status vstatus, s.printed_at FROM sets s "
            "JOIN issues i ON i.id=s.issue_id JOIN versions v ON v.id=i.version_id "
            "JOIN documents d ON d.id=v.document_id WHERE s.status='Issued' ORDER BY s.id"):
        days = (today - dt.date.fromisoformat(r["printed_at"][:10])).days if r["printed_at"] else None
        out.append({"set_no": r["set_no"], "doc_code": r["doc_code"], "version": r["version"],
                    "version_status": r["vstatus"], "days": days})
    return out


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
