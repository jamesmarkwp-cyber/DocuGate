import datetime as dt
import os
import types

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

from docugate import db, security, ui, workflow as wf  # noqa: E402

PW = "Passw0rd!"
TRIAL = {"state": "trial", "days_left": 28, "watermark": True, "set_cap": 25, "writable": True, "edition": "Trial"}


class FakeDialogs:
    def __init__(self):
        self.infos, self.errors = [], []

    def info(self, parent, text):
        self.infos.append(text)

    def error(self, parent, text):
        self.errors.append(text)

    def confirm(self, parent, text):
        self.infos.append("CONFIRM: " + text)
        return True

    def ask_text(self, parent, label):
        return "Wrong product", True

    def ask_password(self, parent, label):
        self.infos.append("SIGN: " + label.splitlines()[0])
        return PW, True

    def ask_int(self, parent, label, default, low, high):
        return default, True


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(ui.QSS)
    monkeypatch.setattr(db, "now", lambda: dt.datetime(2026, 12, 3, 10, 42))
    fake = FakeDialogs()
    monkeypatch.setattr(ui, "dialogs", fake)
    monkeypatch.setattr(QDialog, "exec", lambda self: QDialog.Accepted)
    conn = db.connect(str(tmp_path / "g.db"))
    for u, r in [("qa1", "QA"), ("qa2", "QA"), ("qc1", "QC"), ("adm", "Admin")]:
        security.add_user(conn, u, u.upper(), r, PW)
    master = tmp_path / "m.pdf"
    c = canvas.Canvas(str(master))
    c.drawString(100, 700, "Master")
    c.save()
    sess = {u: security.login(conn, u, PW) for u in ("qa1", "qc1", "adm")}
    win = ui.MainWindow(conn, sess["qa1"], str(tmp_path), dict(TRIAL), print_fn=lambda *a: True)
    return types.SimpleNamespace(app=app, conn=conn, sess=sess, win=win, fake=fake, master=str(master))


def pick(tab, row=0):
    tab.table.selectRow(row)


def test_base_workflow_through_the_screens(app_env):
    e, w = app_env, app_env.win
    tab = lambda cls: next(t for t in w.tab_objs if isinstance(t, cls))
    admin, docs, issue, returns, regs, dash = (tab(ui.AdminTab), tab(ui.DocumentsTab), tab(ui.IssueTab),
                                               tab(ui.ReturnsTab), tab(ui.RegistersTab), tab(ui.DashboardTab))
    admin.pname.setText("Metformin HCl tablets")
    admin.pcode.setText("met")
    admin.add_product()
    assert "Product added" in e.fake.infos[-1]
    vid = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-1", e.master)
    w.refresh_all()
    assert docs.table.rowCount() == 1 and dash.values["Awaiting approval"].text() == "1"
    pick(docs)
    docs.approve()
    pick(docs)
    docs.effective()
    assert docs.table.item(0, 4).text() == "Effective"
    w.set_session(e.sess["qc1"])
    assert issue.doc.count() == 1 and not docs.btn["Approve"].isEnabled()
    issue.sets.setValue(2)
    issue.request()
    w.set_session(e.sess["qa1"])
    pick(issue)
    issue.approve()
    assert "Print successful" in e.fake.infos[-1] and "0001/26, 0002/26" in e.fake.infos[-1]
    assert returns.set.count() == 2
    returns.status.setCurrentText("Unused")
    returns.receive()
    assert returns.set.count() == 1
    regs.check()
    assert "intact" in e.fake.infos[-1]
    returns.status.setCurrentText("Used")
    returns.receive()  # no batch chosen: must be refused with a message
    assert "batch number is required" in e.fake.errors[-1].lower()
    # re-print: Trial uses MaxPro rules, so the reason is mandatory
    rp = tab(ui.ReprintTab)
    w.set_session(e.sess["qc1"])
    assert rp.set.count() == 1 and "required" in rp.reason.placeholderText()
    rp.request()
    assert "reason is required" in e.fake.errors[-1].lower()
    rp.reason.setText("Page 3 torn")
    rp.request()
    w.set_session(e.sess["qa1"])
    pick(rp)
    rp.approve()
    assert "Print successful" in e.fake.infos[-1] and "REPRINT 1" in e.fake.infos[-1]
    shots = os.environ.get("DOCUGATE_SHOTS")
    if shots:
        os.makedirs(shots, exist_ok=True)
        w.show()
        for i, name in enumerate(("dashboard", "documents", "training", "issue", "reprint", "returns", "destruction",
                                 "registers", "admin")):
            w.tabs.setCurrentIndex(i)
            w.grab().save(f"{shots}/{name}.png")


