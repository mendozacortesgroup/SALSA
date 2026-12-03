"""Workflow manager behavior: exit status, step tracking, prompts, project layout.

The stage scripts are replaced by small stubs inside a throwaway SALSA_DIR, so
these tests run in seconds and never touch the real Projects/ directory.
"""
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MANAGER = "SALSA_WorkFlow_Manager.py"

STUB = textwrap.dedent('''\
    import os, sys
    name = os.path.basename(__file__)
    args = sys.argv[1:]
    project = args[args.index("--output") + 1] if "--output" in args else None
    if project:
        with open(os.path.join(project, "ran_" + name), "w") as f:
            f.write(" ".join(args))
    {body}
    sys.exit({code})
''')

CANDIDATES = "compound_name,index\\nAg2S,\\nAgBr,\\n"


def write_stub(path, code=0, body="pass"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(STUB.format(code=code, body=body))


def make_salsa(tmp_path, stage1_codes=(0, 0, 0), stage2_code=0, stage2_writes=True,
               propagate_code=0, propagate_body="pass", shipped_table=False):
    salsa = tmp_path / "salsa"
    (salsa / "data").mkdir(parents=True)
    shutil.copy(REPO / MANAGER, salsa / MANAGER)
    shutil.copy(REPO / "setup_project.sh", salsa / "setup_project.sh")
    shutil.copy(REPO / "banner.txt", salsa / "banner.txt")
    shutil.copy(REPO / "data" / "template_inventory.csv", salsa / "data" / "template_inventory.csv")
    dataset = salsa / "original_datasets" / "toy_dataset"
    dataset.mkdir(parents=True)
    if shipped_table:
        (dataset / "substitutions_textual_2016.txt").write_text("ion_A ion_B alpha_AB\n")
    for script, code in zip(["generate_substitutions_textual.py", "icsd_parser.py",
                             "Semiconductors_Workflow.py"], stage1_codes):
        write_stub(salsa / "1. Substitution" / script, code)
    body = "pass"
    if stage2_writes:
        body = ('open(os.path.join(project, "Approximation_result", '
                f'"new_candidate_compound_inventory.csv"), "w").write("{CANDIDATES}")')
    write_stub(salsa / "2. Approximation" / "GenerateCandidateCompoundInventory.py", stage2_code, body)
    (salsa / "propagate.py").write_text(textwrap.dedent(f'''\
        import sys
        open("propagate_ran", "w").write(" ".join(sys.argv[1:]))
        {propagate_body}
        sys.exit({propagate_code})
    '''))
    return salsa


def run_manager(salsa, answers=None, args=(), stdin=None):
    env = dict(os.environ, SALSA_DIR=str(salsa))
    return subprocess.run([sys.executable, str(salsa / MANAGER), *args],
                          input=answers, stdin=stdin, env=env, cwd=str(salsa),
                          capture_output=True, text=True, timeout=120)


def project(salsa, name="demo"):
    return salsa / "Projects" / name


# ------------------------------------------------------------------ CLI / EOF
def test_help_prints_usage_and_exits(tmp_path):
    salsa = make_salsa(tmp_path)
    r = run_manager(salsa, args=["--help"])
    assert r.returncode == 0
    assert "usage:" in r.stdout and "--new-project" in r.stdout
    assert not (salsa / "Projects").exists()


def test_no_input_exits_nonzero_with_message(tmp_path):
    salsa = make_salsa(tmp_path)
    r = run_manager(salsa, stdin=subprocess.DEVNULL)
    assert r.returncode == 2
    assert "Input ended" in r.stderr
    assert "Traceback" not in r.stderr


def test_input_ending_mid_prompts_exits_nonzero(tmp_path):
    salsa = make_salsa(tmp_path)
    r = run_manager(salsa, "demo\n1\ny\n")
    assert r.returncode == 2
    assert not (project(salsa) / "ran_generate_substitutions_textual.py").exists()


# ------------------------------------------------------------ step results
def test_stage1_and_2_success(tmp_path):
    salsa = make_salsa(tmp_path)
    r = run_manager(salsa, "demo\n1\ny\ny\nn\n")
    assert r.returncode == 0, r.stdout + r.stderr
    p = project(salsa)
    for script in ["generate_substitutions_textual.py", "icsd_parser.py", "Semiconductors_Workflow.py",
                   "GenerateCandidateCompoundInventory.py"]:
        assert (p / f"ran_{script}").exists()
    assert (p / "inventory.csv").read_text() == CANDIDATES.replace("\\n", "\n")
    assert "every selected step succeeded" in r.stdout
    assert "No cluster jobs were submitted: propagate.py was not run." in r.stdout
    assert not (salsa / "propagate_ran").exists()


@pytest.mark.parametrize("failing", [0, 1, 2])
def test_stage1_failure_stops_workflow(tmp_path, failing):
    codes = [0, 0, 0]
    codes[failing] = 3
    salsa = make_salsa(tmp_path, stage1_codes=codes)
    r = run_manager(salsa, "demo\n1\ny\ny\ny\n")
    assert r.returncode == 1
    assert "exited with status 3" in r.stdout
    assert "every selected step succeeded" not in r.stdout
    assert "an earlier step failed" in r.stdout
    assert not (project(salsa) / "ran_GenerateCandidateCompoundInventory.py").exists()
    assert not (salsa / "propagate_ran").exists()


def test_stage2_failure_exits_nonzero(tmp_path):
    salsa = make_salsa(tmp_path, stage2_code=1, stage2_writes=False)
    r = run_manager(salsa, "demo\n1\nn\ny\nn\n")
    assert r.returncode == 1
    assert "Stage 2 approximation" in r.stdout and "FAILED" in r.stdout
    assert "every selected step succeeded" not in r.stdout


def test_stage2_without_inventory_output_is_a_failure(tmp_path):
    salsa = make_salsa(tmp_path, stage2_writes=False)
    r = run_manager(salsa, "demo\n1\nn\ny\nn\n")
    assert r.returncode == 1
    assert "new_candidate_compound_inventory.csv was not written" in r.stdout


def test_missing_stage_script_is_a_failure(tmp_path):
    salsa = make_salsa(tmp_path)
    (salsa / "1. Substitution" / "icsd_parser.py").unlink()
    r = run_manager(salsa, "demo\n1\ny\nn\nn\n")
    assert r.returncode == 1
    assert "icsd_parser.py not found" in r.stdout


def test_noop_propagate_reports_nothing_submitted(tmp_path):
    salsa = make_salsa(tmp_path)
    r = run_manager(salsa, "demo\n1\nn\nn\ny\n")
    assert r.returncode == 0
    assert (salsa / "propagate_ran").read_text() == "-d demo --limit 20"
    assert "propagate.py did not report any job submissions" in r.stdout
    assert "No cluster jobs were submitted" not in r.stdout


def test_propagate_summary_line_is_reported(tmp_path):
    salsa = make_salsa(tmp_path, propagate_body='print("Processed 2 row(s); submitted 3 job(s).")')
    r = run_manager(salsa, "demo\n1\nn\nn\ny\n")
    assert r.returncode == 0
    assert "propagate.py reports: Processed 2 row(s); submitted 3 job(s)." in r.stdout


def test_raw_sbatch_lines_are_counted(tmp_path):
    salsa = make_salsa(tmp_path, propagate_body='print("Submitted batch job 12345")')
    r = run_manager(salsa, "demo\n1\nn\nn\ny\n")
    assert r.returncode == 0
    assert "printed 1 'Submitted batch job' line" in r.stdout


def test_propagate_failure_exits_nonzero(tmp_path):
    salsa = make_salsa(tmp_path, propagate_code=4)
    r = run_manager(salsa, "demo\n1\nn\nn\ny\n")
    assert r.returncode == 1
    assert "propagate.py exited with status 4" in r.stdout


def test_propagate_nothing_to_do_is_explained(tmp_path):
    salsa = make_salsa(tmp_path, propagate_code=3)
    r = run_manager(salsa, "demo\n1\nn\nn\ny\n")
    assert r.returncode == 1
    assert "status 3, nothing to do: the inventory is empty" in r.stdout


# -------------------------------------------------------- partial overwrite
# answers after the project name: 2 = partial overwrite, dataset 1, start step,
# [first Stage 1 script], then the propagate question (blank = default)
@pytest.mark.parametrize("answers", ["2\n1\n1\n1\n\n", "2\n1\n2\n\n", "2\n1\n1\n1\nn\n", "2\n1\n2\nn\n"])
def test_partial_overwrite_does_not_run_propagate_unless_asked(tmp_path, answers):
    salsa = make_salsa(tmp_path)
    assert run_manager(salsa, "demo\n1\nn\nn\nn\n").returncode == 0
    r = run_manager(salsa, "demo\n" + answers)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (salsa / "propagate_ran").exists()
    assert "Stage 2 approximation" in r.stdout


def test_partial_overwrite_runs_propagate_when_asked(tmp_path):
    salsa = make_salsa(tmp_path)
    assert run_manager(salsa, "demo\n1\nn\nn\nn\n").returncode == 0
    r = run_manager(salsa, "demo\n2\n1\n2\ny\n")
    assert r.returncode == 0
    assert (salsa / "propagate_ran").exists()


def test_partial_overwrite_completes_an_old_layout(tmp_path):
    salsa = make_salsa(tmp_path)
    old = project(salsa)
    old.mkdir(parents=True)
    (old / "inventory.csv").write_text("keep me\n")
    r = run_manager(salsa, "demo\n2\n1\n3\n")
    assert r.returncode == 0
    assert (old / "inventory.csv").read_text() == "keep me\n"
    assert (old / "template_inventory.csv").exists()
    assert (old / "Approximation_result").is_dir()


# ----------------------------------------------------- shipped 2016 table
def test_shipped_table_offered_when_stage1_not_run(tmp_path):
    salsa = make_salsa(tmp_path, shipped_table=True)
    r = run_manager(salsa, "demo\n1\nn\ny\nn\n1\n")
    assert r.returncode == 0, r.stdout + r.stderr
    args = (project(salsa) / "ran_GenerateCandidateCompoundInventory.py").read_text()
    assert "--substitutions" in args and args.endswith("substitutions_textual_2016.txt")


def test_shipped_table_default_is_project_output(tmp_path):
    salsa = make_salsa(tmp_path, shipped_table=True)
    r = run_manager(salsa, "demo\n1\nn\ny\nn\n\n")
    assert r.returncode == 0
    args = (project(salsa) / "ran_GenerateCandidateCompoundInventory.py").read_text()
    assert "--substitutions" not in args


def test_shipped_table_not_offered_when_stage1_runs(tmp_path):
    salsa = make_salsa(tmp_path, shipped_table=True)
    r = run_manager(salsa, "demo\n1\ny\ny\nn\n")
    assert r.returncode == 0
    assert "Substitution table for the approximation step" not in r.stdout


# ------------------------------------------------------- submission limit
def write_candidates(path, n):
    header = (REPO / "data" / "template_inventory.csv").read_text(encoding="utf-8").strip()
    cols = header.split(",")
    lines = [header]
    for i in range(n):
        row = {c: "" for c in cols}
        row.update(index=str(i), compound_name=f"Ag{i + 1}Br", source="new_candidate_compound",
                   composition_dictionary=f"Ag:{i + 1}::Br:1")
        lines.append(",".join(row[c] for c in cols))
    path.write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize("answer, expected", [("5\n", "5"), ("\n", "20"), ("all\n", "all"),
                                              ("x\n7\n", "7")])
def test_manager_asks_before_starting_many_searches(tmp_path, answer, expected):
    salsa = make_salsa(tmp_path)
    assert run_manager(salsa, "demo\n1\nn\nn\nn\n").returncode == 0
    write_candidates(project(salsa) / "inventory.csv", 25)
    r = run_manager(salsa, "demo\n2\n1\n3\n" + answer)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "25 candidate rows have no USPEX search yet" in r.stdout
    assert (salsa / "propagate_ran").read_text() == f"-d demo --limit {expected}"


def test_manager_does_not_ask_for_a_few_candidates(tmp_path):
    salsa = make_salsa(tmp_path)
    assert run_manager(salsa, "demo\n1\nn\nn\nn\n").returncode == 0
    write_candidates(project(salsa) / "inventory.csv", 3)
    r = run_manager(salsa, "demo\n2\n1\n3\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (salsa / "propagate_ran").read_text() == "-d demo --limit 20"


def test_no_answer_to_the_limit_question_runs_nothing(tmp_path):
    salsa = make_salsa(tmp_path)
    assert run_manager(salsa, "demo\n1\nn\nn\nn\n").returncode == 0
    write_candidates(project(salsa) / "inventory.csv", 25)
    r = run_manager(salsa, "demo\n2\n1\n3\n")
    assert r.returncode == 2
    assert not (salsa / "propagate_ran").exists()


# ------------------------------------------- re-running Stage 2 keeps job state
def test_rerunning_stage2_keeps_started_rows(tmp_path):
    import csv as _csv
    salsa = make_salsa(tmp_path)
    assert run_manager(salsa, "demo\n1\nn\ny\nn\n").returncode == 0  # Stage 2: Ag2S, AgBr
    inv = project(salsa) / "inventory.csv"
    old = ("compound_name,index,compound_ID,status,USPEX_directory,USPEX_SLURM_job_ID\n"
           "Ag2S,,abcde,USPEX(Submitted),/x/USPEX/Ag2S_abcde,1234\n"
           "AgBr,,,,,\n"
           "CuCl,,fghij,CRYSTAL(1_Submitted),/x/USPEX/CuCl_fghij,\n")
    inv.write_text(old)
    r = run_manager(salsa, "demo\n2\n1\n2\nn\n")  # partial overwrite: Stage 2 again
    assert r.returncode == 0, r.stdout + r.stderr
    with open(inv, newline="") as f:
        rows = {row["compound_name"]: row for row in _csv.DictReader(f)}
    assert set(rows) == {"Ag2S", "AgBr", "CuCl"}
    assert rows["Ag2S"]["USPEX_SLURM_job_ID"] == "1234" and rows["Ag2S"]["compound_ID"] == "abcde"
    assert rows["Ag2S"]["status"] == "USPEX(Submitted)"
    assert rows["AgBr"]["status"] == ""
    assert rows["CuCl"]["status"] == "CRYSTAL(1_Submitted)"  # no longer a candidate, still tracked
    # one backup per Stage 2 run (the first one is of the header-only inventory)
    backups = sorted((project(salsa) / "inventory_backups").glob("inventory_*.csv"))
    assert len(backups) == 2 and [b.read_text() for b in backups].count(old) == 1

    r = run_manager(salsa, "demo\n2\n1\n2\nn\n")
    assert r.returncode == 0
    assert len(list((project(salsa) / "inventory_backups").glob("inventory_*.csv"))) == 3
