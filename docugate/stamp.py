"""PDF stamping and printing. Masters are kept as PDF so every page can carry the set
number and print date/time. Word files are converted once, at upload."""
import io
import os
import shutil
import subprocess
import sys
import tempfile

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import Color
from reportlab.pdfgen import canvas


def stamp_pdf(src, dst, header=None, diagonal=None):
    reader, writer = PdfReader(src), PdfWriter()
    for page in reader.pages:
        w, h = float(page.mediabox.width), float(page.mediabox.height)
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(w, h))
        if header:
            c.setFont("Helvetica-Bold", 9)
            c.drawString(30, h - 22, header)
        if diagonal:
            c.saveState()
            c.setFillColor(Color(0.55, 0.55, 0.55, alpha=0.22))
            c.setFont("Helvetica-Bold", 56)
            c.translate(w / 2, h / 2)
            c.rotate(45)
            c.drawCentredString(0, 0, diagonal)
            c.restoreState()
        c.save()
        buf.seek(0)
        wpage = writer.add_page(page)
        wpage.merge_page(PdfReader(buf).pages[0])
    with open(dst, "wb") as f:
        writer.write(f)


def ensure_pdf(path, outdir):
    """Return a PDF path. Converts .docx with LibreOffice when needed."""
    if path.lower().endswith(".pdf"):
        return path
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("Install LibreOffice (or Word automation) to convert .docx to PDF")
    subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", outdir, path],
                   check=True, capture_output=True)
    return os.path.join(outdir, os.path.splitext(os.path.basename(path))[0] + ".pdf")


def print_pdf(path):
    """Send a PDF to the default printer. Returns True when the job was handed over.
    NOTE: real printer confirmation (spooler job status) is a Phase 2 item."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(path, "print")  # noqa
        else:
            subprocess.run(["lp", path], check=True, capture_output=True)
        return True
    except Exception:
        return False


def print_stamped(set_no, header, master_path, trial=False):
    """Default print function used by workflow.approve_issue."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, f"{set_no.replace('/', '-')}.pdf")
        stamp_pdf(master_path, out, header=header, diagonal="TRIAL" if trial else None)
        return print_pdf(out)
