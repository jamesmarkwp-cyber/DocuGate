import datetime as dt
import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

from docugate import app as app_module, db, licensing, printing, security, ui  # noqa: E402


class FakeSpooler:
    """Returns one queue snapshot per call; the last one repeats."""
    def __init__(self, snapshots):
        self.snapshots, self.calls = snapshots, 0

    def jobs(self, printer):
        snap = self.snapshots[min(self.calls, len(self.snapshots) - 1)]
        self.calls += 1
        return dict(snap)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run(snapshots, before=(), **kw):
    clock = FakeClock()
    return printing.confirm_job(FakeSpooler(snapshots), "P", set(before), sleep=clock.sleep, clock=clock, **kw)


def test_job_seen_then_gone_is_a_confirmed_success():
    r = run([{}, {7: 0x8}, {7: 0x10}, {}])
    assert (r.ok, r.confirmed, r.message, r.job_id) == (True, True, "Print successful", 7)


def test_jobs_already_in_the_queue_are_ignored():
    r = run([{3: 0x10}, {3: 0x10, 9: 0x10}, {3: 0x10}], before={3})
    assert r.ok and r.job_id == 9


@pytest.mark.parametrize("flag,name", [(0x40, "paper out"), (0x20, "offline"), (0x400, "user intervention"),
                                       (0x2, "error"), (0x100, "deleted"), (0x200, "blocked")])
def test_printer_problems_fail_the_print(flag, name):
    r = run([{}, {5: 0x8 | flag}])
    assert not r.ok and r.confirmed and "problem" in r.message and r.job_id == 5, name


def test_printed_flag_counts_as_success_even_if_job_is_retained():
    assert run([{4: 0x80}]).ok


def test_job_that_left_before_it_could_be_seen_is_accepted_after_the_grace_time():
    r = run([{}], grace=2.0)
    assert r.ok and "already left" in r.message


def test_stuck_job_times_out_and_fails():
    r = run([{8: 0x1}], timeout=10.0)  # paused forever
    assert not r.ok and not r.confirmed and "did not finish" in r.message and r.job_id == 8


@pytest.fixture(scope="module")
def qt():
    return QApplication.instance() or QApplication([])


def make_pdf(path, pages=2):
    c = canvas.Canvas(str(path))
    for n in range(pages):
        c.drawString(100, 700, f"Master page {n + 1}")
        c.showPage()
    c.save()
    return str(path)


def test_print_to_pdf_keeps_every_page_and_the_header(qt, tmp_path):
    import pypdfium2 as pdfium
    from pypdf import PdfReader
    master = make_pdf(tmp_path / "m.pdf", 2)
    out = str(tmp_path / "out.pdf")
    res = printing.print_stamped("0001/26", "QC-FRM-118 v01 | Set No: 0001/26 | Printed: 03 Dec 2026 10:42", master,
                                 output_pdf=out)
    assert res.ok and res.confirmed
    assert len(PdfReader(out).pages) == 2
    pdf = pdfium.PdfDocument(out)
    assert pdf[0].render(scale=1).to_pil().convert("L").getextrema()[0] < 128  # something dark was drawn
    pdf.close()


def test_unreadable_document_and_missing_printer_fail_with_a_message(qt, tmp_path, monkeypatch):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    res = printing.print_pdf(str(bad), output_pdf=str(tmp_path / "x.pdf"))
    assert not res.ok and "could not be read" in res.message
    from PySide6.QtPrintSupport import QPrinterInfo
    monkeypatch.setattr(QPrinterInfo, "defaultPrinterName", staticmethod(lambda: ""))
    res = printing.print_pdf(make_pdf(tmp_path / "ok.pdf", 1))
    assert not res.ok and "No printer is installed" in res.message


def test_machine_id_comes_from_one_stable_identity(monkeypatch):
    monkeypatch.setattr(licensing, "_identity", lambda: "win-1111")
    a = licensing.machine_id()
    assert a == licensing.machine_id() and len(a) == 19 and a.count("-") == 3
    monkeypatch.setattr(licensing, "_identity", lambda: "win-2222")
    assert licensing.machine_id() != a


def test_data_folder_is_shared_for_the_whole_pc(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCUGATE_HOME", raising=False)
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "pd"))
    assert app_module.data_home() == str(tmp_path / "pd" / "DocuGate") and (tmp_path / "pd" / "DocuGate").is_dir()
    monkeypatch.setenv("DOCUGATE_HOME", str(tmp_path / "custom"))
    assert app_module.data_home() == str(tmp_path / "custom")


def test_window_print_uses_the_chosen_printer_and_reports_the_message(qt, tmp_path, monkeypatch):
    monkeypatch.setattr(db, "now", lambda: dt.datetime(2026, 12, 3, 10, 42))
    conn = db.connect(str(tmp_path / "w.db"))
    security.add_user(conn, "adm", "Admin", "Admin", "Passw0rd!")
    security.add_user(conn, "qa1", "QA One", "QA", "Passw0rd!")
    adm, qa = security.login(conn, "adm", "Passw0rd!"), security.login(conn, "qa1", "Passw0rd!")
    win = ui.MainWindow(conn, adm, str(tmp_path), {"state": "active", "writable": True, "edition": "Base",
                                                   "days_left": 300, "banner": False})
    admin = next(t for t in win.tab_objs if isinstance(t, ui.AdminTab))
    assert admin.printer_save.isEnabled() and admin.printer_test.isEnabled()
    db.set_setting(conn, "printer", "Front Office", "adm")
    seen = {}

    def fake_print(path, printer_name="", **kw):
        seen["printer"] = printer_name
        return printing.PrintResult(False, True, "The printer reported a problem (status 0x40). Check the printer and print again")

    monkeypatch.setattr(printing, "print_pdf", fake_print)
    master = make_pdf(tmp_path / "m.pdf", 1)
    assert win._print("0001/26", "hdr", master) is False
    assert seen["printer"] == "Front Office" and "problem" in win.last_print_message
    win.set_session(qa)
    assert not admin.printer_save.isEnabled()  # printer setup is an Admin task
