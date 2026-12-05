"""Desktop screens (PySide6) for the Base workflow."""
import datetime as dt
import os
import shutil
import sqlite3
import uuid
from pathlib import Path

from PySide6.QtCore import QDate, QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget)

from . import db, features, licensing, numbering, security, stamp, workflow as wf

QSS = """
QWidget { font-size: 13px; }
QMainWindow, QDialog { background: #f5f8f8; }
QPushButton { background: #0f4c5c; color: white; border: 0; border-radius: 4px; padding: 6px 14px; }
QPushButton:disabled { background: #b8c4c8; }
QGroupBox { font-weight: 600; border: 1px solid #b8c4c8; border-radius: 6px; margin-top: 10px; padding: 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; color: #0f4c5c; }
QTabBar::tab { padding: 8px 12px; }
QTabBar::tab:selected { color: #0f4c5c; font-weight: 600; }
QHeaderView::section { background: #0f4c5c; color: white; padding: 4px; border: 0; }
#banner { background: #fff3cd; color: #6b5200; padding: 6px 12px; }
#tile { background: white; border: 1px solid #b8c4c8; border-radius: 6px; }
"""


class Dialogs:
    """All message boxes go through here so tests can replace them."""
    def info(self, parent, text):
        QMessageBox.information(parent, "DocuGate", text)

    def error(self, parent, text):
        QMessageBox.warning(parent, "DocuGate", text)

    def confirm(self, parent, text):
        return QMessageBox.question(parent, "DocuGate", text) == QMessageBox.Yes

    def ask_text(self, parent, label):
        return QInputDialog.getText(parent, "DocuGate", label)


dialogs = Dialogs()
ERRORS = (ValueError, PermissionError, LookupError, FileNotFoundError, sqlite3.IntegrityError, RuntimeError)


def guarded(fn):
    def wrapper(self, *a):
        try:
            return fn(self)
        except ERRORS as e:
            dialogs.error(self, str(e))
    return wrapper


def make_table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.verticalHeader().setVisible(False)
    return t


def fill(t, rows, ids=None):
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            item = QTableWidgetItem("" if v is None else str(v))
            if c == 0 and ids:
                item.setData(Qt.UserRole, ids[r])
            t.setItem(r, c, item)


def selected_id(t):
    r = t.currentRow()
    if r < 0:
        raise ValueError("Select a row first")
    return t.item(r, 0).data(Qt.UserRole)


def selected_text(t, col=0):
    r = t.currentRow()
    if r < 0:
        raise ValueError("Select a row first")
    return t.item(r, col).text()


def store_master(src, home):
    """Convert to PDF if needed and keep master and original inside the data folder."""
    home = Path(home)
    (home / "masters").mkdir(parents=True, exist_ok=True)
    (home / "originals").mkdir(parents=True, exist_ok=True)
    key = uuid.uuid4().hex
    shutil.copy(src, home / "originals" / (key + Path(src).suffix.lower()))
    pdf = stamp.ensure_pdf(src, str(home / "masters"))
    dest = home / "masters" / f"{key}.pdf"
    if Path(pdf).resolve() == Path(src).resolve():
        shutil.copy(pdf, dest)
    else:
        os.replace(pdf, dest)
    return str(dest)


def banner_text(lic):
    s = lic["state"]
    if s == "trial":
        return f"Trial version: {lic['days_left']} days left. Printouts are watermarked. Limit {lic['set_cap']} sets."
    if s == "expired":
        return "Trial has ended. The application is read-only."
    if s == "readonly":
        return "Licence expired. The application is read-only. Enter a renewal key in Admin."
    if s == "grace":
        return f"Licence expired. Grace period: {30 + lic['days_left']} days left. Renew now."
    if s == "invalid":
        return "Licence not valid: " + lic.get("reason", "")
    return f"Licence expires in {lic['days_left']} days." if lic.get("banner") else ""


# ---------------------------------------------------------------- login
class LoginDialog(QDialog):
    def __init__(self, conn, title="Sign in"):
        super().__init__()
        self.conn, self.session = conn, None
        self.setWindowTitle("DocuGate")
        lay = QVBoxLayout(self)
        head = QLabel("<h2 style='color:#0f4c5c'>DocuGate</h2>" + title)
        self.user, self.pw, self.err = QLineEdit(), QLineEdit(), QLabel()
        self.pw.setEchoMode(QLineEdit.Password)
        self.err.setStyleSheet("color:#b00020")
        form = QFormLayout()
        form.addRow("User ID", self.user)
        form.addRow("Password", self.pw)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        for w in (head, form, self.err, bb):
            lay.addLayout(w) if isinstance(w, QFormLayout) else lay.addWidget(w)

    def accept(self):
        try:
            self.session = security.login(self.conn, self.user.text().strip(), self.pw.text())
        except PermissionError as e:
            self.err.setText(str(e))
            self.pw.clear()
            return
        super().accept()


