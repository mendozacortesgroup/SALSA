"""Tests for propagate.py, the stage 3-4 driver.

The integration tests run propagate.py as the workflow manager does (a
subprocess, -d <project>) against a project whose path contains spaces, with
fake `sbatch`/`squeue` on PATH, the real USPEX/CRYSTAL status-check scripts,
the real instantiate_Step*.sh scripts and instantiate_D12.py, and a trimmed
copy of real USPEX output (fixtures/uspex_results1).
"""

import csv
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
PROPAGATE = REPO / "propagate.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
USPEX_RESULTS = FIXTURES / "uspex_results1"

spec = importlib.util.spec_from_file_location("propagate", PROPAGATE)
propagate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(propagate)

V100_TEMPLATE_HEADER = (
    "index,compound_name,compound_ID,calculation_name,composition_dictionary,source,status,"
    "interpolated_property_dictionary,interpolated_properties_in_target_region,"
    "interpolated_properties_in_ideal_region,parent_1_compound_name,parent_1_fraction,"
    "parent_2_compound_name,parent_2_fraction,USPEX_started,new_USPEX_started,USPEX_directory,"
    "USPEX_archive_directory,USPEX_status,USPEX_SLURM_job_ID,USPEX_update_timestamp,"
    "USPEX_max_percent_done,USPEX_min_jobs_remaining,USPEX_current_generation,"
    "USPEX_generation_streak,stalled_in_USPEX,USPEX_done,USPEX_best_structure,USPEX_best_enthalpy,"
    "USPEX_best_property_dictionary,USPEX_status_update_timestamp,CRYSTAL_started,"
    "new_CRYSTAL_started,CRYSTAL_directory,CRYSTAL_input_file,CRYSTAL_archive_directory,"
    "CRYSTAL_status,CRYSTAL_current_step,CRYSTAL_current_step_directory,CRYSTAL_directory_by_step,"
    "CRYSTAL_status_by_step,CRYSTAL_SLURM_job_ID,CRYSAL_update_timestamp,stalled_in_CRYSTAL,"
    "CRYSTAL_done,CRYSTAL_output_structure,CRYSTAL_output_energy,CRYSTAL_output_property_dictionary,"
    "CRYSTAL_properties_in_target_region,CRYSTAL_properties_in_ideal_region,"
    "CRYSTAL_status_update_timestamp,champion_compound,row_last_updated"
)
COLUMNS = V100_TEMPLATE_HEADER.split(",")

FAKE_SBATCH = r"""#!/bin/bash
state="$FAKE_SLURM_STATE"
echo "$PWD|$*" >> "$state/sbatch_calls"
if [[ -f "$state/fail" ]]; then
    echo "sbatch: error: Batch job submission failed: Invalid account" >&2
    exit 1
fi
n=$(cat "$state/counter" 2>/dev/null || echo 1000)
n=$((n + 1))
echo "$n" > "$state/counter"
echo "$n" >> "$state/queued"
echo "Submitted batch job $n"
"""

FAKE_SQUEUE = r"""#!/bin/bash
state="$FAKE_SLURM_STATE"
echo "$*" >> "$state/squeue_calls"
job=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -j) job="$2"; shift 2 ;;
        *) shift ;;
    esac
done
if [[ -n "$job" ]] && grep -qx "$job" "$state/queued" 2>/dev/null; then
    echo "$job PENDING"
    exit 0
fi
echo "slurm_load_jobs error: Invalid job id specified" >&2
exit 1
"""


