"""Entry point: python -m docugate.app"""
import datetime as dt
import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QMessageBox

from . import db, licensing, security, ui


def data_home():
    base = os.environ.get("DOCUGATE_HOME") or str(Path(os.environ.get("APPDATA", Path.home())) / "DocuGate")
    Path(base).mkdir(parents=True, exist_ok=True)
    return base


def licence_info(conn):
    r = conn.execute("SELECT value FROM settings WHERE key='licence_token'").fetchone()
    if r:
        return licensing.license_status(r["value"], licensing.machine_id(), dt.date.today())
    f = conn.execute("SELECT value FROM settings WHERE key='first_run'").fetchone()
    if f is None:
        with db.tx(conn):
            conn.execute("INSERT INTO settings(key,value) VALUES('first_run',?)", (dt.date.today().isoformat(),))
        first = dt.date.today()
    else:
        first = dt.date.fromisoformat(f["value"])
    info = licensing.trial_status(first, dt.date.today())
    info["edition"] = "Trial"
    return info


def first_run_admin(conn):
    dlg = QDialog()
    dlg.setWindowTitle("DocuGate first-time setup")
    form = QFormLayout(dlg)
    user, name, pw = QLineEdit("admin"), QLineEdit("Administrator"), QLineEdit()
    pw.setEchoMode(QLineEdit.Password)
    form.addRow("Admin user ID", user)
    form.addRow("Full name", name)
    form.addRow("Password (8+ characters, one digit)", pw)
    bb = QDialogButtonBox(QDialogButtonBox.Ok)
    form.addRow(bb)

    def go():
        try:
            security.add_user(conn, user.text().strip(), name.text(), "Admin", pw.text())
            dlg.accept()
        except ValueError as e:
            QMessageBox.warning(dlg, "DocuGate", str(e))
    bb.accepted.connect(go)
    return dlg.exec() == QDialog.Accepted


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(ui.QSS)
    home = data_home()
    conn = db.connect(str(Path(home) / "docugate.db"))
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0 and not first_run_admin(conn):
        return 0
    login = ui.LoginDialog(conn)
    if login.exec() != QDialog.Accepted:
        return 0
    win = ui.MainWindow(conn, login.session, home, licence_info(conn))
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
