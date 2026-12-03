"""extract_CRYSTAL_bandgap.py: importable, and its command line still works."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "4. CRYSTAL_setup" / "CRYSTAL_Scripts" / "extract_CRYSTAL_bandgap.py"

# Lines 551-554 of the SP output of rocksalt AgBr from the convex-hull study.
GAP_LINES = (
    " TOP OF VALENCE BANDS -    BAND     27; K    1; EIG -1.1434322E-01 AU\n"
    " BOTTOM OF VIRTUAL BANDS - BAND     28; K   15; EIG  6.6836108E-02 AU\n"
    " INDIRECT ENERGY BAND GAP:   4.9301 eV\n"
    " BOTTOM OF VIRTUAL BANDS - BAND     28; K    1; EIG  1.6009148E-01 AU\n"
)


def test_import_does_not_parse_the_command_line(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pytest", "-q", "something-else"])
    spec = importlib.util.spec_from_file_location("extract_CRYSTAL_bandgap", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # used to exit: "-f/--filename is required"
    gap, kind = module.get_bandgap(["header\n"] + GAP_LINES.splitlines(keepends=True))
    assert kind == "Indirect" and gap == pytest.approx(4.9301, abs=1e-3)


def test_command_line(tmp_path):
    out = tmp_path / "x.out"
    out.write_text("CRYSTAL output\n" + GAP_LINES + " == SCF ENDED - CONVERGENCE ON ENERGY\n")
    r = subprocess.run([sys.executable, str(SCRIPT), "-f", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["4.93014", "Indirect"]
