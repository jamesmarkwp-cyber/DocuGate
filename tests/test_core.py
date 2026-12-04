import datetime as dt
import types

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from docugate import db, licensing as lic, numbering, security, stamp, workflow as wf

PW = "Passw0rd!"


class Clock:
    def __init__(self, d):
        self.d = d

    def __call__(self):
        return self.d


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = Clock(dt.datetime(2026, 12, 3, 10, 42))
    monkeypatch.setattr(db, "now", clock)
    conn = db.connect(str(tmp_path / "t.db"))
    for u, r in [("qa1", "QA"), ("qa2", "QA"), ("qc1", "QC"), ("mfg1", "Manufacturing"), ("adm", "Admin")]:
        security.add_user(conn, u, u.upper(), r, PW)
    master = tmp_path / "master.pdf"
    c = canvas.Canvas(str(master))
    c.drawString(100, 700, "Master body")
    c.save()
    e = types.SimpleNamespace(conn=conn, clock=clock, master=str(master), tmp=tmp_path,
                              **{u: security.login(conn, u, PW) for u in ("qa1", "qa2", "qc1", "mfg1", "adm")})
    wf.add_product(e.qa1, "Metformin HCl tablets", "MET")
    return e


def ok_print(no, header, path):
    return True


def effective(e, uploader, doc_type, code, cc, day=None):
    vid = wf.upload_document(uploader, doc_type, "MET", code, cc, e.master)
    wf.approve_version(e.qa1, vid)
    wf.make_effective(e.qa1, vid, day or e.clock.d.date(), confirm=True)
    return vid


def test_set_numbers_restart_each_year(env):
    with db.tx(env.conn):
        assert numbering.next_set_no(env.conn, dt.date(2026, 12, 3)) == "0001/26"
        assert numbering.next_set_no(env.conn, dt.date(2026, 12, 4)) == "0002/26"
        assert numbering.next_set_no(env.conn, dt.date(2027, 1, 2)) == "0001/27"


def test_batch_scheme_void_never_reused_and_lock(env):
    with db.tx(env.conn):
        b1, _ = numbering.reserve_batch(env.conn, "MET", dt.date(2026, 12, 3))
        b2, _ = numbering.reserve_batch(env.conn, "MET", dt.date(2026, 12, 3))
        assert (b1, b2) == ("B-MET-26-0001", "B-MET-26-0002")
        with pytest.raises(ValueError):
            numbering.void_batch(env.conn, b2, " ", "qa1")
        numbering.void_batch(env.conn, b2, "Indent cancelled", "qa1")
        b3, _ = numbering.reserve_batch(env.conn, "MET", dt.date(2026, 12, 3))
        assert b3 == "B-MET-26-0003"
    with pytest.raises(ValueError):
        numbering.set_scheme(env.conn, dict(numbering.DEFAULT_SCHEME), "qa1")


def test_batch_scheme_custom_monthly_reset(tmp_path):
    conn = db.connect(str(tmp_path / "s.db"))
    bad = {"prefix": "MFG", "use_product_code": False, "year": "YYYY", "month": False,
           "sep": "/", "pad": 3, "reset": "monthly"}
    with pytest.raises(ValueError, match="month"):  # would repeat numbers every month
        numbering.set_scheme(conn, bad, "qa1")
    numbering.set_scheme(conn, dict(bad, month=True), "qa1")
    with db.tx(conn):
        assert numbering.reserve_batch(conn, "MET", dt.date(2026, 11, 30))[0] == "MFG/2026/11/001"
        assert numbering.reserve_batch(conn, "MET", dt.date(2026, 12, 1))[0] == "MFG/2026/12/001"
        assert numbering.reserve_batch(conn, "MET", dt.date(2026, 12, 2))[0] == "MFG/2026/12/002"


