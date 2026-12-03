"""Stage 1 and Stage 2 scripts: exit status, alpha parsing, a small end-to-end run.

Set SALSA_SLOW_TESTS=1 to also run Stage 2 on the shipped 2016 substitution
table and check it reproduces the published 1153-row inventory (about 1 min).
"""
import csv
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DATASET = REPO / "original_datasets" / "semiconductors_genome_dataset"
STAGE1 = [REPO / "1. Substitution" / name for name in
          ("generate_substitutions_textual.py", "icsd_parser.py", "Semiconductors_Workflow.py")]
STAGE2 = REPO / "2. Approximation" / "GenerateCandidateCompoundInventory.py"


def load_stage2():
    spec = importlib.util.spec_from_file_location("stage2", STAGE2)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(script, dataset, project, *extra):
    env = dict(os.environ, MPLBACKEND="Agg")
    env.pop("SALSA_DIR", None)
    return subprocess.run([sys.executable, str(script), "--dataset", str(dataset),
                           "--output", str(project), *extra],
                          capture_output=True, text=True, env=env, timeout=600)


# ------------------------------------------------------------ alpha parsing
def test_alpha_parsing_keeps_sign_and_exponent(tmp_path):
    table = tmp_path / "subs.txt"
    table.write_text("ion_A ion_B alpha_AB\n"
                     "Na:1+ K:1+ 2.456789\n"
                     "O:2- S:2- -1.5\n"
                     "Cl:1- Br:1- 3e-05\n"
                     "\n"
                     "Ag:1+ Cu:1+ 1.2E+01\n")
    d = load_stage2().compile_substitution_correlations(str(table))
    assert d == {"Na:1+ K:1+": 2.456789, "O:2- S:2-": -1.5,
                 "Cl:1- Br:1-": 3e-05, "Ag:1+ Cu:1+": 12.0}


def test_alpha_parsing_unchanged_for_plain_decimals():
    """The shipped 2016 table parses exactly as the v1.0.0 regex parsed it."""
    path = DATASET / "substitutions_textual_2016.txt"
    new = load_stage2().compile_substitution_correlations(str(path))
    old = {}
    with open(path) as f:
        for line in f.readlines()[1:]:
            old[" ".join(line.split(" ")[:-1])] = float(re.findall(r"\d+\.?\d*", line.split(" ")[-1])[0])
    assert new == old
    assert len(new) == 52670


# --------------------------------------------------------------- exit status
@pytest.mark.parametrize("script", STAGE1 + [STAGE2], ids=lambda p: p.name)
def test_missing_inputs_exit_nonzero(tmp_path, script):
    (tmp_path / "dataset").mkdir()
    r = run_script(script, tmp_path / "dataset", tmp_path / "project")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "Traceback" not in r.stderr


def test_stage2_names_missing_substitution_table(tmp_path):
    r = run_script(STAGE2, DATASET, tmp_path / "project")
    assert r.returncode == 1
    assert "substitutions_textual.txt" in r.stderr and "--substitutions" in r.stderr


# ----------------------------------------------------- small end-to-end run
def small_dataset(tmp_path, n_icsd=3000):
    ds = tmp_path / "dataset"
    ds.mkdir()
    for name in ("Element_Charge_Dictionary.txt", "semiconductors_existing.txt",
                 "known_compositions_and_properties.csv", "property_space_selection_criteria.csv"):
        shutil.copy(DATASET / name, ds / name)
    with open(DATASET / "ICSD-compositions.csv") as src, open(ds / "ICSD-compositions.csv", "w") as dst:
        for i, line in enumerate(src):
            if i >= n_icsd:
                break
            dst.write(line)
    return ds


def test_stage1_then_stage2_on_a_small_dataset(tmp_path):
    ds = small_dataset(tmp_path)
    project = tmp_path / "project"
    for script in STAGE1 + [STAGE2]:
        r = run_script(script, ds, project)
        assert r.returncode == 0, f"{script.name}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"

    sub = project / "substitution_result"
    for name in ("substitutions_textual.txt", "ions_codes", "ions_values",
                 "semiconductors_existing_values.csv", "similar_env_count_matrix.npy",
                 "substitution_matrix_alpha.png"):
        assert (sub / name).is_file(), name
    assert (sub / "substitutions_textual.txt").read_text().startswith("ion_A ion_B alpha_AB\n")

    inventory = project / "Approximation_result" / "new_candidate_compound_inventory.csv"
    with open(inventory, newline="") as f:
        rows = list(csv.reader(f))
    template_header = (REPO / "data" / "template_inventory.csv").read_text().strip().split(",")
    assert sorted(rows[0]) == sorted(template_header)
    assert len(rows) > 1
    assert all(r[rows[0].index("source")] == "new_candidate_compound" for r in rows[1:])
    assert list((project / "Approximation_result").glob("candidate_compounds_upto_20_atom_generated_on_*.csv"))


@pytest.mark.skipif(os.environ.get("SALSA_SLOW_TESTS") != "1", reason="set SALSA_SLOW_TESTS=1")
def test_stage2_with_2016_table_reproduces_published_count(tmp_path):
    r = run_script(STAGE2, DATASET, tmp_path / "project",
                   "--substitutions", str(DATASET / "substitutions_textual_2016.txt"))
    assert r.returncode == 0, r.stderr[-2000:]
    assert "471 / 561 interpolation pairings are allowed" in r.stdout
    inventory = tmp_path / "project" / "Approximation_result" / "new_candidate_compound_inventory.csv"
    with open(inventory, newline="") as f:
        assert sum(1 for _ in csv.reader(f)) - 1 == 1153


def test_stage2_lists_ruled_out_pairs_only_with_verbose(tmp_path):
    ds = small_dataset(tmp_path)
    project = tmp_path / "project"
    for script in STAGE1:
        assert run_script(script, ds, project).returncode == 0
    quiet = run_script(STAGE2, ds, project)
    assert quiet.returncode == 0, quiet.stderr[-2000:]
    inventory = project / "Approximation_result" / "new_candidate_compound_inventory.csv"
    quiet_rows = inventory.read_text()
    loud = run_script(STAGE2, ds, project, "--verbose")
    assert loud.returncode == 0
    assert "No interpolation between" not in quiet.stdout
    assert "No interpolation between" in loud.stdout
    assert "interpolation pairings are allowed" in quiet.stdout
    assert inventory.read_text() == quiet_rows
