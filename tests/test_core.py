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
    from cryptography.hazmat.primitives import serialization
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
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


# ---------------------------------------------------------------- phase 3
def test_contingency_master_prints_at_effective_time(env):
    heads = []
    pf = lambda n, h, p: heads.append((n, h)) or True
    vid = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    wf.approve_version(env.qa1, vid)
    info = wf.make_effective(env.qa1, vid, env.clock.d.date(), print_fn=pf)
    assert info["contingency"] == "printed"
    assert heads[0][0] == "CM-QC-FRM-118" and "CONTINGENCY MASTER" in heads[0][1] and "v01" in heads[0][1]
    assert env.conn.execute("SELECT ok FROM contingency_prints").fetchone()["ok"] == 1


def test_contingency_master_failure_can_be_reprinted_and_scheduled_prints_on_activation(env):
    vid = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    wf.approve_version(env.qa1, vid)
    assert wf.make_effective(env.qa1, vid, env.clock.d.date(), print_fn=lambda *a: False)["contingency"] == "failed"
    assert wf.print_contingency(env.qa1, vid, ok_print) == "printed"
    with pytest.raises(PermissionError):
        wf.print_contingency(env.qc1, vid, ok_print)
    v2 = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-2", env.master)
    wf.approve_version(env.qa1, v2)
    day = dt.date(2026, 12, 10)
    assert wf.make_effective(env.qa1, v2, day, confirm=True, print_fn=ok_print)["contingency"] == "after activation"
    seen = []
    assert wf.apply_scheduled(env.qa1, day, print_fn=lambda n, h, p: seen.append(h) or True) == 1
    assert "v02" in seen[0]
    with pytest.raises(ValueError):
        wf.print_contingency(env.qa1, vid, ok_print)  # v1 is obsolete now


def used_set_env(env):
    v, no = issued_set(env)
    env.conn.execute("INSERT INTO batches(batch_no,status) VALUES('B-MET-26-0001','Issued')")
    return v, no


def test_return_rules_by_edition(env):
    v, no = used_set_env(env)
    wf.return_set(env.qa1, no, "Used", "B-MET-26-0001")  # Base: no reason needed, nothing stored
    assert env.conn.execute("SELECT usage_reason FROM sets WHERE set_no=?", (no,)).fetchone()[0] is None
    for _ in range(2):
        wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 1)["issue_id"], ok_print)
    s2, s3 = "0002/26", "0003/26"
    with pytest.raises(ValueError, match="Usage reason is required"):
        wf.return_set(env.qa1, s2, "Used", "B-MET-26-0001", edition="Pro", password=PW)
    with pytest.raises(ValueError, match="incident number is required for Retest"):
        wf.return_set(env.qa1, s2, "Used", "B-MET-26-0001", usage_reason="Retest", edition="Pro", password=PW)
    wf.return_set(env.qa1, s2, "Used", "B-MET-26-0001", usage_reason="Retest", incident_no="INC-1", edition="Pro", password=PW)
    with pytest.raises(ValueError, match="deviation number is required"):
        wf.return_set(env.qa1, s3, "Lost or damaged", edition="Pro", password=PW)
    wf.return_set(env.qa1, s3, "Lost or damaged", edition="Base")  # Base: not needed
    row = env.conn.execute("SELECT usage_reason, incident_no FROM sets WHERE set_no=?", (s2,)).fetchone()
    assert (row["usage_reason"], row["incident_no"]) == ("Retest", "INC-1")


def test_second_original_for_same_batch_and_document_is_refused(env):
    v, no = used_set_env(env)
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 1)["issue_id"], ok_print)
    wf.return_set(env.qa1, no, "Used", "B-MET-26-0001", usage_reason="Original", edition="Pro", password=PW)
    with pytest.raises(ValueError, match="already has an Original"):
        wf.return_set(env.qa1, "0002/26", "Used", "B-MET-26-0001", usage_reason="Original", edition="Pro", password=PW)
    # a different document for the same batch may have its own Original
    v2 = effective(env, env.qc1, "QC format", "QC-FRM-200", "CC-7")
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v2, 1)["issue_id"], ok_print)
    wf.return_set(env.qa1, "0003/26", "Used", "B-MET-26-0001", usage_reason="Original", edition="Pro", password=PW)