def test_licence_states_and_tampering():
    key = Ed25519PrivateKey.generate()
    pub = key.public_key()
    m = "AAAA-BBBB-CCCC-DDDD"
    tok = lic.make_token(key, {"edition": "Pro", "machine": m, "customer": "X",
                               "issued": "2026-12-03", "expires": lic.add_years(dt.date(2026, 12, 3), 2).isoformat()})
    st = lambda d, **k: lic.license_status(tok, k.get("m", m), dt.date.fromisoformat(d), pub)
    assert st("2027-01-01")["state"] == "active" and not st("2027-01-01")["banner"]
    assert st("2028-10-10")["banner"]
    assert st("2028-12-20")["state"] == "grace" and st("2028-12-20")["writable"]
    assert st("2029-02-01")["state"] == "readonly" and not st("2029-02-01")["writable"]
    assert st("2027-01-01", m="ZZZZ")["state"] == "invalid"
    body, sig = tok.split(".")
    assert lic.license_status(body[:-2] + "xx." + sig, m, dt.date(2027, 1, 1), pub)["state"] == "invalid"
    assert lic.add_years(dt.date(2024, 2, 29), 2) == dt.date(2026, 2, 28)
    assert lic.trial_status(dt.date(2026, 12, 1), dt.date(2026, 12, 20))["state"] == "trial"
    assert lic.trial_status(dt.date(2026, 12, 1), dt.date(2027, 1, 5))["state"] == "expired"


def test_audit_trail_is_read_only_and_tamper_evident(env):
    ok, _ = db.verify_audit(env.conn)
    assert ok
    with pytest.raises(Exception):
        env.conn.execute("UPDATE audit SET user='x' WHERE id=1")
    env.conn.execute("DROP TRIGGER audit_no_update")
    env.conn.execute("UPDATE audit SET detail='forged' WHERE id=2")
    ok, bad = db.verify_audit(env.conn)
    assert not ok and bad == 2


def test_login_lockout(env):
    for _ in range(5):
        with pytest.raises(PermissionError):
            security.login(env.conn, "qc1", "wrong")
    with pytest.raises(PermissionError, match="locked"):
        security.login(env.conn, "qc1", PW)
    security.unlock(env.adm, "qc1")
    assert security.login(env.conn, "qc1", PW).role == "QC"


def test_mandatory_fields(env):
    with pytest.raises(ValueError):
        wf.upload_document(env.qc1, "QC format", "MET", "QC-1", " ", env.master)
    with pytest.raises(ValueError):
        wf.upload_document(env.qc1, "QC format", "XXX", "QC-1", "CC-1", env.master)
    vid = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-1", "CC-9", env.master)  # no batch size or market
    with pytest.raises(PermissionError):
        wf.approve_version(env.mfg1, vid)
    with pytest.raises(PermissionError):
        wf.upload_document(env.adm, "BPCR", "MET", "BPCR-2", "CC-9", env.master)


def test_full_flow_bpcr_print_return_and_batch_mapping(env):
    bp = effective(env, env.mfg1, "BPCR", "BPCR-MET-01", "CC-1")
    qc = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-2")
    r = wf.request_issue(env.mfg1, bp, 1)
    assert r["batch_no"] == "B-MET-26-0001"
    with pytest.raises(PermissionError):
        wf.approve_issue(env.mfg1, r["issue_id"], ok_print)
    out = wf.approve_issue(env.qa1, r["issue_id"], ok_print)
    assert out["message"] == "Print successful" and out["sets"] == ["0001/26"]
    q = wf.request_issue(env.qc1, qc, 2)
    out = wf.approve_issue(env.qa1, q["issue_id"], ok_print)
    assert out["sets"] == ["0002/26", "0003/26"]
    with pytest.raises(PermissionError):
        wf.request_issue(env.mfg1, qc, 1)
    with pytest.raises(ValueError):
        wf.return_set(env.qa1, "0002/26", "Used")  # batch needed
    with pytest.raises(ValueError):
        wf.return_set(env.qa1, "0002/26", "Used", "B-NOPE-1")
    wf.return_set(env.qa1, "0002/26", "Used", "B-MET-26-0001")
    wf.return_set(env.qa1, "0003/26", "Unused")
    with pytest.raises(ValueError):
        wf.return_set(env.qa1, "0003/26", "Unused")
    reg = {r["set_no"]: r for r in wf.issue_register(env.conn)}
    assert reg["0002/26"]["batch_no"] == "B-MET-26-0001" and reg["0003/26"]["status"] == "Unused"
    assert db.verify_audit(env.conn)[0]


