import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_selftest_in_process(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from docugate import app
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("DOCUGATE_HOME", str(tmp_path / "home"))
    out = tmp_path / "result.txt"
    assert app.selftest(str(out)) == 0
    text = out.read_text()
    assert "SELFTEST OK" in text and "print pipeline ok" in text and "machine id" in text


def test_selftest_runs_as_the_packaged_program_would(tmp_path):
    out = tmp_path / "r.txt"
    env = {**os.environ, "DOCUGATE_HOME": str(tmp_path / "h"), "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, str(ROOT / "packaging" / "launcher.py"), "--selftest", str(out)], cwd=ROOT,
                       env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "SELFTEST OK" in out.read_text()


def test_packaging_files_are_consistent():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "build-windows.yml").read_text())
    assert wf["jobs"]["build"]["runs-on"] == "windows-latest"
    iss = (ROOT / "packaging" / "DocuGate.iss").read_text()
    assert "commonappdata" in iss and "uninsneveruninstall" in iss and "users-modify" in iss
    ps = (ROOT / "packaging" / "build_windows.ps1").read_text()
    for needle in ("--selftest", "/VERYSILENT", "collect-all pypdfium2", "docugate/assets;docugate/assets"):
        assert needle in ps
    assert (ROOT / "packaging" / "icon.ico").stat().st_size > 1000
    assert (ROOT / "docugate" / "assets" / "icon.png").exists()


def test_start_up_failures_are_saved_for_support(tmp_path, monkeypatch, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("launcher", ROOT / "packaging" / "launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    monkeypatch.setenv("DOCUGATE_HOME", str(tmp_path / "records"))
    launcher._report("Traceback ...\nImportError: DLL load failed while importing _rust")
    assert "DLL load failed" in (tmp_path / "records" / "crash.log").read_text()
