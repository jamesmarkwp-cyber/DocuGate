"""Entry point: python -m docugate.app"""
import datetime as dt
import os
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QMessageBox

from . import db, licensing, security, ui


def data_home():
    """One data folder for the whole PC, so every Windows user sees the same records."""
    base = os.environ.get("DOCUGATE_HOME")
    if not base:
        shared = os.environ.get("PROGRAMDATA")
        base = str(Path(shared) / "DocuGate") if shared else str(Path.home() / ".docugate")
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


def selftest(out_path):
    """Run by the build on the packaged program, and on the installed copy, to prove it starts: database, PDF
    stamping, the print pipeline (to a file) and the machine ID."""
    import tempfile
    from reportlab.pdfgen import canvas
    from . import printing, stamp
    lines, code = [], 0
    try:
        conn = db.connect(str(Path(data_home()) / "selftest.db"))
        lines.append(f"database ok ({conn.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0]} objects)")
        with tempfile.TemporaryDirectory() as d:
            src, stamped, out = (os.path.join(d, n) for n in ("a.pdf", "b.pdf", "c.pdf"))
            c = canvas.Canvas(src)
            c.drawString(100, 700, "selftest")
            c.save()
            stamp.stamp_pdf(src, stamped, header="selftest")
            res = printing.print_pdf(stamped, output_pdf=out)
            if not res.ok:
                raise RuntimeError(res.message)
            lines.append(f"print pipeline ok ({os.path.getsize(out)} bytes)")
        # RFC 8032 test vector 1: proves the built-in signature check works in this installation
        from . import ed25519
        pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        if not ed25519.verify(pub, b"", sig) or ed25519.verify(pub, b"x", sig):
            raise RuntimeError("licence signature check is not working")
        lines.append("licence signature check ok")
        lines.append("machine id " + licensing.machine_id())
        lines.append("SELFTEST OK")
    except Exception as e:  # noqa: BLE001
        lines.append(f"SELFTEST FAILED: {e!r}")
        code = 1
    Path(out_path).write_text("\n".join(lines), encoding="utf-8")
    return code


def main():
    app = QApplication(sys.argv)
    if "--selftest" in sys.argv:
        return selftest(sys.argv[sys.argv.index("--selftest") + 1])
    app.setStyleSheet(ui.QSS)
    icon = Path(__file__).parent / "assets" / "icon.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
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