def test_reject_voids_reserved_batch(env):
    bp = effective(env, env.mfg1, "BPCR", "BPCR-MET-01", "CC-1")
    r = wf.request_issue(env.mfg1, bp, 1)
    with pytest.raises(ValueError):
        wf.reject_issue(env.qa1, r["issue_id"], "")
    wf.reject_issue(env.qa1, r["issue_id"], "Wrong product")
    row = env.conn.execute("SELECT status,void_reason FROM batches WHERE batch_no=?", (r["batch_no"],)).fetchone()
    assert row["status"] == "Voided" and "Wrong product" in row["void_reason"]
    assert wf.request_issue(env.mfg1, bp, 1)["batch_no"] == "B-MET-26-0002"


def test_new_version_warns_then_obsoletes_old(env):
    v1 = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    q = wf.request_issue(env.qc1, v1, 1)
    wf.approve_issue(env.qa1, q["issue_id"], ok_print)
    v2 = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-2", env.master)
    assert env.conn.execute("SELECT version FROM versions WHERE id=?", (v2,)).fetchone()["version"] == 2
    wf.approve_version(env.qa1, v2)
    with pytest.raises(wf.WarningRequired) as w:
        wf.make_effective(env.qa1, v2, env.clock.d.date())
    assert w.value.info == {"obsoletes": 1, "open_copies": ["0001/26"]}
    wf.make_effective(env.qa1, v2, env.clock.d.date(), confirm=True)
    st = lambda i: env.conn.execute("SELECT status FROM versions WHERE id=?", (i,)).fetchone()["status"]
    assert (st(v1), st(v2)) == ("Obsolete", "Effective")
    with pytest.raises(ValueError):
        wf.request_issue(env.qc1, v1, 1)
    assert wf.retrieval_list(env.qa1, v1) == ["0001/26"]


def test_future_effective_date_keeps_old_until_due(env):
    v1 = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    v2 = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-2", env.master)
    wf.approve_version(env.qa1, v2)
    day = dt.date(2026, 12, 10)
    assert wf.make_effective(env.qa1, v2, day, confirm=True)["status"] == "Scheduled"
    st = lambda i: env.conn.execute("SELECT status FROM versions WHERE id=?", (i,)).fetchone()["status"]
    assert (st(v1), st(v2)) == ("Effective", "Scheduled")
    assert wf.apply_scheduled(env.qa1, dt.date(2026, 12, 9)) == 0
    assert wf.apply_scheduled(env.qa1, day) == 1
    assert (st(v1), st(v2)) == ("Obsolete", "Effective")


def test_print_failure_is_logged_and_number_not_reused(env):
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    q = wf.request_issue(env.qc1, v, 1)
    out = wf.approve_issue(env.qa1, q["issue_id"], lambda *a: False)
    assert out["message"] == "Print failed for 1 set(s)"
    assert env.conn.execute("SELECT status FROM sets WHERE set_no='0001/26'").fetchone()["status"] == "PrintFailed"
    q2 = wf.request_issue(env.qc1, v, 1)
    assert wf.approve_issue(env.qa1, q2["issue_id"], ok_print)["sets"] == ["0002/26"]
    assert env.conn.execute("SELECT 1 FROM audit WHERE action='PRINT_FAILED'").fetchone()


def test_stamp_adds_set_number_and_datetime_on_every_page(env, tmp_path):
    seen = []
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    q = wf.request_issue(env.qc1, v, 1)

    def fake_print(no, header, path):
        out = tmp_path / "out.pdf"
        stamp.stamp_pdf(path, str(out), header=header)
        seen.append("".join(p.extract_text() for p in PdfReader(str(out)).pages))
        return True

    wf.approve_issue(env.qa1, q["issue_id"], fake_print)
    assert "Set No: 0001/26" in seen[0] and "03 Dec 2026 10:42" in seen[0]
    wf.uncontrolled_copy(env.qc1, v, str(tmp_path / "unc.pdf"))
    assert "UNCONTROLLED COPY" in PdfReader(str(tmp_path / "unc.pdf")).pages[0].extract_text()


def test_set_numbers_restart_in_new_year_through_workflow(env):
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    last = wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 1)["issue_id"], ok_print)["sets"]
    assert last == ["0001/26"]
    env.clock.d = dt.datetime(2027, 1, 4, 9, 0)
    assert wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 2)["issue_id"], ok_print)["sets"] == ["0001/27", "0002/27"]