class Env:
    """A SALSA project with a space in its path, fake Slurm and POTCARs."""

    def __init__(self, tmp_path, elements=("Ag", "Br", "S")):
        self.root = tmp_path / "salsa projects"
        self.project = self.root / "Projects" / "demo project"
        self.project.mkdir(parents=True)
        (self.project / "log").write_text("SALSA project log\n")
        self.state = tmp_path / "slurm state"
        self.state.mkdir()
        self.bin = tmp_path / "fake bin"
        self.bin.mkdir()
        for name, body in (("sbatch", FAKE_SBATCH), ("squeue", FAKE_SQUEUE)):
            path = self.bin / name
            path.write_text(body)
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.potcars = tmp_path / "pot cars"
        self.potcars.mkdir()
        for el in elements:
            (self.potcars / "POTCAR_{}".format(el)).write_text("fake POTCAR {}\n".format(el))

    def write_inventory(self, rows):
        with open(self.project / "inventory.csv", "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            for i, row in enumerate(rows, 1):
                full = {c: "" for c in COLUMNS}
                full["index"] = str(i)
                full.update(row)
                writer.writerow(full)

    def inventory(self):
        return pd.read_csv(self.project / "inventory.csv", dtype=str, keep_default_na=False,
                           encoding="utf-8-sig")

    def run(self, *args):
        env = dict(os.environ)
        env["SALSA_DIR"] = str(REPO)
        env["SALSA_POTCAR_DIR"] = str(self.potcars)
        env["FAKE_SLURM_STATE"] = str(self.state)
        env["PATH"] = str(self.bin) + os.pathsep + env["PATH"]
        for var in ("SALSA_SUBMIT_CMD", "SALSA_QUEUE_CMD", "SALSA_USPEX_STATUS_SCRIPT",
                    "SALSA_CRYSTAL_STATUS_SCRIPT"):
            env.pop(var, None)
        return subprocess.run([sys.executable, str(PROPAGATE), "-d", str(self.project)] + list(args),
                              cwd=str(REPO), env=env, capture_output=True, text=True, timeout=600)

    def sbatch_calls(self):
        path = self.state / "sbatch_calls"
        return path.read_text().splitlines() if path.exists() else []

    def dequeue(self, job_id):
        path = self.state / "queued"
        jobs = [j for j in path.read_text().split() if j != str(job_id)]
        path.write_text("".join(j + "\n" for j in jobs))


NEW_ROW = {"compound_name": "Ag4Br2S", "composition_dictionary": "Ag:4::Br:2::S:1",
           "source": "new_candidate_compound", "interpolated_property_dictionary": "band_gap:1.230",
           "interpolated_properties_in_target_region": "1"}


def row0(env):
    return env.inventory().iloc[0]


# --------------------------------------------------------------------------- #
# Unit tests
# --------------------------------------------------------------------------- #
def test_project_name_resolves_under_salsa_dir(tmp_path):
    assert propagate.resolve_project_dir("abc", tmp_path) == tmp_path / "Projects" / "abc"
    assert propagate.resolve_project_dir(str(tmp_path / "x y"), tmp_path) == (tmp_path / "x y")


def test_best_individual_uses_structure_id_not_origin_column(tmp_path):
    rows = propagate.parse_best_individuals(USPEX_RESULTS / "BESTIndividuals")
    assert rows[-1]["origin"] == "keptBest"
    best = propagate.best_individual(rows)
    assert best["ID"] == 208 and best["enthalpy"] == pytest.approx(-19.781)


def test_best_structure_cif_from_real_uspex_output(tmp_path):
    results = tmp_path / "results1"
    shutil.copytree(USPEX_RESULTS, results)
    out, struc_id, enthalpy = propagate.save_best_USPEX_structure(results)
    from ase.io import read
    atoms = read(str(out))
    assert struc_id == 208
    assert atoms.get_chemical_formula() == "Ag4Br2S"
    # BESTIndividuals lists 202.302 A^3 for this individual
    assert atoms.get_volume() == pytest.approx(202.302, abs=0.01)
    assert out.read_text().count("data_") == 1


def test_structure_ids_match_exactly(tmp_path):
    (tmp_path / "BESTIndividuals").write_text(
        "Gen   ID    Origin   Composition    Enthalpy   Volume  Density   Fitness   KPOINTS  SYMM\n"
        "                                      (eV)     (A^3)  (g/cm^3)\n"
        "  1   23   RandTop   [   1  1 ]   -5.000    50.000   6.000    -5.000  [ 6  6  6]  225\n")
    block = ("data_findsym-STRUC-{n}\n_symmetry_Int_Tables_number 1\n_cell_length_a {a}\n"
             "_cell_length_b {a}\n_cell_length_c {a}\n_cell_angle_alpha 90\n_cell_angle_beta 90\n"
             "_cell_angle_gamma 90\nloop_\n_space_group_symop_operation_xyz\nx,y,z\nloop_\n"
             "_atom_site_label\n_atom_site_type_symbol\n_atom_site_fract_x\n_atom_site_fract_y\n"
             "_atom_site_fract_z\nAg Ag 0 0 0\nBr Br 0.5 0.5 0.5\n")
    (tmp_path / "symmetrized_structures.cif").write_text(
        block.format(n=230, a=9.0) + block.format(n=23, a=3.0) + block.format(n=231, a=8.0))
    out, struc_id, _ = propagate.save_best_USPEX_structure(tmp_path)
    assert struc_id == 23
    text = out.read_text()
    assert "STRUC-23\n" in text and "_cell_length_a 3.0" in text and "9.0" not in text


def test_unusable_symmetrized_entry_falls_back_to_gathered_poscars(tmp_path):
    results = tmp_path / "results1"
    shutil.copytree(USPEX_RESULTS, results)
    cif = results / "symmetrized_structures.cif"
    lines = cif.read_text().splitlines(keepends=True)
    start = next(i for i, l in enumerate(lines) if l.startswith("data_findsym-STRUC-208"))
    end = next(i for i, l in enumerate(lines) if l.startswith("data_findsym-STRUC-209"))
    kept = [l for l in lines[start:end] if not l.strip()[:2] in ("Ag", "Br", "S ")
            and not l.strip().startswith("S ")]
    cif.write_text("".join(lines[:start] + kept + lines[end:]))
    out, struc_id, _ = propagate.save_best_USPEX_structure(results)
    from ase.io import read
    atoms = read(str(out))
    assert struc_id == 208 and atoms.get_chemical_formula() == "Ag4Br2S"


def test_status_parsers():
    uspex = ('The status of the USPEX optimization in X_1 is "Running"\n'
             "This optimization is at most 40% complete and requires at least 120 more individual "
             "calculations.\nThis is currenly on generation 7 and has had a streak of 3 previous "
             "generation(s) with the same best fitness.\n")
    status, info = propagate.parse_uspex_status(uspex)
    assert status == "Running"
    assert info == {"USPEX_max_percent_done": "40%", "USPEX_min_jobs_remaining": "120",
                    "USPEX_current_generation": "7", "USPEX_generation_streak": "3"}
    assert propagate.parse_uspex_status(" ------ \n")[0] is None
    crystal = " ------------- \n a_b.d12  Waiting\n"
    assert propagate.parse_crystal_status(crystal, "a_b.d12") == "Waiting"
    assert propagate.parse_crystal_status(" ---------- \n", "a_b.d12") is None


def test_state_round_trip_and_legacy_columns(tmp_path):
    env = Env(tmp_path)
    legacy = dict(NEW_ROW, compound_ID="abcde", calculation_name="Ag4Br2S_abcde",
                  status="CRYSTAL(1_Submitted)", CRYSTAL_current_step="1",
                  CRYSTAL_status_by_step="{'1': 'Submitted', '2': 'Not_Started'}",
                  CRYSTAL_directory_by_step="{'1': '/x/Step1_SP', '2': '/x/Step2_SP'}",
                  CRYSAL_update_timestamp="10:00:00 2023-04-01", stalled_in_CRYSTAL="False",
                  CRYSTAL_started="True")
    env.write_inventory([legacy])
    df = propagate.read_inventory(env.project / "inventory.csv")
    assert "CRYSAL_update_timestamp" not in df.columns
    ctx = propagate.Context(env.project, REPO)
    row = propagate.InventoryRow(df.iloc[0], ctx)
    assert row.CRYSTAL_status_by_step == {"1": "Submitted", "2": "Not_Started"}
    assert row.CRYSTAL_update_timestamp == "10:00:00 2023-04-01"
    assert row.CRYSTAL_current_step == "1" and row.stalled_in_CRYSTAL is False
    assert row.CRYSTAL_started is True
    assert row.composition_dictionary == {"Ag": 4, "Br": 2, "S": 1}
    exported = row.export_row()
    assert json.loads(exported["CRYSTAL_status_by_step"]) == {"1": "Submitted", "2": "Not_Started"}
    assert exported["interpolated_property_dictionary"] == "band_gap:1.230"
    for key, value in exported.items():
        df.at[0, key] = value
    propagate.write_inventory(df, env.project / "inventory.csv")
    again = propagate.InventoryRow(propagate.read_inventory(env.project / "inventory.csv").iloc[0], ctx)
    for key in ("CRYSTAL_status_by_step", "CRYSTAL_directory_by_step", "CRYSTAL_current_step",
                "composition_dictionary", "CRYSTAL_started", "stalled_in_CRYSTAL",
                "CRYSTAL_update_timestamp", "interpolated_property_dictionary"):
        assert getattr(again, key) == getattr(row, key), key


# --------------------------------------------------------------------------- #
# Integration tests
# --------------------------------------------------------------------------- #
def test_template_example_rows_are_not_submitted(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([
        {"compound_name": "Ag4Br2S", "compound_ID": "xta0x", "calculation_name": "Ag4Br2S_xta0x",
         "composition_dictionary": "Ag:4::Br:2::S:1", "source": "new_candidate_compound"},
        {"compound_name": "Ag", "composition_dictionary": "Ag:1", "source": "new_candidate_compound",
         "status": "status"},
    ])
    result = env.run()
    assert result.returncode == propagate.EXIT_NOTHING_TO_DO, result.stdout + result.stderr
    assert "example row" in result.stdout and "Nothing to do" in result.stdout
    assert env.sbatch_calls() == []
    assert not (env.project / "USPEX" / "Ag4Br2S_xta0x").exists()


def test_example_rows_run_when_explicitly_allowed(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([{"compound_name": "Ag", "composition_dictionary": "Ag:1",
                          "source": "new_candidate_compound", "status": "status"}])
    result = env.run("--allow-example-rows")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(env.sbatch_calls()) == 1


def test_empty_inventory_says_so(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([])
    result = env.run()
    assert result.returncode == propagate.EXIT_NOTHING_TO_DO
    assert "Nothing to do" in result.stdout
    assert "submitted" not in result.stdout.lower()


def test_missing_project_is_an_error(tmp_path):
    env = Env(tmp_path)
    shutil.rmtree(env.project)
    result = env.run()
    assert result.returncode == propagate.EXIT_USAGE
    assert "does not exist" in result.stderr


def test_dry_run_sets_up_but_submits_nothing(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([NEW_ROW])
    result = env.run("--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert env.sbatch_calls() == []
    assert "[dry-run] would run: sbatch USPEX_submission.slurm" in result.stdout
    row = row0(env)
    assert row["status"] == "USPEX(Waiting)" and row["USPEX_SLURM_job_ID"] == ""
    assert (Path(row["USPEX_directory"]) / "INPUT.txt").is_file()


def test_missing_potcar_stalls_without_being_overwritten(tmp_path):
    env = Env(tmp_path, elements=("Ag", "Br"))
    env.write_inventory([NEW_ROW])
    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    row = row0(env)
    assert row["status"] == "Stalled because POTCAR missing (S)"
    assert row["USPEX_directory"] == ""
    assert env.sbatch_calls() == []
    compound_id = row["compound_ID"]
    (env.potcars / "POTCAR_S").write_text("fake\n")
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    row = row0(env)
    assert row["compound_ID"] == compound_id and row["status"] == "USPEX(Submitted)"


def test_submission_failure_exits_nonzero(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([NEW_ROW])
    (env.state / "fail").write_text("")
    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    assert "Invalid account" in result.stdout + result.stderr
    assert row0(env)["status"] != "USPEX(Submitted)"


def test_full_pipeline_with_reloads(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([NEW_ROW])

    # run 1: new candidate -> USPEX directory -> submitted
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    row = row0(env)
    calc = row["calculation_name"]
    assert calc == "Ag4Br2S_" + row["compound_ID"] and len(row["compound_ID"]) == 5
    assert row["status"] == "USPEX(Submitted)" and row["USPEX_SLURM_job_ID"] == "1001"
    uspex_dir = Path(row["USPEX_directory"])
    assert uspex_dir == env.project / "USPEX" / calc
    assert env.sbatch_calls() == ["{}|USPEX_submission.slurm".format(uspex_dir)]
    input_txt = (uspex_dir / "INPUT.txt").read_text()
    assert "Ag Br S" in input_txt and "4 2 1" in input_txt and "ATOM_TYPES" not in input_txt
    assert sorted(p.name for p in (uspex_dir / "Specific").glob("POTCAR_*")) == \
        ["POTCAR_Ag", "POTCAR_Br", "POTCAR_S"]
    assert calc in (uspex_dir / "USPEX_submission.slurm").read_text()
    assert row["interpolated_property_dictionary"] == "band_gap:1.230"

    # run 2: still queued -> not submitted twice
    assert env.run().returncode == 0
    assert len(env.sbatch_calls()) == 1 and row0(env)["status"] == "USPEX(Submitted)"

    # run 3: job vanished while USPEX never started -> resubmitted
    env.dequeue(1001)
    assert env.run().returncode == 0
    assert len(env.sbatch_calls()) == 2 and row0(env)["USPEX_SLURM_job_ID"] == "1002"

    # run 4: USPEX finished -> best structure -> CRYSTAL Step1 set up and submitted
    env.dequeue(1002)
    shutil.copytree(USPEX_RESULTS, uspex_dir / "results1")
    (uspex_dir / "USPEX_IS_DONE").write_text("")
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    row = row0(env)
    assert row["USPEX_status"] == "DONE" and row["USPEX_best_structure_ID"] == "208"
    assert float(row["USPEX_best_enthalpy"]) == pytest.approx(-19.781)
    crystal_dir = env.project / "CRYSTAL" / calc
    step1, step2 = crystal_dir / "Step1_SP", crystal_dir / "Step2_SP"
    d12 = (step1 / "{}.d12".format(calc)).read_text()
    assert d12.startswith(calc + "\nCRYSTAL\n0 0 0\n1\n")
    assert "247 " in d12 and "99 0" in d12
    assert calc in (step1 / "submission.slurm").read_text()
    assert row["status"] == "CRYSTAL(1_Submitted)" and row["CRYSTAL_SLURM_job_ID"] == "1003"
    assert json.loads(row["CRYSTAL_status_by_step"]) == {"1": "Submitted", "2": "Not_Started"}
    assert env.sbatch_calls()[-1] == "{}|submission.slurm".format(step1)

    # run 5: queued, no output yet -> nothing new
    assert env.run().returncode == 0
    assert len(env.sbatch_calls()) == 3

    # run 6: Step1 finished -> Step2 set up and submitted
    env.dequeue(1003)
    (step1 / "{}.out".format(calc)).write_text("...\n TOTAL CPU TIME =     12.3\n")
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    row = row0(env)
    assert row["status"] == "CRYSTAL(2_Submitted)" and row["CRYSTAL_current_step"] == "2"
    assert json.loads(row["CRYSTAL_status_by_step"]) == {"1": "DONE", "2": "Submitted"}
    assert env.sbatch_calls()[-1] == "{}|submission.slurm".format(step2)

    # run 7: Step2 finished -> DONE; run 8: nothing more to do
    env.dequeue(1004)
    (step2 / "{}.out".format(calc)).write_text("TOTAL CPU TIME\n")
    assert env.run().returncode == 0
    assert row0(env)["status"] == "DONE" and row0(env)["CRYSTAL_done"] == "True"
    result = env.run()
    assert result.returncode == 0 and len(env.sbatch_calls()) == 4
    log = (env.project / "log").read_text()
    assert "Submitted Step 2 of CRYSTAL calculation" in log


def test_crystal_job_that_died_is_reported(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([NEW_ROW])
    assert env.run().returncode == 0
    row = row0(env)
    uspex_dir = Path(row["USPEX_directory"])
    env.dequeue(1001)
    shutil.copytree(USPEX_RESULTS, uspex_dir / "results1")
    (uspex_dir / "USPEX_IS_DONE").write_text("")
    assert env.run().returncode == 0
    calc = row["calculation_name"]
    out = env.project / "CRYSTAL" / calc / "Step1_SP" / "{}.out".format(calc)
    out.write_text("SCF still going\n")
    old = time.time() - 3 * 3600
    os.utime(out, (old, old))
    env.dequeue(1002)
    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    assert row0(env)["status"] == "CRYSTAL(1_Stalled)"
    assert len(env.sbatch_calls()) == 2  # not resubmitted blindly


@pytest.mark.parametrize("script", [
    "3. USPEX_setup/USPEX_scripts/USPEX_status_check",
    "3. USPEX_setup/USPEX_scripts/reset_USPEX.sh",
    "4. CRYSTAL_setup/CRYSTAL_Scripts/CRYSTAL_status_check.sh",
    "4. CRYSTAL_setup/CRYSTAL_Scripts/print_bandgap_CRYSTAL.sh",
    "4. CRYSTAL_setup/CRYSTAL_Scripts/instantiate_D12.py",
    "4. CRYSTAL_setup/DefaultCRYSTALinput/instantiate_Step1.sh",
    "4. CRYSTAL_setup/DefaultCRYSTALinput/instantiate_Step2.sh",
    "propagate.py",
])
def test_driver_scripts_are_executable(script):
    path = REPO / script
    assert os.access(path, os.X_OK), script
    mode = subprocess.run(["git", "ls-files", "-s", script], cwd=str(REPO),
                          capture_output=True, text=True).stdout.split()
    if mode:  # inside a git checkout: the committed mode must carry the bit too
        assert mode[0] == "100755", script


CRYSTAL_OUT = FIXTURES / "crystal_out"


def advance_to_crystal_step1(env):
    """Run propagate.py until the single NEW_ROW has CRYSTAL Step 1 submitted."""
    env.write_inventory([NEW_ROW])
    assert env.run().returncode == 0
    row = row0(env)
    uspex_dir = Path(row["USPEX_directory"])
    env.dequeue(1001)
    shutil.copytree(USPEX_RESULTS, uspex_dir / "results1")
    (uspex_dir / "USPEX_IS_DONE").write_text("")
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert row0(env)["status"] == "CRYSTAL(1_Submitted)"
    env.dequeue(1002)
    calc = row["calculation_name"]
    return calc, env.project / "CRYSTAL" / calc


def test_crystal_output_without_total_cpu_time_counts_as_done(tmp_path):
    env = Env(tmp_path)
    calc, crystal_dir = advance_to_crystal_step1(env)
    shutil.copy(CRYSTAL_OUT / "sp_no_cpu_time.out", crystal_dir / "Step1_SP" / "{}.out".format(calc))
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    row = row0(env)
    assert row["status"] == "CRYSTAL(2_Submitted)"
    assert json.loads(row["CRYSTAL_status_by_step"]) == {"1": "DONE", "2": "Submitted"}


def test_crystal_error_output_fails_the_row(tmp_path):
    env = Env(tmp_path)
    calc, crystal_dir = advance_to_crystal_step1(env)
    text = (CRYSTAL_OUT / "sp_no_cpu_time.out").read_text()
    (crystal_dir / "Step1_SP" / "{}.out".format(calc)).write_text(
        " ERROR **** CHOLSK **** BASIS SET LINEARLY DEPENDENT\n" + text)
    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    assert row0(env)["status"] == "CRYSTAL(1_Error)"
    assert len(env.sbatch_calls()) == 2


def test_malformed_row_is_marked_and_the_others_still_run(tmp_path):
    env = Env(tmp_path)
    bad = dict(NEW_ROW, compound_name="Broken", composition_dictionary="Ag4Br2S")
    good = dict(NEW_ROW, compound_name="AgBr", composition_dictionary="Ag:1::Br:1")
    env.write_inventory([bad, good])
    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    assert "Traceback" not in result.stderr
    inv = env.inventory()
    assert inv.iloc[0]["status"] == "Stalled because inventory row unreadable"
    assert inv.iloc[0]["composition_dictionary"] == "Ag4Br2S"
    assert "Broken: cannot read this inventory row" in result.stdout
    assert inv.iloc[1]["status"] == "USPEX(Submitted)"
    assert len(env.sbatch_calls()) == 1


@pytest.mark.parametrize("composition", ["Ag:1.0::Br:1", "Ag:one::Br:1", "Ag:0::Br:1", "Ag:-1::Br:1",
                                         "ag:1::Br:1"])
def test_invalid_composition_fails_the_row_without_writing_uspex_input(tmp_path, composition):
    env = Env(tmp_path)
    good = dict(NEW_ROW, compound_name="AgBr", composition_dictionary="Ag:1::Br:1")
    env.write_inventory([dict(NEW_ROW, compound_name="Bad", composition_dictionary=composition), good])
    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    inv = env.inventory()
    assert inv.iloc[0]["status"] == "Stalled because composition invalid"
    assert inv.iloc[0]["USPEX_directory"] == ""
    assert "is invalid" in result.stdout
    assert inv.iloc[1]["status"] == "USPEX(Submitted)"
    assert len(env.sbatch_calls()) == 1


FLAKY_INSTANTIATE = r"""#!/bin/bash
# fails while the marker file exists, then behaves like the real script
if [[ -f "$(dirname "${BASH_SOURCE[0]}")/FAIL_SETUP" ]]; then
    echo "simulated setup failure" >&2
    exit 1
fi
exec bash "$(dirname "${BASH_SOURCE[0]}")/real_instantiate_Step1.sh" "$@"
"""


def test_failed_crystal_setup_is_retried(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([NEW_ROW])
    assert env.run().returncode == 0
    inputs = env.project / "CRYSTAL" / "inputs"
    (inputs / "instantiate_Step1.sh").rename(inputs / "real_instantiate_Step1.sh")
    (inputs / "instantiate_Step1.sh").write_text(FLAKY_INSTANTIATE)
    (inputs / "FAIL_SETUP").write_text("")
    row = row0(env)
    uspex_dir = Path(row["USPEX_directory"])
    env.dequeue(1001)
    shutil.copytree(USPEX_RESULTS, uspex_dir / "results1")
    (uspex_dir / "USPEX_IS_DONE").write_text("")

    result = env.run()
    assert result.returncode == propagate.EXIT_FAILED
    assert "simulated setup failure" in result.stdout
    assert row0(env)["status"] == "CRYSTAL(1_Stalled)"

    result = env.run()  # still failing: still stalled, nothing submitted
    assert result.returncode == propagate.EXIT_FAILED
    assert row0(env)["status"] == "CRYSTAL(1_Stalled)" and len(env.sbatch_calls()) == 1

    (inputs / "FAIL_SETUP").unlink()
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "setting it up again" in result.stdout
    row = row0(env)
    assert row["status"] == "CRYSTAL(1_Submitted)" and row["stalled_in_CRYSTAL"] == "False"
    assert len(env.sbatch_calls()) == 2


def test_missing_crystal_state_is_set_up_again(tmp_path):
    env = Env(tmp_path)
    calc, crystal_dir = advance_to_crystal_step1(env)
    df = propagate.read_inventory(env.project / "inventory.csv")
    for col in ("CRYSTAL_status_by_step", "CRYSTAL_current_step", "CRYSTAL_SLURM_job_ID"):
        df.at[0, col] = ""
    propagate.write_inventory(df, env.project / "inventory.csv")
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no CRYSTAL state recorded" in result.stdout
    assert row0(env)["status"] == "CRYSTAL(1_Submitted)"


def test_reset_row_sets_crystal_up_afresh(tmp_path):
    env = Env(tmp_path)
    calc, crystal_dir = advance_to_crystal_step1(env)
    out = crystal_dir / "Step1_SP" / "{}.out".format(calc)
    out.write_text(" ERROR **** CHOLSK **** BASIS SET LINEARLY DEPENDENT\n")
    assert env.run().returncode == propagate.EXIT_FAILED
    assert row0(env)["status"] == "CRYSTAL(1_Error)"
    assert env.run().returncode == propagate.EXIT_FAILED  # stays failed without a reset

    compound_id = row0(env)["compound_ID"]
    assert env.run("--reset-row", "nosuch").returncode == propagate.EXIT_USAGE
    result = env.run("--reset-row", compound_id)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CRYSTAL state cleared" in result.stdout
    row = row0(env)
    assert row["status"] == "CRYSTAL(1_Submitted)"
    assert json.loads(row["CRYSTAL_status_by_step"]) == {"1": "Submitted", "2": "Not_Started"}
    assert not out.exists()
    kept = list(crystal_dir.parent.glob(crystal_dir.name + ".before-reset-*"))
    assert len(kept) == 1 and (kept[0] / "Step1_SP" / "{}.out".format(calc)).exists()


def test_reset_row_refuses_while_the_job_is_queued(tmp_path):
    env = Env(tmp_path)
    env.write_inventory([NEW_ROW])
    assert env.run().returncode == 0
    row = row0(env)
    env.dequeue(1001)
    uspex_dir = Path(row["USPEX_directory"])
    shutil.copytree(USPEX_RESULTS, uspex_dir / "results1")
    (uspex_dir / "USPEX_IS_DONE").write_text("")
    assert env.run().returncode == 0  # CRYSTAL job 1002 queued
    result = env.run("--reset-row", row["compound_ID"])
    assert result.returncode == propagate.EXIT_USAGE
    assert "still queued" in result.stderr
    assert row0(env)["status"] == "CRYSTAL(1_Submitted)"


def many_rows(n):
    return [dict(NEW_ROW, compound_name="Ag{}Br".format(i + 1),
                 composition_dictionary="Ag:{}::Br:1".format(i + 1)) for i in range(n)]


def test_new_searches_are_capped_by_default(tmp_path):
    env = Env(tmp_path)
    env.write_inventory(many_rows(25))
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(env.sbatch_calls()) == propagate.DEFAULT_NEW_SEARCH_LIMIT == 20
    assert "5 more candidate row(s) wait for the next run" in result.stdout
    inv = env.inventory()
    assert (inv["status"] == "USPEX(Submitted)").sum() == 20
    assert set(inv["status"].iloc[20:]) == {""} and set(inv["compound_ID"].iloc[20:]) == {""}
    # the next run advances the 20 (all still queued) and starts the remaining 5
    result = env.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(env.sbatch_calls()) == 25
    assert "wait for the next run" not in result.stdout


def test_limit_option(tmp_path):
    env = Env(tmp_path)
    env.write_inventory(many_rows(6))
    assert env.run("--limit", "2").returncode == 0
    assert len(env.sbatch_calls()) == 2
    assert env.run("--limit", "0").returncode == 0
    assert len(env.sbatch_calls()) == 2
    assert env.run("--limit", "all").returncode == 0
    assert len(env.sbatch_calls()) == 6
    assert env.run("--limit", "-1").returncode == 2


def test_dry_run_respects_the_limit(tmp_path):
    env = Env(tmp_path)
    env.write_inventory(many_rows(25))
    result = env.run("--dry-run")
    assert result.returncode == 0
    assert result.stdout.count("[dry-run] would run") == 20


def test_rows_and_champions_only_select_rows(tmp_path):
    env = Env(tmp_path)
    rows = many_rows(4)
    rows[2]["champion_compound"] = "yes"
    env.write_inventory(rows)
    assert env.run("--rows", "Ag2Br,Ag4Br").returncode == 0
    inv = env.inventory()
    assert list(inv["status"]) == ["", "USPEX(Submitted)", "", "USPEX(Submitted)"]
    assert env.run("--champions-only").returncode == 0
    assert env.inventory()["status"].iloc[2] == "USPEX(Submitted)"
    assert env.inventory()["status"].iloc[0] == ""
    assert env.run("--rows", "nosuch").returncode == propagate.EXIT_USAGE


def test_missing_potcars_are_reported_once(tmp_path):
    env = Env(tmp_path, elements=())
    env.write_inventory(many_rows(30))
    result = env.run("--dry-run")
    assert result.returncode == propagate.EXIT_FAILED
    out = result.stdout
    assert out.count("compile_POTCARs_locally.sh") == 1
    assert "POTCAR files are missing for 2 element(s): Ag Br." in out
    assert "30 new candidate row(s) need them" in out
    assert sum("POTCAR" in line for line in out.splitlines()) <= 6, out
    assert len(out.splitlines()) < 20, out
    inv = env.inventory()
    assert set(inv["status"]) == {"Stalled because POTCAR missing (Ag Br)"}
    # once the POTCARs exist the rows are picked up
    for el in ("Ag", "Br"):
        (env.potcars / "POTCAR_{}".format(el)).write_text("fake\n")
    assert env.run("--limit", "all").returncode == 0
    assert len(env.sbatch_calls()) == 30