class UploadDialog(QDialog):
    def __init__(self, conn):
        super().__init__()
        self.setWindowTitle("Upload document")
        self.type = QComboBox()
        self.type.addItems(wf.DOC_TYPES)
        self.product = QComboBox()
        for p in wf.list_products(conn):
            self.product.addItem(f"{p['name']} ({p['code']})", p["code"])
        self.code, self.cc, self.file = QLineEdit(), QLineEdit(), QLineEdit()
        browse = QPushButton("Browse")
        browse.clicked.connect(self.pick)
        row = QHBoxLayout()
        row.addWidget(self.file)
        row.addWidget(browse)
        form = QFormLayout(self)
        form.addRow("Document type", self.type)
        form.addRow("Product name", self.product)
        form.addRow("Document code", self.code)
        form.addRow("Change control no.", self.cc)
        form.addRow("Version", QLabel("Proposed by the application"))
        form.addRow("Word or PDF file", row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def pick(self):
        f, _ = QFileDialog.getOpenFileName(self, "Select file", "", "Documents (*.docx *.pdf)")
        if f:
            self.file.setText(f)


# ---------------------------------------------------------------- tabs
class Tab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win

    @property
    def conn(self):
        return self.win.conn

    @property
    def s(self):
        return self.win.session

    def refresh(self):
        pass

    def apply_role(self, role, writable):
        pass


class DashboardTab(Tab):
    QUERIES = [
        ("Awaiting approval", "SELECT COUNT(*) FROM versions WHERE status='Draft'", None),
        ("Issue requests", "SELECT COUNT(*) FROM issues WHERE status='Requested'", None),
        ("Re-print requests", "SELECT COUNT(*) FROM reprints WHERE status IN ('Requested','PrintFailed')", None),
        ("Copies to retrieve", "SELECT COUNT(*) FROM sets s JOIN issues i ON i.id=s.issue_id "
                               "JOIN versions v ON v.id=i.version_id WHERE v.status='Obsolete' AND s.status='Issued'", None),
        ("Scheduled versions", "SELECT COUNT(*) FROM versions WHERE status='Scheduled'", None),
        ("Batches with multiple sets", "SELECT COUNT(*) FROM (SELECT batch_no FROM sets WHERE batch_no IS NOT NULL "
                                       "AND status IN ('Used','Partly used') GROUP BY batch_no HAVING COUNT(*)>1)",
         "usage_reason"),
    ]

    def __init__(self, win):
        super().__init__(win)
        lay = QGridLayout(self)
        self.values, self.tiles = {}, {}
        for n, (name, _, _) in enumerate(self.QUERIES):
            tile = QWidget()
            tile.setObjectName("tile")
            v = QVBoxLayout(tile)
            num = QLabel("0")
            num.setStyleSheet("font-size:30px;font-weight:600;color:#0f4c5c")
            v.addWidget(QLabel(name))
            v.addWidget(num)
            self.values[name], self.tiles[name] = num, tile
            lay.addWidget(tile, n // 3, n % 3)
        lay.setRowStretch(2, 1)

    def refresh(self):
        for name, q, feat in self.QUERIES:
            self.tiles[name].setVisible(feat is None or features.has(self.win.edition, feat))
            self.values[name].setText(str(self.conn.execute(q).fetchone()[0]))


class DocumentsTab(Tab):
    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.table = make_table(["Document", "Ver", "Type", "Product", "Status", "Effective", "CC no."])
        row = QHBoxLayout()
        self.btn = {}
        for label, fn in (("Upload", self.upload), ("Approve", self.approve),
                          ("Make effective", self.effective), ("Uncontrolled copy", self.download),
                          ("Contingency master", self.contingency)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
            self.btn[label] = b
        row.addStretch()
        lay.addLayout(row)
        lay.addWidget(self.table)

    def refresh(self):
        rows = self.conn.execute(
            "SELECT v.id, d.doc_code, v.version, d.doc_type, p.name, v.status, v.effective_date, v.cc_no "
            "FROM versions v JOIN documents d ON d.id=v.document_id JOIN products p ON p.id=d.product_id "
            "ORDER BY d.doc_code, v.version DESC").fetchall()
        fill(self.table, [(r["doc_code"], f"{r['version']:02d}", r["doc_type"], r["name"], r["status"],
                           r["effective_date"], r["cc_no"]) for r in rows], [r["id"] for r in rows])

    def apply_role(self, role, writable):
        self.btn["Upload"].setEnabled(writable and role in ("QA", "QC", "Manufacturing"))
        self.btn["Approve"].setEnabled(writable and role == "QA")
        self.btn["Make effective"].setEnabled(writable and role == "QA")
        self.btn["Contingency master"].setEnabled(writable and role == "QA")

    @guarded
    def upload(self):
        dlg = UploadDialog(self.conn)
        if dlg.exec() != QDialog.Accepted:
            return
        path = store_master(dlg.file.text(), self.win.home) if dlg.file.text() else ""
        wf.upload_document(self.s, dlg.type.currentText(), dlg.product.currentData() or "",
                           dlg.code.text(), dlg.cc.text(), path)
        self.win.refresh_all()

    @guarded
    def approve(self):
        wf.approve_version(self.s, selected_id(self.table))
        self.win.refresh_all()

    @guarded
    def effective(self):
        vid = selected_id(self.table)
        today = db.now().date()
        date = QDateEdit(QDate(today.year, today.month, today.day))
        date.setCalendarPopup(True)
        dlg = QDialog(self)
        dlg.setWindowTitle("Make effective")
        form = QFormLayout(dlg)
        form.addRow("Effective date", date)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec() != QDialog.Accepted:
            return
        day = date.date().toPython()
        try:
            info = wf.make_effective(self.s, vid, day, print_fn=self.win.print_fn)
        except wf.WarningRequired as w:
            copies = ", ".join(w.info["open_copies"]) or "none"
            if not dialogs.confirm(self, f"Version {w.info['obsoletes']:02d} will be obsoleted automatically on "
                                         f"{day}. It can no longer be issued.\nOpen copies: {copies}\n\nContinue?"):
                return
            info = wf.make_effective(self.s, vid, day, confirm=True, print_fn=self.win.print_fn)
        if info.get("contingency") in ("printed", "failed"):
            more = " Use 'Contingency master' to print it again." if info["contingency"] == "failed" else ""
            dialogs.info(self, f"Contingency master {info['contingency']}.{more}")
        self.win.refresh_all()

    @guarded
    def contingency(self):
        dialogs.info(self, "Contingency master " + wf.print_contingency(self.s, selected_id(self.table), self.win.print_fn) + ".")

    @guarded
    def download(self):
        vid = selected_id(self.table)
        f, _ = QFileDialog.getSaveFileName(self, "Save uncontrolled copy", "uncontrolled.pdf", "PDF (*.pdf)")
        if f:
            wf.uncontrolled_copy(self.s, vid, f, trial=self.win.is_trial)
            dialogs.info(self, "Uncontrolled copy saved.")
            self.win.refresh_all()


ISSUABLE = {"Manufacturing": "BPCR", "QC": "QC format", "QA": "SOP"}


class IssueTab(Tab):
    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        form = QHBoxLayout()
        self.doc, self.sets = QComboBox(), QSpinBox()
        self.sets.setRange(1, 99)
        self.req = QPushButton("Request issue")
        self.req.clicked.connect(self.request)
        for w in (QLabel("Document"), self.doc, QLabel("Sets"), self.sets, self.req):
            form.addWidget(w)
        form.addStretch()
        self.table = make_table(["Request", "Document", "Ver", "Sets", "Requested by", "Batch no.", "Status"])
        row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve and print")
        self.reject_btn = QPushButton("Reject")
        self.approve_btn.clicked.connect(self.approve)
        self.reject_btn.clicked.connect(self.reject)
        row.addWidget(self.approve_btn)
        row.addWidget(self.reject_btn)
        row.addStretch()
        for x in (form, self.table, row):
            lay.addLayout(x) if not isinstance(x, QWidget) else lay.addWidget(x)

    def refresh(self):
        self.doc.clear()
        want = ISSUABLE.get(self.s.role)
        for r in self.conn.execute(
                "SELECT v.id, d.doc_code, v.version, p.name FROM versions v JOIN documents d ON d.id=v.document_id "
                "JOIN products p ON p.id=d.product_id WHERE v.status='Effective' AND d.doc_type=? ORDER BY d.doc_code",
                (want,)):
            self.doc.addItem(f"{r['doc_code']} v{r['version']:02d} ({r['name']})", r["id"])
        rows = self.conn.execute(
            "SELECT i.id, d.doc_code, v.version, i.sets_requested, i.requested_by, b.batch_no, i.status "
            "FROM issues i JOIN versions v ON v.id=i.version_id JOIN documents d ON d.id=v.document_id "
            "LEFT JOIN batches b ON b.id=i.batch_id ORDER BY i.id DESC").fetchall()
        fill(self.table, [(f"IR-{r['id']:04d}", r["doc_code"], f"{r['version']:02d}", r["sets_requested"],
                           r["requested_by"], r["batch_no"], r["status"]) for r in rows], [r["id"] for r in rows])

    def apply_role(self, role, writable):
        self.req.setEnabled(writable and role in ISSUABLE)
        self.approve_btn.setEnabled(writable and role == "QA")
        self.reject_btn.setEnabled(writable and role == "QA")

    @guarded
    def request(self):
        if self.doc.currentData() is None:
            raise ValueError("No effective document is available for your role")
        r = wf.request_issue(self.s, self.doc.currentData(), self.sets.value())
        if r["batch_no"]:
            dialogs.info(self, f"Request raised. Batch number {r['batch_no']} reserved.")
        self.win.refresh_all()

    @guarded
    def approve(self):
        iid = selected_id(self.table)
        self.win.check_trial_cap(iid)
        out = wf.approve_issue(self.s, iid, self.win.print_fn)
        dialogs.info(self, f"{out['message']}\nSets: {', '.join(out['sets'])}\n"
                           f"{db.now():%d %b %Y %H:%M}")
        self.win.refresh_all()

    @guarded
    def reject(self):
        iid = selected_id(self.table)
        reason, ok = dialogs.ask_text(self, "Reason for rejection")
        if ok:
            wf.reject_issue(self.s, iid, reason)
            self.win.refresh_all()


class ReprintTab(Tab):
    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.set, self.reason = QComboBox(), QLineEdit()
        self.req = QPushButton("Request re-print")
        self.req.clicked.connect(self.request)
        form = QHBoxLayout()
        for w in (QLabel("Set"), self.set, QLabel("Reason"), self.reason, self.req):
            form.addWidget(w)
        self.table = make_table(["Request", "Set", "Document", "Requested by", "Reason", "Status", "Copies"])
        row = QHBoxLayout()
        self.approve_btn, self.reject_btn = QPushButton("Approve and print"), QPushButton("Reject")
        self.approve_btn.clicked.connect(self.approve)
        self.reject_btn.clicked.connect(self.reject)
        row.addWidget(self.approve_btn)
        row.addWidget(self.reject_btn)
        row.addStretch()
        lay.addLayout(form)
        lay.addWidget(self.table)
        lay.addLayout(row)

    def refresh(self):
        self.reason.setPlaceholderText("Reason (required)" if features.has(self.win.edition, "reprint_reason_mandatory")
                                       else "Reason (optional)")
        self.set.clear()
        want = ISSUABLE.get(self.s.role)
        for r in self.conn.execute(
                "SELECT st.set_no FROM sets st JOIN issues i ON i.id=st.issue_id JOIN versions v ON v.id=i.version_id "
                "JOIN documents d ON d.id=v.document_id WHERE st.status IN ('Issued','PrintFailed') "
                "AND v.status='Effective' AND d.doc_type=? ORDER BY st.id", (want,)):
            self.set.addItem(r["set_no"])
        rows = self.conn.execute(
            "SELECT rp.id, st.set_no, d.doc_code, rp.requested_by, rp.reason, rp.status, rp.copy_no FROM reprints rp "
            "JOIN sets st ON st.id=rp.set_id JOIN issues i ON i.id=st.issue_id JOIN versions v ON v.id=i.version_id "
            "JOIN documents d ON d.id=v.document_id ORDER BY rp.id DESC").fetchall()
        fill(self.table, [(f"RP-{r['id']:04d}", r["set_no"], r["doc_code"], r["requested_by"], r["reason"],
                           r["status"], r["copy_no"]) for r in rows], [r["id"] for r in rows])

    def apply_role(self, role, writable):
        self.req.setEnabled(writable and role in ISSUABLE)
        self.reason.setEnabled(writable and role in ISSUABLE)
        self.approve_btn.setEnabled(writable and role == "QA")
        self.reject_btn.setEnabled(writable and role == "QA")

    @guarded
    def request(self):
        if not self.set.currentText():
            raise ValueError("No issued set is available for re-print")
        wf.request_reprint(self.s, self.set.currentText(), self.reason.text(), edition=self.win.edition)
        self.reason.clear()
        self.win.refresh_all()

    @guarded
    def approve(self):
        out = wf.approve_reprint(self.s, selected_id(self.table), self.win.print_fn)
        dialogs.info(self, f"{out['message']}\nSet {out['set_no']} REPRINT {out['copy']}\n{db.now():%d %b %Y %H:%M}")
        self.win.refresh_all()

    @guarded
    def reject(self):
        rid = selected_id(self.table)
        reason, ok = dialogs.ask_text(self, "Reason for rejection")
        if ok:
            wf.reject_reprint(self.s, rid, reason)
            self.win.refresh_all()


class ReturnsTab(Tab):
    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.set, self.status, self.batch = QComboBox(), QComboBox(), QComboBox()
        self.status.addItems(wf.SET_STATUSES)
        self.reason, self.reason_label = QComboBox(), QLabel("Usage reason")
        self.reason.addItems(wf.USAGE_REASONS)
        self.incident, self.deviation = QLineEdit(), QLineEdit()
        self.incident.setPlaceholderText("Incident / investigation no.")
        self.deviation.setPlaceholderText("Deviation no.")
        self.btn = QPushButton("Receive and record")
        self.retrieve_btn = QPushButton("Mark selected as retrieved")
        self.btn.clicked.connect(self.receive)
        self.retrieve_btn.clicked.connect(self.retrieve)
        self.status.currentIndexChanged.connect(self.sync)
        self.reason.currentIndexChanged.connect(self.sync)
        row1, row2 = QHBoxLayout(), QHBoxLayout()
        for w in (QLabel("Set"), self.set, QLabel("Status"), self.status, QLabel("Batch"), self.batch):
            row1.addWidget(w)
        row1.addStretch()
        for w in (self.reason_label, self.reason, self.incident, self.deviation, self.btn, self.retrieve_btn):
            row2.addWidget(w)
        row2.addStretch()
        self.table = make_table(["Set", "Document", "Ver", "Version status", "Printed", "Days pending"])
        lay.addLayout(row1)
        lay.addLayout(row2)
        lay.addWidget(self.table)
        self.sync()

    def sync(self, *_):
        ed, st = self.win.edition, self.status.currentText()
        show_reason = st in ("Used", "Partly used") and features.has(ed, "usage_reason")
        self.reason_label.setVisible(show_reason)
        self.reason.setVisible(show_reason)
        self.incident.setVisible(show_reason and self.reason.currentText() != "Original" and features.has(ed, "incident_link"))
        self.deviation.setVisible(st == "Lost or damaged" and features.has(ed, "incident_link"))

    def refresh(self):
        age = {r["set_no"]: r for r in wf.pending_ageing(self.conn)}
        rows = self.conn.execute(
            "SELECT s.set_no, d.doc_code, v.version, v.status, s.printed_at FROM sets s "
            "JOIN issues i ON i.id=s.issue_id JOIN versions v ON v.id=i.version_id "
            "JOIN documents d ON d.id=v.document_id WHERE s.status='Issued' ORDER BY s.id").fetchall()
        self.set.clear()
        self.set.addItems([r["set_no"] for r in rows])
        self.batch.clear()
        self.batch.addItem("", None)
        for b in self.conn.execute("SELECT batch_no FROM batches WHERE status='Issued' ORDER BY id"):
            self.batch.addItem(b["batch_no"], b["batch_no"])
        fill(self.table, [(r["set_no"], r["doc_code"], f"{r['version']:02d}", r["status"], r["printed_at"],
                           age[r["set_no"]]["days"]) for r in rows])
        self.table.setColumnHidden(5, not features.has(self.win.edition, "reconciliation"))
        self.sync()

    def apply_role(self, role, writable):
        self.btn.setEnabled(writable and role == "QA")
        self.retrieve_btn.setEnabled(writable and role == "QA")

    @guarded
    def receive(self):
        wf.return_set(self.s, self.set.currentText(), self.status.currentText(), self.batch.currentData(),
                      usage_reason=self.reason.currentText(), incident_no=self.incident.text(),
                      deviation_no=self.deviation.text(), edition=self.win.edition)
        self.incident.clear()
        self.deviation.clear()
        self.win.refresh_all()

    @guarded
    def retrieve(self):
        wf.retrieve_set(self.s, selected_text(self.table))
        self.win.refresh_all()


class DestructionTab(Tab):
    feature = "destruction"

    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.todo = make_table(["Set", "Document", "Ver", "Status"])
        self.todo.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.method, self.witness = QComboBox(), QLineEdit()
        self.method.addItems(wf.DESTRUCTION_METHODS)
        self.witness.setPlaceholderText("Witness name and ID")
        self.btn = QPushButton("Record destruction")
        self.btn.clicked.connect(self.record)
        row = QHBoxLayout()
        for w in (QLabel("Method"), self.method, self.witness, self.btn):
            row.addWidget(w)
        self.recon = make_table(["Issue", "Document", "Ver", "Issued", "Used", "Awaiting",
                                 "Destroyed", "Lost", "Pending", "Status"])
        lay.addWidget(QLabel("<b>Awaiting destruction</b> (retrieved copies and unused sets)"))
        lay.addWidget(self.todo)
        lay.addLayout(row)
        lay.addWidget(QLabel("<b>Reconciliation</b>"))
        lay.addWidget(self.recon)

    def refresh(self):
        fill(self.todo, [(r["set_no"], r["doc_code"], f"{r['version']:02d}", r["status"]) for r in self.conn.execute(
            "SELECT st.set_no, d.doc_code, v.version, st.status FROM sets st JOIN issues i ON i.id=st.issue_id "
            "JOIN versions v ON v.id=i.version_id JOIN documents d ON d.id=v.document_id "
            "WHERE st.status IN ('Retrieved','Unused') ORDER BY st.id")])
        fill(self.recon, [(f"IR-{r['issue_id']:04d}", r["doc_code"], f"{r['version']:02d}", r["issued"], r["used"],
                           r["awaiting"], r["destroyed"], r["lost"], r["pending"], "Closed" if r["closed"] else "Open")
                          for r in wf.reconciliation(self.conn)])

    def apply_role(self, role, writable):
        self.btn.setEnabled(writable and role == "QA")

    @guarded
    def record(self):
        nos = [self.todo.item(r, 0).text() for r in sorted({i.row() for i in self.todo.selectedIndexes()})]
        wf.record_destruction(self.s, nos, self.method.currentText(), self.witness.text(), edition=self.win.edition)
        self.witness.clear()
        dialogs.info(self, f"Destruction recorded for {len(nos)} copy(ies).")
        self.win.refresh_all()


class RegistersTab(Tab):
    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.issue = make_table(["Set", "Document", "Ver", "Status", "Batch", "Printed", "Requested by", "Reprints"])
        self.batches = make_table(["Batch no.", "Status", "Void reason"])
        self.usage = make_table(["Batch", "Sets", "Set numbers", "Reasons", "Incidents", "Review"])
        self.retrieval = make_table(["Set", "Document", "Obsolete version", "Days pending"])
        self.audit = make_table(["Time", "User", "Action", "Entity", "Detail"])
        self.verify = QPushButton("Verify audit trail")
        self.verify.clicked.connect(self.check)
        for name, t in (("Issue register", self.issue), ("Batch register", self.batches), ("Batch usage", self.usage),
                        ("Retrieval list", self.retrieval), ("Audit trail", self.audit)):
            self.tabs.addTab(t, name)
        lay.addWidget(self.tabs)
        lay.addWidget(self.verify)

    def refresh(self):
        ed = self.win.edition
        fill(self.issue, [(r["set_no"], r["doc_code"], f"{r['version']:02d}", r["status"], r["batch_no"],
                           r["printed_at"], r["requested_by"], r["reprints"]) for r in wf.issue_register(self.conn)])
        fill(self.batches, [tuple(r) for r in self.conn.execute("SELECT batch_no,status,void_reason FROM batches ORDER BY id")])
        fill(self.usage, [(b["batch_no"], b["sets"], b["set_nos"], b["reasons"], b["incidents"],
                           "Review" if b["review"] else "") for b in wf.batch_usage(self.conn)])
        self.tabs.setTabVisible(2, features.has(ed, "usage_reason"))
        fill(self.retrieval, [(r["set_no"], r["doc_code"], f"{r['version']:02d}", r["days"])
                              for r in wf.pending_ageing(self.conn) if r["version_status"] == "Obsolete"])
        self.retrieval.setColumnHidden(3, not features.has(ed, "reconciliation"))
        fill(self.audit, [tuple(r) for r in self.conn.execute(
            "SELECT ts,user,action,entity,detail FROM audit ORDER BY id DESC LIMIT 500")])

    def check(self):
        ok, bad = db.verify_audit(self.conn)
        dialogs.info(self, "Audit trail is intact." if ok else f"Audit trail was altered at record {bad}.")


class AdminTab(Tab):
    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        # products
        g1 = QGroupBox("Product master (QA)")
        f1 = QHBoxLayout(g1)
        self.pname, self.pcode, self.padd = QLineEdit(), QLineEdit(), QPushButton("Add product")
        self.pname.setPlaceholderText("Product name")
        self.pcode.setPlaceholderText("Code")
        self.padd.clicked.connect(self.add_product)
        for w in (self.pname, self.pcode, self.padd):
            f1.addWidget(w)
        # batch scheme
        g2 = QGroupBox("Batch numbering scheme (QA)")
        f2 = QFormLayout(g2)
        self.prefix = QLineEdit("B")
        self.usecode = QCheckBox("Include product code")
        self.usecode.setChecked(True)
        self.year = QComboBox()
        self.year.addItems(["YY", "YYYY", "none"])
        self.month = QCheckBox("Include month")
        self.sep = QComboBox()
        self.sep.addItems(["-", "/", "none"])
        self.pad = QSpinBox()
        self.pad.setRange(3, 6)
        self.pad.setValue(4)
        self.reset = QComboBox()
        self.reset.addItems(["yearly", "monthly", "per_product", "never"])
        self.preview = QLabel()
        self.preview.setStyleSheet("font-size:18px;font-weight:600;color:#0f4c5c")
        self.save = QPushButton("Save scheme")
        self.save.clicked.connect(self.save_scheme)
        for label, w in (("Prefix", self.prefix), ("", self.usecode), ("Year", self.year), ("", self.month),
                         ("Separator", self.sep), ("Digits", self.pad), ("Reset", self.reset),
                         ("Preview", self.preview), ("", self.save)):
            f2.addRow(label, w)
        for w in (self.prefix, self.usecode, self.year, self.month, self.sep, self.pad, self.reset):
            (w.textChanged if isinstance(w, QLineEdit) else w.stateChanged if isinstance(w, QCheckBox)
             else w.valueChanged if isinstance(w, QSpinBox) else w.currentIndexChanged).connect(self.update_preview)
        # users
        g3 = QGroupBox("Users (Admin)")
        f3 = QHBoxLayout(g3)
        self.uname, self.ufull, self.upw = QLineEdit(), QLineEdit(), QLineEdit()
        self.urole = QComboBox()
        self.urole.addItems(security.ROLES)
        self.upw.setEchoMode(QLineEdit.Password)
        self.uadd, self.uunlock = QPushButton("Add user"), QPushButton("Unlock")
        self.uadd.clicked.connect(self.add_user)
        self.uunlock.clicked.connect(self.unlock)
        for ph, w in (("User ID", self.uname), ("Full name", self.ufull), ("Password", self.upw)):
            w.setPlaceholderText(ph)
            f3.addWidget(w)
        for w in (self.urole, self.uadd, self.uunlock):
            f3.addWidget(w)
        # licence
        g4 = QGroupBox("Licence")
        f4 = QFormLayout(g4)
        self.lic_info = QLabel()
        self.key = QLineEdit()
        self.key.setPlaceholderText("Paste licence key")
        self.activate_btn = QPushButton("Activate")
        self.activate_btn.clicked.connect(self.activate)
        f4.addRow("Machine ID", QLabel(licensing.machine_id()))
        f4.addRow("Status", self.lic_info)
        f4.addRow(self.key)
        f4.addRow(self.activate_btn)
        for g in (g1, g2, g3, g4):
            lay.addWidget(g)
        lay.addStretch()
        self.update_preview()

    def scheme(self):
        none = lambda v: "" if v == "none" else v
        return {"prefix": self.prefix.text().strip(), "use_product_code": self.usecode.isChecked(),
                "year": none(self.year.currentText()), "month": self.month.isChecked(),
                "sep": none(self.sep.currentText()), "pad": self.pad.value(), "reset": self.reset.currentText()}

    def update_preview(self, *_):
        try:
            self.preview.setText(numbering.format_batch(self.scheme(), "MET", dt.date.today(), 1))
        except Exception:
            self.preview.setText("")

    def refresh(self):
        self.lic_info.setText(banner_text(self.win.lic) or f"{self.win.lic['state']} ({self.win.lic.get('edition', '')})")
        s = numbering.get_scheme(self.conn)
        self.prefix.setText(s["prefix"])
        self.usecode.setChecked(s["use_product_code"])
        self.year.setCurrentText(s["year"] or "none")
        self.month.setChecked(bool(s.get("month")))
        self.sep.setCurrentText(s["sep"] or "none")
        self.pad.setValue(int(s["pad"]))
        self.reset.setCurrentText(s["reset"])

    def apply_role(self, role, writable):
        for w in (self.pname, self.pcode, self.padd, self.prefix, self.usecode, self.year, self.month,
                  self.sep, self.pad, self.reset, self.save):
            w.setEnabled(writable and role == "QA")
        for w in (self.uname, self.ufull, self.upw, self.urole, self.uadd, self.uunlock, self.key, self.activate_btn):
            w.setEnabled(role == "Admin")

    @guarded
    def add_product(self):
        wf.add_product(self.s, self.pname.text(), self.pcode.text())
        self.pname.clear()
        self.pcode.clear()
        dialogs.info(self, "Product added.")

    @guarded
    def save_scheme(self):
        numbering.set_scheme(self.conn, self.scheme(), self.s.username)
        dialogs.info(self, "Scheme saved.")

    @guarded
    def add_user(self):
        security.add_user(self.conn, self.uname.text().strip(), self.ufull.text(), self.urole.currentText(),
                          self.upw.text(), actor=self.s.username)
        self.uname.clear()
        self.ufull.clear()
        self.upw.clear()
        dialogs.info(self, "User added.")

    @guarded
    def unlock(self):
        security.unlock(self.s, self.uname.text().strip())
        dialogs.info(self, "User unlocked.")

    @guarded
    def activate(self):
        info = licensing.license_status(self.key.text(), licensing.machine_id(), dt.date.today())
        if info["state"] == "invalid":
            raise ValueError(info["reason"])
        with db.tx(self.conn):
            self.conn.execute("INSERT INTO settings(key,value) VALUES('licence_token',?) "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (self.key.text().strip(),))
            db.audit(self.conn, self.s.username, "ACTIVATE_LICENCE", info["edition"], info["expires"])
        self.win.lic = info
        self.win.refresh_all()
        dialogs.info(self, f"{info['edition']} licence active until {info['expires']}.")


# ---------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self, conn, session, home, lic, print_fn=None, idle_minutes=10):
        super().__init__()
        self.conn, self.session, self.home, self.lic = conn, session, home, lic
        self.print_fn = print_fn or (lambda no, header, path: stamp.print_stamped(no, header, path, self.is_trial))
        self.setWindowTitle("DocuGate")
        self.resize(1000, 640)
        central = QWidget()
        lay = QVBoxLayout(central)
        self.banner = QLabel()
        self.banner.setObjectName("banner")
        self.who = QLabel()
        top = QHBoxLayout()
        top.addWidget(QLabel("<b style='color:#0f4c5c;font-size:16px'>DocuGate</b>"))
        top.addStretch()
        top.addWidget(self.who)
        switch = QPushButton("Switch user")
        switch.clicked.connect(self.lock)
        top.addWidget(switch)
        self.tabs = QTabWidget()
        self.tab_objs = [DashboardTab(self), DocumentsTab(self), IssueTab(self), ReprintTab(self), ReturnsTab(self),
                         DestructionTab(self), RegistersTab(self), AdminTab(self)]
        names = ("Dashboard", "Documents", "Issue", "Re-print", "Returns", "Destruction", "Registers", "Admin")
        for name, t in zip(names, self.tab_objs):
            self.tabs.addTab(t, name)
        lay.addLayout(top)
        lay.addWidget(self.banner)
        lay.addWidget(self.tabs)
        self.setCentralWidget(central)
        self._locked = False
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.setInterval(int(idle_minutes * 60_000))
        self.idle.timeout.connect(self.lock)
        QApplication.instance().installEventFilter(self)
        self.set_session(session)

    @property
    def edition(self):
        return self.lic.get("edition", "Base")

    @property
    def is_trial(self):
        return self.lic.get("state") in ("trial", "expired")

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.MouseButtonPress, QEvent.KeyPress):
            self.idle.start()
        return False

    def check_trial_cap(self, issue_id):
        if self.lic.get("state") == "trial":
            used = self.conn.execute("SELECT COUNT(*) FROM sets").fetchone()[0]
            want = self.conn.execute("SELECT sets_requested FROM issues WHERE id=?", (issue_id,)).fetchone()[0]
            if used + want > self.lic["set_cap"]:
                raise ValueError(f"Trial limit of {self.lic['set_cap']} issued sets reached")

    def set_session(self, session):
        self.session = session
        if self.lic.get("writable"):
            wf.apply_scheduled(session, print_fn=self.print_fn)
        self.who.setText(f"{session.full_name} ({session.role})")
        self.refresh_all()

    def refresh_all(self):
        text = banner_text(self.lic)
        self.banner.setText(text)
        self.banner.setVisible(bool(text))
        writable = self.lic.get("writable", False)
        for i, t in enumerate(self.tab_objs):
            feat = getattr(t, "feature", None)
            self.tabs.setTabVisible(i, feat is None or features.has(self.edition, feat))
            t.refresh()
            t.apply_role(self.session.role, writable)

    def lock(self):
        if self._locked:
            return
        self._locked = True
        self.hide()
        while True:
            dlg = LoginDialog(self.conn, "Locked. Sign in to continue")
            if dlg.exec() == QDialog.Accepted:
                self.set_session(dlg.session)
                break
            QApplication.quit()
            return
        self._locked = False
        self.show()
        self.idle.start()