def test_new_version_confirmation_and_read_only_mode(app_env):
    e, w = app_env, app_env.win
    wf.add_product(e.sess["qa1"], "Metformin HCl tablets", "MET")
    docs = w.tab_objs[1]
    v1 = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-1", e.master)
    wf.approve_version(e.sess["qa1"], v1)
    wf.make_effective(e.sess["qa1"], v1, dt.date(2026, 12, 3))
    v2 = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-2", e.master)
    wf.approve_version(e.sess["qa1"], v2)
    w.refresh_all()
    docs.table.selectRow(0)  # newest version first
    docs.effective()
    assert any(m.startswith("CONFIRM") and "obsoleted automatically" in m for m in e.fake.infos)
    w.lic = {"state": "readonly", "writable": False, "reason": ""}
    w.refresh_all()
    assert not docs.btn["Upload"].isEnabled() and "read-only" in w.banner.text()


def test_trial_cap_banner_and_store_master(app_env, tmp_path):
    e, w = app_env, app_env.win
    assert "Trial version" in ui.banner_text(TRIAL)
    assert "Grace period: 20 days" in ui.banner_text({"state": "grace", "days_left": -10})
    wf.add_product(e.sess["qa1"], "Metformin HCl tablets", "MET")
    v = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-1", e.master)
    wf.approve_version(e.sess["qa1"], v)
    wf.make_effective(e.sess["qa1"], v, dt.date(2026, 12, 3))
    iid = wf.request_issue(e.sess["qc1"], v, 26)["issue_id"]
    with pytest.raises(ValueError, match="Trial limit"):
        w.check_trial_cap(iid)
    stored = ui.store_master(e.master, str(tmp_path / "home"))
    assert stored.endswith(".pdf") and os.path.exists(stored)
    assert len(os.listdir(tmp_path / "home" / "originals")) == 1


def test_reprint_reason_optional_in_base(app_env):
    e, w = app_env, app_env.win
    w.lic = {"state": "active", "writable": True, "edition": "Base", "days_left": 300, "banner": False}
    wf.add_product(e.sess["qa1"], "Metformin HCl tablets", "MET")
    v = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-1", e.master)
    wf.approve_version(e.sess["qa1"], v)
    wf.make_effective(e.sess["qa1"], v, dt.date(2026, 12, 3))
    wf.approve_issue(e.sess["qa1"], wf.request_issue(e.sess["qc1"], v, 1)["issue_id"], lambda *a: True)
    w.set_session(e.sess["qc1"])
    rp = next(t for t in w.tab_objs if isinstance(t, ui.ReprintTab))
    assert "optional" in rp.reason.placeholderText()
    rp.request()  # no reason: allowed in Base
    assert not e.fake.errors and rp.table.rowCount() == 1