def test_batch_usage_flags_multiple_sets(env):
    v, no = used_set_env(env)
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v, 1)["issue_id"], ok_print)
    wf.return_set(env.qa1, no, "Used", "B-MET-26-0001", usage_reason="Original", edition="Pro", password=PW)
    assert wf.batch_usage(env.conn)[0]["review"] is False
    wf.return_set(env.qa1, "0002/26", "Partly used", "B-MET-26-0001", usage_reason="OOS investigation",
                  incident_no="INC-9", edition="Pro", password=PW)
    b = wf.batch_usage(env.conn)[0]
    assert b["review"] and b["sets"] == 2 and "INC-9" in b["incidents"] and "OOS investigation" in b["reasons"]


def test_retrieval_destruction_and_reconciliation(env):
    v1 = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    wf.approve_issue(env.qa1, wf.request_issue(env.qc1, v1, 3)["issue_id"], ok_print)
    v2 = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-2", env.master)
    wf.approve_version(env.qa1, v2)
    with pytest.raises(ValueError, match="obsolete version"):
        wf.retrieve_set(env.qa1, "0001/26")  # v1 still effective
    wf.make_effective(env.qa1, v2, env.clock.d.date(), confirm=True)
    env.clock.d = dt.datetime(2026, 12, 8, 9, 0)
    age = {r["set_no"]: r for r in wf.pending_ageing(env.conn)}
    assert age["0001/26"]["days"] == 5 and age["0001/26"]["version_status"] == "Obsolete"
    wf.retrieve_set(env.qa1, "0001/26")
    wf.retrieve_set(env.qa1, "0002/26")
    row = wf.reconciliation(env.conn)[0]
    assert (row["issued"], row["awaiting"], row["pending"], row["closed"]) == (3, 2, 1, False)
    with pytest.raises(PermissionError, match="not part of this edition"):
        wf.record_destruction(env.qa1, ["0001/26"], "Shredding", "W. Witness", edition="Base")
    with pytest.raises(PermissionError, match="different person"):
        wf.record_destruction(env.qa1, ["0001/26"], "Shredding", "QA1", edition="Pro", password=PW)
    with pytest.raises(ValueError, match="witness is required"):
        wf.record_destruction(env.qa1, ["0001/26"], "Shredding", " ", edition="Pro", password=PW)
    with pytest.raises(ValueError, match="cannot be destroyed"):
        wf.record_destruction(env.qa1, ["0003/26"], "Shredding", "W. Witness", edition="Pro", password=PW)  # still out
    wf.record_destruction(env.qa1, ["0001/26", "0002/26"], "Shredding", "W. Witness", edition="Pro", password=PW)
    wf.retrieve_set(env.qa1, "0003/26")
    wf.record_destruction(env.qa1, ["0003/26"], "Incineration", "W. Witness", edition="MaxPro", password=PW)
    row = wf.reconciliation(env.conn)[0]
    assert (row["destroyed"], row["pending"], row["awaiting"], row["closed"]) == (3, 0, 0, True)
    assert db.verify_audit(env.conn)[0]


