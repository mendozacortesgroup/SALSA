"""CRYSTAL_status_check.sh on real CRYSTAL23 outputs.

The fixtures in fixtures/crystal_out/ are trimmed copies of real outputs (see
fixtures/PROVENANCE.txt). Four of them never print "TOTAL CPU TIME" although
the run ended normally; they used to be reported as Running, then Stalled.
Set SALSA_REAL_CRYSTAL_OUTPUTS to a folder of complete *.out files to also
check those (every one must be DONE).
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CHECKER = REPO / "4. CRYSTAL_setup" / "CRYSTAL_Scripts" / "CRYSTAL_status_check.sh"
OUTPUTS = Path(__file__).resolve().parent / "fixtures" / "crystal_out"


def status_of(tmp_path, out_text=None, out_file=None, name="calc"):
    work = tmp_path / "step"
    work.mkdir(exist_ok=True)
    (work / f"{name}.d12").write_text("deck\n")
    (work / "submission.slurm").write_text("#!/bin/bash\n")
    out = work / f"{name}.out"
    if out_file is not None:
        shutil.copy(out_file, out)
    elif out_text is not None:
        out.write_text(out_text)
    r = subprocess.run(["bash", str(CHECKER), f"{name}.d12"], cwd=str(work),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()[-1]


@pytest.mark.parametrize("fixture", sorted(p.name for p in OUTPUTS.glob("*.out")))
def test_real_outputs_that_ended_normally_are_done(tmp_path, fixture):
    assert status_of(tmp_path, out_file=OUTPUTS / fixture) == "DONE"


def test_fixtures_include_outputs_without_total_cpu_time():
    lacking = [p.name for p in OUTPUTS.glob("*.out") if "TOTAL CPU TIME" not in p.read_text()]
    assert len(lacking) >= 4


def with_error(line):
    lines = (OUTPUTS / "sp_no_cpu_time.out").read_text().splitlines(keepends=True)
    return "".join(lines[:-2] + [line + "\n"] + lines[-2:])


@pytest.mark.parametrize("line", [
    " ERROR **** CHOLSK **** BASIS SET LINEARLY DEPENDENT",
    " == SCF ENDED - TOO MANY CYCLES               E(AU) -1.3652E+04 CYCLES 500",
])
def test_errors_are_reported_even_with_a_termination_line(tmp_path, line):
    assert status_of(tmp_path, out_text=with_error(line)) == "Error"


def test_error_beats_total_cpu_time(tmp_path):
    text = (OUTPUTS / "sp_with_cpu_time.out").read_text()
    assert status_of(tmp_path, out_text=" ERROR **** NEIGHB **** TOO MANY NEIGHBOURS\n" + text) == "Error"


def test_intermediate_terminations_are_still_running(tmp_path):
    head = "".join((OUTPUTS / "freq_born_tensor_line.out").read_text().splitlines(keepends=True)[:10])
    assert "INT_CALC TERMINATION" in head and "SCF TERMINATION" in head
    assert "ERROR ON BORN TENSORS" in head
    assert status_of(tmp_path, out_text=head) == "Running"


def test_old_unfinished_output_is_stalled(tmp_path):
    work_status = status_of(tmp_path, out_text=" SCF still going\n")
    assert work_status == "Running"
    out = tmp_path / "step" / "calc.out"
    os.utime(out, (0, 0))
    r = subprocess.run(["bash", str(CHECKER), "calc.d12"], cwd=str(tmp_path / "step"),
                       capture_output=True, text=True)
    assert r.stdout.split()[-1] == "Stalled"


def test_no_output_yet_is_waiting(tmp_path):
    assert status_of(tmp_path) == "Waiting"


REAL = os.environ.get("SALSA_REAL_CRYSTAL_OUTPUTS")


@pytest.mark.skipif(not REAL, reason="set SALSA_REAL_CRYSTAL_OUTPUTS to a folder of *.out files")
def test_complete_real_outputs(tmp_path):
    outs = sorted(Path(REAL).glob("*.out"))
    assert outs
    bad = []
    for i, out in enumerate(outs):
        sub = tmp_path / str(i)
        sub.mkdir()
        status = status_of(sub, out_file=out)
        if status != "DONE":
            bad.append((out.name, status))
    assert bad == []
