import os
import sys
import traceback
from pathlib import Path


def _report(text):
    """Save the failure next to the records and tell the user where it is."""
    base = os.environ.get("DOCUGATE_HOME") or (str(Path(os.environ["PROGRAMDATA"]) / "DocuGate")
                                               if os.environ.get("PROGRAMDATA") else str(Path.home() / ".docugate"))
    try:
        Path(base).mkdir(parents=True, exist_ok=True)
        log = Path(base) / "crash.log"
        log.write_text(text, encoding="utf-8")
        where = f"\n\nDetails were saved in:\n{log}"
    except OSError:
        where = ""
    if sys.platform.startswith("win"):
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, "DocuGate could not start." + where + "\n\nPlease send this file to support.",
                                         "DocuGate", 0x10)
    else:
        print(text, file=sys.stderr)


if __name__ == "__main__":
    try:
        from docugate.app import main
        code = main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        _report(traceback.format_exc())
        code = 1
    raise SystemExit(code)