def test_old_database_is_upgraded(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE sets(id INTEGER PRIMARY KEY, issue_id INTEGER, set_no TEXT UNIQUE, printed_at TEXT, "
              "status TEXT, batch_no TEXT, returned_at TEXT, received_by TEXT)")
    c.commit(); c.close()
    conn = db.connect(path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sets)")}
    assert {"usage_reason", "incident_no", "deviation_no", "witness"} <= cols


# ---------------------------------------------------------------- phase 4: e-signature and SOP training
def test_esignature_requires_password_in_pro_only(env):
    vid = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    with pytest.raises(PermissionError, match="wrong password"):
        wf.approve_version(env.qa1, vid, edition="Pro")
    with pytest.raises(PermissionError, match="wrong password"):
        wf.approve_version(env.qa1, vid, edition="Pro", password="nope")
    assert env.conn.execute("SELECT status FROM versions WHERE id=?", (vid,)).fetchone()["status"] == "Draft"
    wf.approve_version(env.qa1, vid, edition="Pro", password=PW)
    sig = env.conn.execute("SELECT * FROM signatures").fetchone()
    assert (sig["username"], sig["meaning"], sig["ts"]) == ("qa1", "Approved", "2026-12-03 10:42:00")
    assert "Electronically signed by QA1 (qa1) on 2026-12-03 10:42:00. Meaning: Approved" == security.signature_text(sig)
    v2 = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-119", "CC-2", env.master)
    wf.approve_version(env.qa1, v2)  # Base: no password, no signature record
    assert env.conn.execute("SELECT COUNT(*) FROM signatures").fetchone()[0] == 1


def test_esignature_failures_lock_the_account(env):
    vid = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    for _ in range(5):
        with pytest.raises(PermissionError):
            wf.approve_version(env.qa2, vid, edition="Pro", password="bad")
    with pytest.raises(PermissionError, match="locked"):
        wf.approve_version(env.qa2, vid, edition="Pro", password=PW)
    assert env.conn.execute("SELECT COUNT(*) FROM audit WHERE action='ESIGN_FAILED'").fetchone()[0] == 5


def test_every_pro_action_is_signed(env):
    pro = dict(edition="Pro", password=PW)
    vid = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    wf.approve_version(env.qa1, vid, **pro)
    wf.make_effective(env.qa1, vid, env.clock.d.date(), **pro)
    q = wf.request_issue(env.qc1, vid, 2)
    wf.approve_issue(env.qa1, q["issue_id"], ok_print, **pro)
    rid = wf.request_reprint(env.qc1, "0001/26", "Torn", edition="Pro")
    wf.approve_reprint(env.qa1, rid, ok_print, **pro)
    env.conn.execute("INSERT INTO batches(batch_no,status) VALUES('B-1','Issued')")
    wf.return_set(env.qa1, "0001/26", "Used", "B-1", usage_reason="Original", **pro)
    with pytest.raises(PermissionError):
        wf.return_set(env.qa1, "0002/26", "Unused", edition="Pro")  # no password: nothing changes
    assert env.conn.execute("SELECT status FROM sets WHERE set_no='0002/26'").fetchone()["status"] == "Issued"
    wf.return_set(env.qa1, "0002/26", "Unused", **pro)
    wf.record_destruction(env.qa1, ["0002/26"], "Shredding", "W. Witness", **pro)
    meanings = [r["meaning"] for r in env.conn.execute("SELECT meaning FROM signatures ORDER BY id")]
    assert meanings == ["Approved", "Authorised effective date", "Approved issue", "Approved re-print",
                        "Received", "Received", "Destruction recorded"]
    assert db.verify_audit(env.conn)[0]


def make_sop(env, code="SOP-QA-014", cc="CC-1"):
    vid = wf.upload_document(env.qc1, "SOP", "MET", code, cc, env.master)
    wf.approve_version(env.qa1, vid)
    return vid


def test_sop_training_gate_in_pro_but_not_in_base(env):
    base_sop = make_sop(env)
    wf.make_effective(env.qa1, base_sop, env.clock.d.date())  # Base: no gate
    pro = dict(edition="Pro", password=PW)
    sop = make_sop(env, "SOP-QA-020")
    with pytest.raises(ValueError, match="Authorise usage"):
        wf.make_effective(env.qa1, sop, env.clock.d.date(), **pro)
    with pytest.raises(PermissionError):
        wf.issue_training_copy(env.qa1, sop, 1, ok_print, edition="Base")
    seen = []
    out = wf.issue_training_copy(env.qa1, sop, 2, lambda n, h, p: seen.append(h) or True, edition="Pro")
    assert out["sets"] == ["T-0001/26", "T-0002/26"] and "TRAINING COPY" in seen[0]
    with pytest.raises(ValueError, match="mandatory"):
        wf.authorise_usage(env.qa1, sop, "", **pro)
    with pytest.raises(ValueError, match="between 0 and 100"):
        wf.authorise_usage(env.qa1, sop, 120, **pro)
    people = [{"emp_id": "E10482", "name": "R. Sharma", "dept": "QC", "reason": "On leave"}]
    with pytest.raises(ValueError, match="reason is required"):
        wf.authorise_usage(env.qa1, sop, 92, pending=people, **pro)
    with pytest.raises(ValueError, match="List the pending"):
        wf.authorise_usage(env.qa1, sop, 92, reason="Leave", **pro)
    with pytest.raises(ValueError, match="mandatory for every person"):
        wf.authorise_usage(env.qa1, sop, 92, reason="Leave", pending=[dict(people[0], dept="")],
                           second_user="qa2", second_password=PW, **pro)
    with pytest.raises(PermissionError, match="second QA user"):
        wf.authorise_usage(env.qa1, sop, 92, reason="Leave", pending=people, **pro)
    with pytest.raises(PermissionError, match="second QA user"):
        wf.authorise_usage(env.qa1, sop, 92, reason="Leave", pending=people, second_user="qa1", second_password=PW, **pro)
    with pytest.raises(PermissionError, match="must be a QA user"):
        wf.authorise_usage(env.qa1, sop, 92, reason="Leave", pending=people, second_user="qc1", second_password=PW, **pro)
    with pytest.raises(PermissionError, match="wrong password"):
        wf.authorise_usage(env.qa1, sop, 92, reason="Leave", pending=people, second_user="qa2", second_password="bad", **pro)
    assert env.conn.execute("SELECT COUNT(*) FROM training_auth").fetchone()[0] == 0  # nothing saved by failures
    r = wf.authorise_usage(env.qa1, sop, 92, reason="Two analysts on leave until 10 Dec", pending=people,
                           second_user="qa2", second_password=PW, **pro)
    assert r["exception"] and r["pending"] == 1
    meanings = [x["meaning"] for x in env.conn.execute("SELECT meaning FROM signatures ORDER BY id")]
    assert meanings[-2:] == ["Authorised usage", "Confirmed training exception"]
    assert env.conn.execute("SELECT username FROM signatures ORDER BY id DESC LIMIT 1").fetchone()[0] == "qa2"
    with pytest.raises(ValueError, match="already authorised"):
        wf.authorise_usage(env.qa1, sop, 100, **pro)
    assert wf.pending_training(env.conn)[0]["emp_id"] == "E10482"
    wf.make_effective(env.qa1, sop, env.clock.d.date(), **pro)  # gate passed
    wf.close_pending_training(env.qa1, wf.pending_training(env.conn)[0]["id"])
    assert wf.pending_training(env.conn) == []
    with pytest.raises(ValueError, match="already closed"):
        wf.close_pending_training(env.qa1, 1)
    assert db.verify_audit(env.conn)[0]


def test_full_training_needs_no_second_signature_and_training_copies_are_reconciled(env):
    pro = dict(edition="Pro", password=PW)
    sop = make_sop(env)
    wf.issue_training_copy(env.qa1, sop, 1, ok_print, edition="Pro")
    assert wf.authorise_usage(env.qa1, sop, "100", **pro)["exception"] is False
    wf.make_effective(env.qa1, sop, env.clock.d.date(), **pro)
    assert wf.pending_training(env.conn) == []
    reg = wf.issue_register(env.conn)
    assert reg[0]["set_no"] == "T-0001/26" and wf.reconciliation(env.conn)[0]["pending"] == 1
    with pytest.raises(ValueError, match="after approval"):
        wf.issue_training_copy(env.qa1, sop, 1, ok_print, edition="Pro")  # already effective
    qc = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-3")
    with pytest.raises(ValueError, match="SOPs only"):
        wf.authorise_usage(env.qa1, qc, 100, **pro)


# ---------------------------------------------------------------- phase 5: offline registration
from docugate import offline  # noqa: E402


def test_offline_registration_rules(env):
    pro = dict(edition="Pro", password=PW)
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    issued = dt.datetime(2026, 12, 3, 9, 15)
    args = (env.qa1, "off-0001/26", v, "A. Kumar", "QC", issued, "DT-2026-007")
    with pytest.raises(PermissionError, match="not part of this edition"):
        offline.register_offline_set(*args, edition="Base")
    with pytest.raises(PermissionError, match="wrong password"):
        offline.register_offline_set(*args, edition="Pro")
    for bad, msg in (("OFF-1/26", "look like"), ("OFF-0000/26", "look like"), ("B-0001/26", "look like"),
                     ("OFF-0001/27", "year in the number")):
        with pytest.raises(ValueError, match=msg):
            offline.register_offline_set(env.qa1, bad, v, "A. Kumar", "QC", issued, "DT-1", **pro)
    for who, dept, ref in (("", "QC", "DT"), ("A", "", "DT"), ("A", "QC", " ")):
        with pytest.raises(ValueError, match="mandatory"):
            offline.register_offline_set(env.qa1, "OFF-0001/26", v, who, dept, issued, ref, **pro)
    with pytest.raises(ValueError, match="future"):
        offline.register_offline_set(env.qa1, "OFF-0001/26", v, "A", "QC", dt.datetime(2026, 12, 3, 11, 0), "DT", **pro)
    with pytest.raises(ValueError, match="not effective"):
        offline.register_offline_set(env.qa1, "OFF-0001/26", v, "A", "QC", dt.datetime(2026, 12, 2, 9, 0), "DT", **pro)
    with pytest.raises(PermissionError):
        offline.register_offline_set(env.qc1, "OFF-0001/26", v, "A", "QC", issued, "DT", **pro)  # QA only
    r = offline.register_offline_set(*args, **pro)
    assert r == {"offline_no": "OFF-0001/26", "late": False}
    with pytest.raises(ValueError, match="already registered"):
        offline.register_offline_set(*args, **pro)
    row = offline.offline_register(env.conn)[0]
    assert (row["issued_at"], row["entered_by"], row["status"]) == ("2026-12-03 09:15:00", "qa1", "Issued")
    assert env.conn.execute("SELECT meaning FROM signatures").fetchone()[0] == "Registered offline issue"
    # an offline set takes part in normal returns and reconciliation
    assert wf.reconciliation(env.conn)[0]["pending"] == 1
    wf.return_set(env.qa1, "OFF-0001/26", "Unused", **pro)
    assert wf.reconciliation(env.conn)[0]["awaiting"] == 1
    assert db.verify_audit(env.conn)[0]


def test_offline_late_entry_gaps_and_voids(env):
    pro = dict(edition="Pro", password=PW)
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1", day=dt.date(2026, 11, 28))
    env.clock.d = dt.datetime(2026, 12, 3, 10, 42)
    assert offline.register_offline_set(env.qa1, "OFF-0001/26", v, "A", "QC", dt.datetime(2026, 12, 1, 8, 0), "DT-1", **pro)["late"]
    assert not offline.register_offline_set(env.qa1, "OFF-0003/26", v, "A", "QC", dt.datetime(2026, 12, 3, 8, 0), "DT-1", **pro)["late"]
    assert offline.offline_gaps(env.conn) == ["OFF-0002/26"]
    with pytest.raises(ValueError, match="reason"):
        offline.void_offline_number(env.qa1, "OFF-0002/26", " ", edition="Pro")
    with pytest.raises(ValueError, match="registered"):
        offline.void_offline_number(env.qa1, "OFF-0003/26", "x", edition="Pro")
    with pytest.raises(PermissionError):
        offline.void_offline_number(env.qa1, "OFF-0002/26", "Spoiled", edition="Base")
    offline.void_offline_number(env.qa1, "OFF-0002/26", "Spoiled in the copier", edition="Pro")
    assert offline.offline_gaps(env.conn) == []
    with pytest.raises(ValueError, match="accounted for as unused"):
        offline.register_offline_set(env.qa1, "OFF-0002/26", v, "A", "QC", dt.datetime(2026, 12, 3, 8, 0), "DT", **pro)
    # late threshold is set by Admin
    with pytest.raises(PermissionError):
        offline.set_late_hours(env.qa1, 72)
    offline.set_late_hours(env.adm, 72)
    assert not offline.register_offline_set(env.qa1, "OFF-0004/26", v, "A", "QC", dt.datetime(2026, 12, 1, 8, 0), "DT", **pro)["late"]


def test_offline_copy_of_a_version_that_was_effective_at_the_time(env):
    pro = dict(edition="Pro", password=PW)
    v1 = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1", day=dt.date(2026, 12, 1))
    v2 = wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-2", env.master)
    wf.approve_version(env.qa1, v2)
    wf.make_effective(env.qa1, v2, dt.date(2026, 12, 5), confirm=True, today=dt.date(2026, 12, 5))
    env.clock.d = dt.datetime(2026, 12, 10, 9, 0)
    offline.register_offline_set(env.qa1, "OFF-0001/26", v1, "A", "QC", dt.datetime(2026, 12, 3, 8, 0), "DT", **pro)
    with pytest.raises(ValueError, match="not effective"):
        offline.register_offline_set(env.qa1, "OFF-0002/26", v1, "A", "QC", dt.datetime(2026, 12, 7, 8, 0), "DT", **pro)
    offline.register_offline_set(env.qa1, "OFF-0002/26", v2, "A", "QC", dt.datetime(2026, 12, 7, 8, 0), "DT", **pro)


def test_offline_dual_verification_in_maxpro(env):
    v = effective(env, env.qc1, "QC format", "QC-FRM-118", "CC-1")
    mx = dict(edition="MaxPro", password=PW)
    offline.register_offline_set(env.qa1, "OFF-0001/26", v, "A", "QC", dt.datetime(2026, 12, 3, 8, 0), "DT", **mx)
    with pytest.raises(PermissionError, match="not part of this edition"):
        offline.verify_offline_set(env.qa2, "OFF-0001/26", edition="Pro", password=PW)
    with pytest.raises(PermissionError, match="cannot verify"):
        offline.verify_offline_set(env.qa1, "OFF-0001/26", **mx)
    with pytest.raises(PermissionError, match="wrong password"):
        offline.verify_offline_set(env.qa2, "OFF-0001/26", edition="MaxPro", password="bad")
    offline.verify_offline_set(env.qa2, "OFF-0001/26", **mx)
    assert offline.offline_register(env.conn)[0]["verified_by"] == "qa2"
    with pytest.raises(ValueError, match="already verified"):
        offline.verify_offline_set(env.qa2, "OFF-0001/26", **mx)


# ---------------------------------------------------------------- phase 6: extra fields and numbering schemes
from docugate import fields, schemes  # noqa: E402


def test_extra_fields_rules_by_edition(env):
    pro = dict(edition="Pro", password=PW)
    with pytest.raises(PermissionError, match="not part of this edition"):
        fields.define_field(env.qa1, "Upload", "Pack style", "choice", "Blister,Bottle")
    with pytest.raises(PermissionError, match="wrong password"):
        fields.define_field(env.qa1, "Upload", "Pack style", "choice", "Blister,Bottle", edition="Pro")
    with pytest.raises(PermissionError):
        fields.define_field(env.qc1, "Upload", "Pack style", "choice", "Blister,Bottle", **pro)  # QA only
    for args, msg in ((("Upload", "", "text"), "label"), (("Upload", "X", "money"), "Type"), (("Other", "X", "text"), "Form"),
                      (("Upload", "Pack", "choice", "OnlyOne"), "at least two")):
        with pytest.raises(ValueError, match=msg):
            fields.define_field(env.qa1, *args, **pro)
    fid = fields.define_field(env.qa1, "Upload", "Pack style", "choice", "Blister, Bottle", True, **pro)
    with pytest.raises(ValueError, match="already exists"):
        fields.define_field(env.qa1, "Upload", "Pack style", "text", **pro)
    with pytest.raises(PermissionError, match="Conditional"):
        fields.define_field(env.qa1, "Upload", "Customer", "text", cond_kind="product", cond_value="MET", **pro)
    fields.define_field(env.qa1, "Upload", "Customer", "text", cond_kind="product", cond_value="MET",
                        edition="MaxPro", password=PW)
    assert env.conn.execute("SELECT meaning FROM signatures").fetchone()[0] == "Approved extra field"
    assert fid


def test_extra_fields_are_validated_stored_and_shown(env):
    pro = dict(edition="Pro", password=PW)
    pack = fields.define_field(env.qa1, "Upload", "Pack style", "choice", "Blister,Bottle", True, **pro)
    qty = fields.define_field(env.qa1, "Upload", "Pack size", "number", **pro)
    due = fields.define_field(env.qa1, "Upload", "Review due", "date", **pro)
    args = (env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    with pytest.raises(ValueError, match="Pack style is required"):
        wf.upload_document(*args)
    with pytest.raises(ValueError, match="must be one of"):
        wf.upload_document(*args, extras={pack: "Tube"})
    with pytest.raises(ValueError, match="must be a number"):
        wf.upload_document(*args, extras={pack: "Bottle", qty: "ten"})
    with pytest.raises(ValueError, match="must be a date"):
        wf.upload_document(*args, extras={pack: "Bottle", due: "31/12/2026"})
    with pytest.raises(ValueError, match="does not apply"):
        wf.upload_document(*args, extras={pack: "Bottle", 999: "x"})
    assert env.conn.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 0  # nothing saved by failures
    vid = wf.upload_document(*args, extras={str(pack): "Bottle", qty: "30", due: "2027-06-01"})
    assert fields.values_for(env.conn, "Upload", vid) == [("Pack style", "Bottle"), ("Pack size", "30"),
                                                          ("Review due", "2027-06-01")]
    fields.retire_field(env.qa1, due, edition="Pro")
    assert [f["label"] for f in fields.fields_for(env.conn, "Upload")] == ["Pack style", "Pack size"]
    assert fields.values_for(env.conn, "Upload", vid)[2] == ("Review due", "2027-06-01")  # history kept
    wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-119", "CC-2", env.master, extras={pack: "Blister"})


def test_extra_fields_on_indent_and_conditions(env):
    mx = dict(edition="MaxPro", password=PW)
    line = fields.define_field(env.qa1, "Indent", "Line", "text", "", True, **mx)
    bp_only = fields.define_field(env.qa1, "Upload", "Customer", "text", "", True, "doc_type", "BPCR", **mx)
    met_only = fields.define_field(env.qa1, "Upload", "Tablet colour", "text", "", True, "product", "MET", **mx)
    # a QC format needs neither condition-bound field: it is not a BPCR, but the product is MET
    with pytest.raises(ValueError, match="Tablet colour is required"):
        wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master)
    wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master, extras={met_only: "White"})
    wf.add_product(env.qa1, "Atorvastatin tablets", "ATO")
    wf.upload_document(env.qc1, "QC format", "ATO", "QC-FRM-300", "CC-1", env.master)  # neither field applies
    bp = wf.upload_document(env.mfg1, "BPCR", "ATO", "BPCR-ATO-01", "CC-1", env.master, extras={bp_only: "Acme"})
    wf.approve_version(env.qa1, bp)
    wf.make_effective(env.qa1, bp, env.clock.d.date())
    with pytest.raises(ValueError, match="Line is required"):
        wf.request_issue(env.mfg1, bp, 1)
    r = wf.request_issue(env.mfg1, bp, 1, extras={line: "Line 3"})
    assert fields.values_for(env.conn, "Indent", r["issue_id"]) == [("Line", "Line 3")]


