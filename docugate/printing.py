"""Printing with a completion check. Pages are drawn straight to the printer, so no PDF viewer has to be
installed, and on Windows the print queue is watched: 'Print successful' is only reported when the job has
left the queue without an error."""
import os
import sys
import tempfile
import time
from dataclasses import dataclass

import pypdfium2 as pdfium
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo

from .stamp import stamp_pdf

# Windows spooler job status bits
JOB_PAUSED, JOB_ERROR, JOB_OFFLINE, JOB_PAPEROUT, JOB_PRINTED = 0x1, 0x2, 0x20, 0x40, 0x80
JOB_DELETED, JOB_BLOCKED_DEVQ, JOB_USER_INTERVENTION = 0x100, 0x200, 0x400
FAILURE_FLAGS = JOB_ERROR | JOB_OFFLINE | JOB_PAPEROUT | JOB_DELETED | JOB_BLOCKED_DEVQ | JOB_USER_INTERVENTION


@dataclass
class PrintResult:
    ok: bool
    confirmed: bool
    message: str
    job_id: int = 0

    def __bool__(self):
        return self.ok


class Win32Spooler:
    """Reads the Windows print queue (needs pywin32)."""
    def __init__(self):
        import win32print
        self._w = win32print

    def jobs(self, printer):
        h = self._w.OpenPrinter(printer)
        try:
            return {j["JobId"]: j["Status"] for j in self._w.EnumJobs(h, 0, -1, 1)}
        finally:
            self._w.ClosePrinter(h)


def default_spooler():
    """The queue reader for this system, or None when there is no way to read the queue."""
    if sys.platform.startswith("win"):
        try:
            return Win32Spooler()
        except Exception:
            return None
    return None


def confirm_job(spooler, printer, before_ids, timeout=120.0, grace=4.0, poll=0.5,
                sleep=time.sleep, clock=time.monotonic):
    """Wait until the new job has left the queue. A failure flag means failure, and so does a job stuck past
    the timeout. A job that was never seen is accepted after the grace time: fast printers empty the queue
    before we can look."""
    start, seen = clock(), set()
    while True:
        jobs = spooler.jobs(printer)
        new = {i: st for i, st in jobs.items() if i not in before_ids}
        for i, st in new.items():
            if st & FAILURE_FLAGS:
                return PrintResult(False, True, f"The printer reported a problem (status {st:#x}). "
                                                "Check the printer and print again", i)
        for i, st in new.items():
            if st & JOB_PRINTED:
                return PrintResult(True, True, "Print successful", i)
        seen |= set(new)
        if seen and not (seen & set(jobs)):
            return PrintResult(True, True, "Print successful", max(seen))
        elapsed = clock() - start
        if not seen and elapsed >= grace:
            return PrintResult(True, True, "Print successful. The job had already left the print queue")
        if elapsed >= timeout:
            return PrintResult(False, False, "The printer did not finish in time. Check that it is on, online "
                                             "and has paper", max(seen) if seen else 0)
        sleep(poll)


def printer_names():
    return [p.printerName() for p in QPrinterInfo.availablePrinters()]


def render_pages(pdf_path, dpi=200):
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        images = []
        for i in range(len(pdf)):
            pil = pdf[i].render(scale=dpi / 72).to_pil().convert("RGB")
            w, h = pil.size
            images.append(QImage(pil.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy())
        return images
    finally:
        pdf.close()


def print_pdf(path, printer_name="", spooler="auto", output_pdf=None, timeout=120.0, dpi=200):
    """Print every page of a PDF. With output_pdf the pages go to a file instead (used by the tests)."""
    try:
        images = render_pages(path, dpi)
    except Exception as e:
        return PrintResult(False, False, f"The document could not be read: {e}")
    printer = QPrinter(QPrinter.ScreenResolution)
    printer.setResolution(300)
    name = ""
    if output_pdf:
        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setOutputFileName(output_pdf)
    else:
        name = printer_name or QPrinterInfo.defaultPrinterName()
        if not name:
            return PrintResult(False, False, "No printer is installed. Install one, or choose a printer in Admin, Printer")
        if printer_name and printer_name not in printer_names():
            return PrintResult(False, False, f"The printer '{printer_name}' is not available. Choose another in Admin, Printer")
        printer.setPrinterName(name)
    sp = default_spooler() if spooler == "auto" else spooler
    before = set(sp.jobs(name)) if sp and not output_pdf else set()
    painter = QPainter()
    if not painter.begin(printer):
        return PrintResult(False, False, "The printer could not be opened")
    try:
        for n, img in enumerate(images):
            if n:
                printer.newPage()
            view = painter.viewport()
            fit = img.size().scaled(view.size(), Qt.KeepAspectRatio)
            painter.drawImage(QRect((view.width() - fit.width()) // 2, 0, fit.width(), fit.height()), img)
    finally:
        painter.end()
    if output_pdf:
        return PrintResult(True, True, "Print successful")
    if sp is None:
        return PrintResult(True, False, "Sent to the printer. This system cannot check the print queue, "
                                        "so the result is not confirmed")
    return confirm_job(sp, name, before, timeout=timeout)


def print_stamped(set_no, header, master_path, trial=False, printer_name="", **kw):
    """Stamp the master with the header on every page and print it. Truthy when the print succeeded."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, f"{set_no.replace('/', '-')}.pdf")
        stamp_pdf(master_path, out, header=header, diagonal="TRIAL" if trial else None)
        return print_pdf(out, printer_name=printer_name, **kw)