def test_duplicate_numbers_are_refused_by_the_database(env):
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 1)["issue_id"], ok_print)
    iid = env.conn.execute("SELECT id FROM issues").fetchone()["id"]
    with pytest.raises(Exception, match="UNIQUE"):
        env.conn.execute("INSERT INTO sets(issue_id,set_no) VALUES(?,?)", (iid, "0001/26"))
    with db.tx(env.conn):
        numbering.reserve_batch(env.conn, "MET", dt.date(2026, 12, 3))
    with pytest.raises(Exception, match="UNIQUE"):
        env.conn.execute("INSERT INTO batches(batch_no,status) VALUES('B-MET-26-0001','Reserved')")


def issued_set(env):
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 1)["issue_id"], ok_print)
    return v, "0001/26"


def test_reprint_reason_optional_in_base_mandatory_elsewhere(env):
    v, no = issued_set(env)
    rid = wf.request_reprint(env.qc1, no)  # Base: no reason needed
    assert rid
    wf.reject_reprint(env.qa1, rid, "Not needed")
    for edition in ("Pro", "MaxPro", "Trial"):
        with pytest.raises(ValueError, match="reason is required"):
            wf.request_reprint(env.qc1, no, "  ", edition=edition)
    assert wf.request_reprint(env.qc1, no, "Torn page", edition="Pro")


def test_reprint_marks_copy_keeps_set_number_and_counts(env):
    v, no = issued_set(env)
    seen = []
    rid = wf.request_reprint(env.qc1, no)
    with pytest.raises(PermissionError):
        wf.approve_reprint(env.qc1, rid, ok_print)  # requester cannot approve
    with pytest.raises(ValueError, match="already open"):
        wf.request_reprint(env.qc1, no)
    out = wf.approve_reprint(env.qa1, rid, lambda n, h, p: seen.append(h) or True)
    assert out == {"set_no": "0001/26", "copy": 1, "message": "Print successful"}
    assert "Set No: 0001/26" in seen[0] and "REPRINT 1" in seen[0] and "03 Dec 2026 10:42" in seen[0]
    wf.approve_reprint(env.qa1, wf.request_reprint(env.qc1, no), lambda n, h, p: seen.append(h) or True)
    assert "REPRINT 2" in seen[1]
    assert wf.issue_register(env.conn)[0]["reprints"] == 2
    assert env.conn.execute("SELECT COUNT(*) FROM sets").fetchone()[0] == 1  # no new set number used


def test_reprint_failed_print_can_be_retried_and_reject_needs_reason(env):
    v, no = issued_set(env)
    rid = wf.request_reprint(env.qc1, no)
    assert wf.approve_reprint(env.qa1, rid, lambda *a: False)["message"] == "Print failed"
    assert env.conn.execute("SELECT status FROM reprints").fetchone()["status"] == "PrintFailed"
    assert wf.approve_reprint(env.qa1, rid, ok_print)["copy"] == 1
    rid2 = wf.request_reprint(env.qc1, no)
    with pytest.raises(ValueError):
        wf.reject_reprint(env.qa1, rid2, " ")
    wf.reject_reprint(env.qa1, rid2, "Original found")
    assert db.verify_audit(env.conn)[0]


def test_reprint_blocked_for_obsolete_returned_or_wrong_role(env):
    v, no = issued_set(env)
    with pytest.raises(PermissionError):
        wf.request_reprint(env.mfg1, no)  # QC format belongs to QC
    wf.return_set(env.qa1, no, "Unused")
    with pytest.raises(ValueError, match="Only an issued set"):
        wf.request_reprint(env.qc1, no)
    v2, no2 = None, None
    v1 = effective(env, env.qc1, "QC format", "QC-FRM-200", "CC-5")
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v1, 1)["issue_id"], ok_print)
    n2 = wf.issue_register(env.conn)[-1]["set_no"]
    nv = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-200", "CC-6", env.master)
    wf.approve_version(env.qa1, nv)
    wf.make_effective(env.qa1, nv, env.clock.d.date(), confirm=True)
    with pytest.raises(ValueError, match="no longer effective"):
        wf.request_reprint(env.qc1, n2)