def test_named_scheme_rules_and_use_at_indent(env):
    pro = dict(edition="Pro", password=PW)
    cfg = {"prefix": "TAB", "use_product_code": True, "year": "YY", "sep": "-", "pad": 4, "reset": "yearly"}
    with pytest.raises(PermissionError, match="not part of this edition"):
        schemes.define_scheme(env.qa1, "Tablets", cfg)
    with pytest.raises(PermissionError, match="wrong password"):
        schemes.define_scheme(env.qa1, "Tablets", cfg, edition="Pro")
    with pytest.raises(ValueError, match="month"):
        schemes.define_scheme(env.qa1, "Bad", dict(cfg, reset="monthly"), **pro)
    with pytest.raises(PermissionError, match="Site-specific"):
        schemes.define_scheme(env.qa1, "Sited", dict(cfg, site="S1"), **pro)
    schemes.define_scheme(env.qa1, "Tablets", cfg, **pro)
    schemes.define_scheme(env.qa1, "Capsules", dict(cfg, prefix="CAP", sep="/"), **pro)
    with pytest.raises(ValueError, match="already exists"):
        schemes.define_scheme(env.qa1, "Tablets", cfg, **pro)
    with pytest.raises(ValueError, match="BPCR documents only"):
        wf.upload_document(env.qc1, "QC format", "MET", "QC-FRM-118", "CC-1", env.master, scheme_name="Tablets")
    with pytest.raises(ValueError, match="No active numbering scheme"):
        wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-01", "CC-1", env.master, scheme_name="Nope")
    bp = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-01", "CC-1", env.master, scheme_name="Tablets")
    cp = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-02", "CC-1", env.master, scheme_name="Capsules")
    plain = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-03", "CC-1", env.master)  # default scheme
    for v in (bp, cp, plain):
        wf.approve_version(env.qa1, v)
        wf.make_effective(env.qa1, v, env.clock.d.date())
    assert wf.request_issue(env.mfg1, bp, 1)["batch_no"] == "TAB-MET-26-0001"
    assert wf.request_issue(env.mfg1, bp, 1)["batch_no"] == "TAB-MET-26-0002"
    assert wf.request_issue(env.mfg1, cp, 1)["batch_no"] == "CAP/MET/26/0001"  # own counter
    assert wf.request_issue(env.mfg1, plain, 1)["batch_no"] == "B-MET-26-0001"  # default scheme untouched
    with pytest.raises(ValueError, match="already uses the 'Tablets'"):
        wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-01", "CC-2", env.master, scheme_name="Capsules")
    v2 = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-01", "CC-2", env.master)  # inherits the scheme
    assert env.conn.execute("SELECT scheme_name FROM documents WHERE doc_code='BPCR-MET-01'").fetchone()[0] == "Tablets"