def test_retrieval_and_destruction_screens_in_pro_and_hidden_in_base(app_env):
    e, w = app_env, app_env.win
    w.lic = {"state": "active", "writable": True, "edition": "Pro", "days_left": 300, "banner": False}
    tab = lambda cls: next(t for t in w.tab_objs if isinstance(t, cls))
    wf.add_product(e.sess["qa1"], "Metformin HCl tablets", "MET")
    v1 = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-1", e.master)
    wf.approve_version(e.sess["qa1"], v1)
    wf.make_effective(e.sess["qa1"], v1, dt.date(2026, 12, 3))
    wf.approve_issue(e.sess["qa1"], wf.request_issue(e.sess["qc1"], v1, 2)["issue_id"], lambda *a: True)
    v2 = wf.upload_document(e.sess["qc1"], "QC format", "MET", "QC-FRM-118", "CC-2", e.master)
    wf.approve_version(e.sess["qa1"], v2)
    wf.make_effective(e.sess["qa1"], v2, dt.date(2026, 12, 3), confirm=True)
    w.refresh_all()
    returns, dest = tab(ui.ReturnsTab), tab(ui.DestructionTab)
    assert not returns.table.isColumnHidden(5)  # days pending shown in Pro
    for _ in range(2):
        returns.table.selectRow(0)
        returns.retrieve()
    assert returns.table.rowCount() == 0 and dest.todo.rowCount() == 2
    assert dest.recon.item(0, 9).text() == "Open"
    shots = os.environ.get("DOCUGATE_SHOTS")
    if shots:
        w.show()
        w.tabs.setCurrentIndex(w.tab_objs.index(dest))
        w.grab().save(f"{shots}/destruction.png")
    dest.record()  # nothing selected
    assert "at least one copy" in e.fake.errors[-1]
    dest.todo.selectAll()
    dest.record()  # no witness
    assert "witness is required" in e.fake.errors[-1]
    dest.witness.setText("W. Witness")
    dest.todo.selectAll()
    dest.record()
    assert "2 copy" in e.fake.infos[-1] and dest.recon.item(0, 9).text() == "Closed"
    # Base edition: the destruction tab disappears and the engine refuses
    w.lic = {"state": "active", "writable": True, "edition": "Base", "days_left": 300, "banner": False}
    w.refresh_all()
    assert not w.tabs.isTabVisible(w.tab_objs.index(dest)) and returns.table.isColumnHidden(5)
    with pytest.raises(PermissionError):
        wf.record_destruction(e.sess["qa1"], ["0001/26"], "Shredding", "W. Witness", edition="Base")


def test_training_gate_and_signatures_through_the_screens(app_env, monkeypatch):
    e, w = app_env, app_env.win
    w.lic = {"state": "active", "writable": True, "edition": "Pro", "days_left": 300, "banner": False}
    tab = lambda cls: next(x for x in w.tab_objs if isinstance(x, cls))
    docs, training, regs = tab(ui.DocumentsTab), tab(ui.TrainingTab), tab(ui.RegistersTab)
    wf.add_product(e.sess["qa1"], "Metformin HCl tablets", "MET")
    wf.upload_document(e.sess["qc1"], "SOP", "MET", "SOP-QA-014", "CC-1", e.master)
    w.refresh_all()
    docs.table.selectRow(0)
    docs.approve()
    assert any(m.startswith("SIGN: Electronic signature: Approved") for m in e.fake.infos)
    docs.table.selectRow(0)
    docs.effective()  # the training gate stops it
    assert "Authorise usage" in e.fake.errors[-1]
    training.table.selectRow(0)
    training.issue_training()
    assert "T-0001/26" in e.fake.infos[-1]

    class StubDialog:
        def __init__(self, parent=None):
            pass

        def exec(self):
            return QDialog.Accepted

        def values(self):
            return {"pct": "92", "reason": "Two analysts on leave", "second_user": "qa2", "second_password": PW,
                    "pending": [{"emp_id": "E10482", "name": "R. Sharma", "dept": "QC", "reason": "On leave"}]}

    monkeypatch.setattr(ui, "AuthoriseDialog", StubDialog)
    training.table.selectRow(0)
    training.authorise()
    assert "1 person(s)" in e.fake.infos[-1] and training.pending.rowCount() == 1
    assert training.table.item(0, 5).text() == "92%"
    docs.table.selectRow(0)
    docs.effective()
    assert docs.table.item(0, 4).text() == "Effective"
    training.pending.selectRow(0)
    training.close_one()
    assert training.pending.rowCount() == 0
    assert regs.signatures.rowCount() >= 4 and not e.fake.errors[1:]
    shots = os.environ.get("DOCUGATE_SHOTS")
    if shots:
        w.show()
        w.tabs.setCurrentIndex(w.tab_objs.index(training))
        w.grab().save(f"{shots}/training.png")