def test_scheme_revision_keeps_numbers_and_counter(env):
    pro = dict(edition="Pro", password=PW)
    cfg = {"prefix": "TAB", "use_product_code": True, "year": "YY", "sep": "-", "pad": 4, "reset": "yearly"}
    schemes.define_scheme(env.qa1, "Tablets", cfg, **pro)
    bp = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-01", "CC-1", env.master, scheme_name="Tablets")
    wf.approve_version(env.qa1, bp)
    wf.make_effective(env.qa1, bp, env.clock.d.date())
    assert wf.request_issue(env.mfg1, bp, 1)["batch_no"] == "TAB-MET-26-0001"
    assert schemes.list_schemes(env.conn)[0]["locked"] is True
    with pytest.raises(LookupError):
        schemes.revise_scheme(env.qa1, "Missing", cfg, **pro)
    schemes.revise_scheme(env.qa1, "Tablets", dict(cfg, prefix="TB"), **pro)
    rows = {(r["version"], r["status"]): r for r in schemes.list_schemes(env.conn)}
    assert set(rows) == {(1, "Retired"), (2, "Active")} and rows[(1, "Retired")]["used"] == 1 and not rows[(2, "Active")]["locked"]
    assert rows[(2, "Active")]["example"] == "TB-MET-26-0001"
    assert wf.request_issue(env.mfg1, bp, 1)["batch_no"] == "TB-MET-26-0002"  # counter carries on, old numbers stay
    assert env.conn.execute("SELECT COUNT(*) FROM batches WHERE batch_no='TAB-MET-26-0001'").fetchone()[0] == 1


def test_two_schemes_that_would_repeat_a_number_are_refused_clearly(env):
    pro = dict(edition="Pro", password=PW)
    cfg = {"prefix": "B", "use_product_code": True, "year": "YY", "sep": "-", "pad": 4, "reset": "yearly"}
    schemes.define_scheme(env.qa1, "Same", cfg, **pro)
    bp1 = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-01", "CC-1", env.master, scheme_name="Same")
    bp2 = wf.upload_document(env.mfg1, "BPCR", "MET", "BPCR-MET-02", "CC-1", env.master)  # default scheme: also B-MET-26-0001
    for v in (bp1, bp2):
        wf.approve_version(env.qa1, v)
        wf.make_effective(env.qa1, v, env.clock.d.date())
    assert wf.request_issue(env.mfg1, bp1, 1)["batch_no"] == "B-MET-26-0001"
    with pytest.raises(ValueError, match="Another scheme produces the same number"):
        wf.request_issue(env.mfg1, bp2, 1)
    assert env.conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0] == 1  # the failed request left nothing behind


def test_site_code_in_maxpro_numbering(env):
    mx = dict(edition="MaxPro", password=PW)
    cfg = {"prefix": "B", "site": "VZ1", "use_product_code": True, "year": "YY", "sep": "-", "pad": 4, "reset": "yearly"}
    schemes.define_scheme(env.qa1, "Vizag", cfg, **mx)
    assert schemes.list_schemes(env.conn)[0]["example"] == "B-VZ1-MET-26-0001"
    with pytest.raises(ValueError, match="Site code"):
        schemes.define_scheme(env.qa1, "Bad", dict(cfg, site="TOOLONG"), **mx)
