#!/usr/bin/env python
"""SALSA stages 3-4 driver: advance every inventory row through USPEX -> CRYSTAL.

Usage (from the SALSA directory, as SALSA_WorkFlow_Manager.py does):

    python propagate.py -d <project>            # $SALSA_DIR/Projects/<project>
    python propagate.py -d <project> --dry-run  # set up, submit nothing
    python propagate.py -d <project> --limit 5  # start at most 5 new USPEX searches
    python propagate.py -d <project> --rows <compound_ID>[,<compound_ID>...]
    python propagate.py -d <project> --reset-row <compound_ID>  # redo CRYSTAL for a row

Each run reads <project>/inventory.csv, advances every row as far as it can
without waiting for a job (starting at most --limit new USPEX searches, 20 by
default), and writes the state back to inventory.csv (after every row, so an
interrupted run loses nothing). Run it again (by hand or from
cron) to pick up finished jobs.

Per row:
  new candidate (no USPEX directory yet) -> USPEX directory set up from
      <project>/USPEX/inputs (POTCARs copied in) -> USPEX daemon submitted
  USPEX running / queued                 -> progress recorded
  USPEX finished                         -> best structure written as CIF,
      CRYSTAL Step1 set up from <project>/CRYSTAL/inputs and submitted
  CRYSTAL step finished                  -> next step set up and submitted
  last CRYSTAL step finished             -> row DONE
  CRYSTAL step without input deck or job script (its setup failed)
                                         -> step set up again

Paths (all may be overridden with environment variables):
  SALSA_DIR                    repository root (default: this file's folder)
  SALSA_POTCAR_DIR             POTCAR_<El> files (default "3. USPEX_setup/POTCARs")
  SALSA_USPEX_STATUS_SCRIPT    default "3. USPEX_setup/USPEX_scripts/USPEX_status_check"
  SALSA_CRYSTAL_STATUS_SCRIPT  default "4. CRYSTAL_setup/CRYSTAL_Scripts/CRYSTAL_status_check.sh"
  SALSA_SUBMIT_CMD             job submission command (default "sbatch")
  SALSA_QUEUE_CMD              queue query command (default "squeue")

Exit status: 0 success; 1 at least one row failed or is stalled (see the
messages); 2 bad arguments or project layout; 3 nothing to do (the inventory
is empty or holds only the template's example rows).
"""

import argparse
import base64
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

TIMESTAMP_FORMAT = "%H:%M:%S %Y-%m-%d"

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NOTHING_TO_DO = 0, 1, 2, 3

# New USPEX searches started per run unless --limit says otherwise. Each one is
# a long-running daemon job; a Stage 2 inventory has about 1000 rows.
DEFAULT_NEW_SEARCH_LIMIT = 20

USPEX_DEFAULT_INPUT = Path("3. USPEX_setup") / "DefaultUSPEXinput"
CRYSTAL_DEFAULT_INPUT = Path("4. CRYSTAL_setup") / "DefaultCRYSTALinput"
POTCAR_DEFAULT_DIR = Path("3. USPEX_setup") / "POTCARs"
USPEX_STATUS_SCRIPT = Path("3. USPEX_setup") / "USPEX_scripts" / "USPEX_status_check"
CRYSTAL_STATUS_SCRIPT = Path("4. CRYSTAL_setup") / "CRYSTAL_Scripts" / "CRYSTAL_status_check.sh"

USPEX_SUBMISSION_SCRIPT = "USPEX_submission.slurm"

# Rows shipped as examples in v1.0.0's data/template_inventory.csv. They are
# skipped unless --allow-example-rows is given (they would otherwise start a
# real USPEX search for Ag4Br2S and Ag in every new project).
TEMPLATE_EXAMPLE_ROWS = (
    {"compound_name": "Ag4Br2S", "compound_ID": "xta0x"},
    {"compound_name": "Ag", "compound_ID": "", "status": "status"},
)

# Columns written by this driver. Missing ones are added to the inventory.
STATE_COLUMNS = [
    "compound_ID", "calculation_name", "status",
    "USPEX_started", "new_USPEX_started", "USPEX_directory", "USPEX_status",
    "USPEX_SLURM_job_ID", "USPEX_update_timestamp", "USPEX_max_percent_done",
    "USPEX_min_jobs_remaining", "USPEX_current_generation", "USPEX_generation_streak",
    "stalled_in_USPEX", "USPEX_done", "USPEX_best_structure", "USPEX_best_structure_ID",
    "USPEX_best_enthalpy", "USPEX_status_update_timestamp",
    "CRYSTAL_started", "new_CRYSTAL_started", "CRYSTAL_directory", "CRYSTAL_status",
    "CRYSTAL_current_step", "CRYSTAL_current_step_directory", "CRYSTAL_directory_by_step",
    "CRYSTAL_status_by_step", "CRYSTAL_SLURM_job_ID", "CRYSTAL_update_timestamp",
    "stalled_in_CRYSTAL", "CRYSTAL_done", "CRYSTAL_status_update_timestamp",
    "row_last_updated",
]
# v1.0.0 templates misspelled this column; its value is migrated on load.
LEGACY_COLUMN_NAMES = {"CRYSAL_update_timestamp": "CRYSTAL_update_timestamp"}

BOOLEAN_COLUMNS = {
    "USPEX_started", "new_USPEX_started", "stalled_in_USPEX", "USPEX_done",
    "CRYSTAL_started", "new_CRYSTAL_started", "stalled_in_CRYSTAL", "CRYSTAL_done",
}
STEP_DICT_COLUMNS = {"CRYSTAL_status_by_step", "CRYSTAL_directory_by_step"}

CRYSTAL_FAILED_STATES = ("Files_Missing", "Timed_Out", "Nonexistant", "Stalled", "Halted",
                         "Error")


class PropagateError(RuntimeError):
    """A row cannot be advanced; the message says why."""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def generate_unique_id(length=5):
    return base64.b64encode(os.urandom(64)).decode().replace("/", "").replace("+", "")[:length]


def get_time():
    return datetime.datetime.now().strftime(TIMESTAMP_FORMAT)


def get_file_timestamp(path):
    return datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime(TIMESTAMP_FORMAT)


def _convert_scalar(text):
    """'4' -> 4; anything else stays a string so it round-trips unchanged."""
    text = text.strip()
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    return text


def str_to_dict(dict_string):
    """Parse 'key1:value1::key2:value2' (the inventory's dictionary format)."""
    new_dict = {}
    if not dict_string:
        return new_dict
    for pair in dict_string.split("::"):
        if not pair.strip():
            continue
        if ":" not in pair:
            raise ValueError("cannot parse '{}' in dictionary string '{}'".format(pair, dict_string))
        key, value = pair.split(":", 1)
        new_dict[key.strip()] = _convert_scalar(value)
    return new_dict


def composition_problem(composition):
    """None if ``composition`` maps element symbols to positive integers,
    otherwise what is wrong with it."""
    for element, count in composition.items():
        if not re.fullmatch(r"[A-Z][a-z]{0,2}", str(element)):
            return "'{}' is not an element symbol".format(element)
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            return "the count of {} is '{}', not a positive integer".format(element, count)
    return None


def dict_to_str(a_dict):
    return "::".join("{}:{}".format(k, v) for k, v in a_dict.items())


def step_dict_from_str(text):
    """Read a per-step dict saved as JSON (v1.1), str(dict) or 'k:v::k:v'."""
    if not text:
        return {}
    text = text.strip()
    if text.startswith("{"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            import ast
            value = ast.literal_eval(text)
        return {str(k): str(v) for k, v in value.items()}
    return {str(k): str(v) for k, v in str_to_dict(text).items()}


def step_dict_to_str(a_dict):
    return json.dumps({str(k): str(v) for k, v in a_dict.items()}, sort_keys=False)


def _bool_from_str(text):
    return str(text).strip().lower() in ("true", "1", "yes")


def _step_sort_key(step):
    try:
        return (0, int(step))
    except ValueError:
        return (1, step)


# --------------------------------------------------------------------------- #
# Logging: everything printed also goes to <project>/log
# --------------------------------------------------------------------------- #
class Tee:
    def __init__(self, stream, logfile):
        self.stream, self.logfile = stream, logfile

    def write(self, message):
        self.stream.write(message)
        self.logfile.write(message)

    def flush(self):
        self.stream.flush()
        self.logfile.flush()


# --------------------------------------------------------------------------- #
# Batch system: every scheduler command lives here
# --------------------------------------------------------------------------- #
class Scheduler:
    """Slurm by default. SALSA_SUBMIT_CMD / SALSA_QUEUE_CMD override the
    commands; --dry-run prints what would be submitted and submits nothing."""

    def __init__(self, dry_run=False, submit_cmd=None, queue_cmd=None):
        self.dry_run = dry_run
        self.submit_cmd = shlex.split(submit_cmd or os.environ.get("SALSA_SUBMIT_CMD", "sbatch"))
        self.queue_cmd = shlex.split(queue_cmd or os.environ.get("SALSA_QUEUE_CMD", "squeue"))
        self.would_submit = []
        self.submitted = []

    def submit(self, script, cwd):
        """Submit ``script`` from ``cwd``; return the job ID (None on dry run)."""
        cwd = Path(cwd)
        if not (cwd / script).is_file():
            raise PropagateError("submission script {} does not exist".format(cwd / script))
        command = self.submit_cmd + [str(script)]
        if self.dry_run:
            print("[dry-run] would run: {} (in {})".format(shlex.join(command), cwd))
            self.would_submit.append((str(cwd), str(script)))
            return None
        try:
            result = subprocess.run(command, cwd=str(cwd), capture_output=True, text=True)
        except FileNotFoundError:
            raise PropagateError("submission command '{}' not found; is this a Slurm login node? "
                                 "(set SALSA_SUBMIT_CMD to override)".format(self.submit_cmd[0]))
        if result.returncode != 0:
            raise PropagateError("'{}' failed in {} (exit {}): {}".format(
                shlex.join(command), cwd, result.returncode, result.stderr.strip()))
        match = re.search(r"Submitted batch job\s+(\d+)", result.stdout) or \
            re.search(r"^\s*(\d+)", result.stdout, re.M)
        if not match:
            raise PropagateError("could not read a job ID from '{}' output: {!r}".format(
                shlex.join(command), result.stdout))
        job_id = match.group(1)
        self.submitted.append((str(cwd), str(script), job_id))
        return job_id

    def is_queued(self, job_id):
        """True if the job is pending or running."""
        if job_id in (None, ""):
            return False
        command = self.queue_cmd + ["-h", "-j", str(job_id), "-o", "%i %T"]
        try:
            result = subprocess.run(command, capture_output=True, text=True)
        except FileNotFoundError:
            raise PropagateError("queue command '{}' not found (set SALSA_QUEUE_CMD to override)"
                                 .format(self.queue_cmd[0]))
        if result.returncode != 0:
            if "invalid job id" in result.stderr.lower():
                return False  # Slurm forgets finished jobs after MinJobAge
            raise PropagateError("'{}' failed (exit {}): {}".format(
                shlex.join(command), result.returncode, result.stderr.strip()))
        for line in result.stdout.splitlines():
            tokens = line.split()
            if tokens and tokens[0].split("_")[0] == str(job_id):
                state = tokens[1] if len(tokens) > 1 else ""
                return state not in ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT")
        return False


# --------------------------------------------------------------------------- #
# Project layout
# --------------------------------------------------------------------------- #
def default_salsa_dir():
    return Path(os.environ.get("SALSA_DIR") or Path(__file__).resolve().parent)


# The project-name rule of SALSA_WorkFlow_Manager.py and setup_project.sh.
PROJECT_NAME_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]{0,99}")


def resolve_project_dir(project, salsa_dir=None):
    """'name' -> $SALSA_DIR/Projects/name (like setup_project.sh and the
    workflow manager); anything containing '/' (or absolute, or starting with
    '~') is a path and used as is. A bare name must be a valid project name, so
    '.' and '..' are rejected (write './' or '../' to mean a path)."""
    if project.startswith("~") or "/" in project or os.sep in project:
        return Path(project).expanduser().resolve()
    if project in (".", "..") or not PROJECT_NAME_PATTERN.fullmatch(project):
        raise PropagateError(
            "invalid project name '{}': use letters, digits, '_', '-', '.' and '+' only, "
            "starting with a letter, digit or '_' (or give a path such as ./{})".format(
                project, project))
    return Path(salsa_dir or default_salsa_dir()) / "Projects" / project


class Context:
    """Paths and services shared by all rows of one run."""

    def __init__(self, project_dir, salsa_dir=None, scheduler=None):
        self.salsa_dir = Path(salsa_dir or default_salsa_dir())
        self.project_dir = Path(project_dir)
        self.inventory_path = self.project_dir / "inventory.csv"
        self.log_path = self.project_dir / "log"
        self.uspex_input_dir = self.project_dir / "USPEX" / "inputs"
        self.crystal_input_dir = self.project_dir / "CRYSTAL" / "inputs"
        self.potcar_dir = Path(os.environ.get("SALSA_POTCAR_DIR") or self.salsa_dir / POTCAR_DEFAULT_DIR)
        self.uspex_status_script = Path(os.environ.get("SALSA_USPEX_STATUS_SCRIPT")
                                        or self.salsa_dir / USPEX_STATUS_SCRIPT)
        self.crystal_status_script = Path(os.environ.get("SALSA_CRYSTAL_STATUS_SCRIPT")
                                          or self.salsa_dir / CRYSTAL_STATUS_SCRIPT)
        self.scheduler = scheduler or Scheduler()
        self.potcars_reported = False  # run() already printed which POTCARs are missing

    def missing_potcars(self, elements):
        return sorted(el for el in set(elements) if not (self.potcar_dir / "POTCAR_{}".format(el)).is_file())

    def child_env(self):
        """Environment for helper scripts: they find SALSA and use this Python."""
        env = dict(os.environ)
        env["SALSA_DIR"] = str(self.salsa_dir)
        env["SALSA_PYTHON"] = sys.executable
        return env

    def ensure_inputs(self):
        """Fill empty USPEX/CRYSTAL input folders from the repository defaults."""
        for target, default in ((self.uspex_input_dir, USPEX_DEFAULT_INPUT),
                                (self.crystal_input_dir, CRYSTAL_DEFAULT_INPUT)):
            if target.is_dir() and any(target.iterdir()):
                continue
            source = self.salsa_dir / default
            if not source.is_dir():
                raise PropagateError("{} is empty and the default inputs {} do not exist".format(
                    target, source))
            shutil.copytree(source, target, dirs_exist_ok=True)
            print("Copied default inputs {} -> {}".format(source, target))

    def crystal_steps(self):
        """{step number: input folder} from folders named Step<n>_<anything>."""
        steps = {}
        if not self.crystal_input_dir.is_dir():
            return steps
        for d in sorted(self.crystal_input_dir.iterdir()):
            if not d.is_dir():
                continue
            m = re.search(r"(\d+)$", d.name.split("_")[0])
            if m:
                steps[str(int(m.group(1)))] = d
        return dict(sorted(steps.items(), key=lambda kv: _step_sort_key(kv[0])))


def run_script(script, args, cwd, env):
    """Run a helper shell script through bash (works without the exec bit and
    with spaces in every path)."""
    script = Path(script)
    if not script.is_file():
        raise PropagateError("helper script {} does not exist".format(script))
    return subprocess.run(["bash", str(script)] + [str(a) for a in args], cwd=str(cwd),
                          env=env, capture_output=True, text=True)


# --------------------------------------------------------------------------- #
# USPEX output parsing
# --------------------------------------------------------------------------- #
def parse_uspex_status(output):
    """(status, info dict) from USPEX_status_check output for one directory."""
    status = None
    info = {}
    for line in output.splitlines():
        m = re.search(r'The status of the USPEX optimization in .* is "([^"]+)"', line)
        if m:
            status = m.group(1)
        m = re.search(r"at most (\S+) complete and requires at least (\S+) more", line)
        if m:
            info["USPEX_max_percent_done"], info["USPEX_min_jobs_remaining"] = m.groups()
        m = re.search(r"currenly on generation (\S+) and has had a streak of (\S+) previous", line)
        if m:
            info["USPEX_current_generation"], info["USPEX_generation_streak"] = m.groups()
    return status, info


def parse_best_individuals(path):
    """Rows of a USPEX BESTIndividuals file as dicts (ID is column 2, 'Origin'
    is column 3 and the composition is a bracketed, variable-width list)."""
    rows = []
    with open(path) as fh:
        for line in fh:
            tokens = line.replace("[", " [ ").replace("]", " ] ").split()
            if len(tokens) < 3 or not tokens[0].isdigit() or not tokens[1].isdigit():
                continue
            row = {"generation": int(tokens[0]), "ID": int(tokens[1]), "origin": tokens[2]}
            try:
                close = tokens.index("]")
                row["enthalpy"] = float(tokens[close + 1])
                row["fitness"] = float(tokens[close + 4])
            except (ValueError, IndexError):
                pass
            rows.append(row)
    if not rows:
        raise PropagateError("no individuals found in {}".format(path))
    return rows


def best_individual(rows):
    """Lowest fitness; among equal fitness the latest entry (USPEX's own
    'keptBest' copies carry the same values). Falls back to the last row."""
    scored = [r for r in rows if "fitness" in r and r["fitness"] == r["fitness"]]
    if not scored:
        return rows[-1]
    best = min(r["fitness"] for r in scored)
    return [r for r in scored if r["fitness"] == best][-1]


def extract_symmetrized_structure(symmetrized_cifs, struc_id):
    """Text of the 'data_findsym-STRUC-<id>' entry (exact ID match) as one CIF
    data block."""
    header = re.compile(r"^data_findsym-STRUC-(\d+)\s*$")
    saved, inside = [], False
    with open(symmetrized_cifs) as fh:
        for line in fh:
            m = header.match(line)
            if m:
                if inside:
                    break
                inside = int(m.group(1)) == int(struc_id)
            if inside:
                if line.strip().startswith("data_findsym-output"):
                    continue  # merge FINDSYM's second header into one data block
                saved.append(line)
    if not saved:
        raise PropagateError("structure STRUC-{} not found in {}".format(struc_id, symmetrized_cifs))
    if not any(l.strip().startswith("_cell_length_a") for l in saved):
        raise PropagateError("entry STRUC-{} in {} has no cell".format(struc_id, symmetrized_cifs))
    return "".join(saved)


def extract_gathered_poscar(gathered_poscars, struc_id):
    """POSCAR text of individual 'EA<id>' from USPEX's gatheredPOSCARS."""
    header = re.compile(r"^EA(\d+)\b")
    saved, inside = [], False
    with open(gathered_poscars) as fh:
        for line in fh:
            m = header.match(line)
            if m:
                if inside:
                    break
                inside = int(m.group(1)) == int(struc_id)
            if inside:
                saved.append(line)
    if not saved:
        raise PropagateError("individual EA{} not found in {}".format(struc_id, gathered_poscars))
    return "".join(saved)


def _cif_has_atoms(path):
    try:
        from ase.io import read
        return len(read(str(path))) > 0
    except Exception:  # noqa: BLE001 - any parse failure means "unusable"
        return False


def save_best_USPEX_structure(results_dir, output_name="best_symmetrized_structure.cif"):
    """Write the best USPEX structure to <results_dir>/<output_name>.

    The structure is the lowest-fitness individual in BESTIndividuals, taken
    from FINDSYM's symmetrized_structures.cif. When FINDSYM failed for that
    individual (USPEX then writes an entry without atoms) the relaxed, not
    symmetrized, structure from gatheredPOSCARS is written instead.

    Returns (path, structure ID, enthalpy or None)."""
    results_dir = Path(results_dir)
    best = best_individual(parse_best_individuals(results_dir / "BESTIndividuals"))
    out = results_dir / output_name
    try:
        text = extract_symmetrized_structure(results_dir / "symmetrized_structures.cif", best["ID"])
        out.write_text(text)
        usable = _cif_has_atoms(out)
        reason = "it has no readable atoms"
    except (PropagateError, OSError) as exc:
        usable, reason = False, str(exc)
    if not usable:
        gathered = results_dir / "gatheredPOSCARS"
        if not gathered.is_file():
            raise PropagateError("symmetrized structure STRUC-{} is unusable ({}) and {} does not "
                                 "exist".format(best["ID"], reason, gathered))
        import io
        from ase.io import read, write
        poscar = extract_gathered_poscar(gathered, best["ID"])
        atoms = read(io.StringIO(poscar), format="vasp")
        write(str(out), atoms, format="cif")
        print("Note: symmetrized structure STRUC-{} is unusable ({}); wrote the relaxed structure "
              "EA{} from gatheredPOSCARS instead (no symmetry).".format(best["ID"], reason, best["ID"]))
    return out, best["ID"], best.get("enthalpy")


def check_cif_composition(cif_path, composition):
    """Warn if the CIF's composition is not a multiple of the target one."""
    try:
        from ase.io import read
        atoms = read(str(cif_path))
    except Exception as exc:  # noqa: BLE001 - report, the CIF is checked by CRYSTAL setup too
        raise PropagateError("cannot read best structure {}: {}".format(cif_path, exc))
    if len(atoms) == 0:
        raise PropagateError("best structure {} contains no atoms".format(cif_path))
    if composition:
        counts = {}
        for s in atoms.get_chemical_symbols():
            counts[s] = counts.get(s, 0) + 1
        ratios = {counts.get(el, 0) / float(n) for el, n in composition.items() if n}
        if set(counts) != set(composition) or len(ratios) != 1:
            print("Warning: best structure {} has composition {} but the inventory row asks "
                  "for {}.".format(cif_path, counts, composition))


# --------------------------------------------------------------------------- #
# CRYSTAL status parsing
# --------------------------------------------------------------------------- #
def parse_crystal_status(output, input_name):
    """Status word for ``input_name`` from CRYSTAL_status_check.sh, which
    prints one '<file> <status>' line per input file."""
    entries = []
    for line in output.splitlines():
        tokens = line.strip().rsplit(None, 1)
        if len(tokens) == 2 and tokens[0].strip().endswith(".d12"):
            entries.append((os.path.basename(tokens[0].strip()), tokens[1]))
    for name, status in entries:
        if name == input_name:
            return status
    return entries[0][1] if len(entries) == 1 else None


# --------------------------------------------------------------------------- #
# One inventory row
# --------------------------------------------------------------------------- #
class InventoryRow:
    def __init__(self, pd_series, context):
        self.ctx = context
        self.problem = None  # message if this row failed or is stalled
        self.import_attributes_from_existing_row(pd_series)

    # ---- state I/O -------------------------------------------------------- #
    def import_attributes_from_existing_row(self, pd_series):
        for key, value in pd_series.items():
            value = "" if value is None else str(value)
            if value == "":
                continue
            if key in STEP_DICT_COLUMNS:
                value = step_dict_from_str(value)
            elif "dictionary" in key:
                value = str_to_dict(value)
            elif key in BOOLEAN_COLUMNS:
                value = _bool_from_str(value)
            elif key == "CRYSTAL_current_step":
                value = str(_convert_scalar(value))
            setattr(self, key, value)

    def export_row(self):
        """{column: string} for every attribute that is state."""
        self.row_last_updated = get_time()
        out = {}
        for key, value in vars(self).items():
            if key in ("ctx", "problem"):
                continue
            if isinstance(value, dict):
                value = step_dict_to_str(value) if key in STEP_DICT_COLUMNS else dict_to_str(value)
            elif value is None:
                value = ""
            out[key] = str(value)
        return out

    def get(self, name, default=None):
        return getattr(self, name, default)

    def fail(self, message, status=None, quiet=False):
        """Record why this row cannot go on; ``quiet`` when the reason was
        already printed once for all rows (the summary still lists the row)."""
        self.problem = message
        if status is not None:
            self.status = status
        if not quiet:
            print("{}: {}".format(self.get("calculation_name") or self.get("compound_name"), message))

    # ---- dispatch --------------------------------------------------------- #
    def generate_new_id(self, ID_list):
        self.compound_ID = ""
        while self.compound_ID in list(ID_list) + [""]:
            self.compound_ID = generate_unique_id()
        ID_list.append(self.compound_ID)

    def propagate(self, ID_list):
        if not self.get("compound_name"):
            self.fail("row has no compound_name; skipped", status="Stalled because compound_name missing")
            return
        if not self.get("compound_ID"):
            self.generate_new_id(ID_list)
        if not self.get("calculation_name"):
            self.calculation_name = "{}_{}".format(self.compound_name, self.compound_ID)
        status = self.get("status", "")

        if not self.get("source"):
            self.fail("cannot propagate without 'source' information",
                      status="Stalled because source undefined")
            return

        if status == "DONE":
            return
        if "CRYSTAL" in status:
            self.propagate_CRYSTAL()
        elif "USPEX" in status and self.get("USPEX_directory"):
            self.propagate_USPEX()
        elif status.startswith("Stalled") and not status.startswith("Stalled because POTCAR"):
            self.fail("stalled ({}); fix the cause and clear the status to retry".format(status))
        elif self.get("source") == "new_candidate_compound":
            # never set up, or set up failed because POTCARs were missing
            if self.setup_USPEX():
                self.propagate_USPEX()
        else:
            print("{}: source '{}' is not handled by propagate.py; skipped".format(
                self.calculation_name, self.source))

    # ---- USPEX ------------------------------------------------------------ #
    def setup_USPEX(self):
        composition = self.get("composition_dictionary")
        if not composition:
            self.fail("no composition_dictionary; cannot set up USPEX",
                      status="Stalled because composition missing")
            return False
        problem = composition_problem(composition)
        if problem:
            self.fail("composition_dictionary '{}' is invalid: {}".format(dict_to_str(composition), problem),
                      status="Stalled because composition invalid")
            return False
        missing = [el for el in composition if el in self.ctx.missing_potcars(composition)]
        if missing:
            self.USPEX_status = "Stalled"
            if self.ctx.potcars_reported:
                message = "waiting for POTCAR files (see the message above)"
            else:
                message = "cannot begin USPEX calculation: no POTCAR_{} in {} (see 3. USPEX_setup/" \
                          "POTCARs/README.md or set SALSA_POTCAR_DIR)".format(
                              ", POTCAR_".join(missing), self.ctx.potcar_dir)
            self.fail(message, quiet=self.ctx.potcars_reported,
                      status="Stalled because POTCAR missing ({})".format(" ".join(missing)))
            self.USPEX_status_update_timestamp = get_time()
            return False
        if not (self.ctx.uspex_input_dir / "INPUT.txt").is_file():
            self.fail("no INPUT.txt in {}".format(self.ctx.uspex_input_dir),
                      status="Stalled because USPEX inputs missing")
            return False

        uspex_dir = self.ctx.project_dir / "USPEX" / self.calculation_name
        if (uspex_dir / "results1").exists():
            self.fail("{} already contains USPEX results; refusing to overwrite".format(uspex_dir),
                      status="Stalled because USPEX directory not empty")
            return False
        shutil.copytree(self.ctx.uspex_input_dir, uspex_dir, dirs_exist_ok=True)
        self.USPEX_directory = str(uspex_dir)

        atom_types = " ".join(composition.keys())
        num_species = " ".join(str(v) for v in composition.values())
        for path in uspex_dir.rglob("*"):
            if not path.is_file():
                continue
            name = path.name
            replacements = {}
            if "INCAR" in name or name in ("submitJob_local.py", USPEX_SUBMISSION_SCRIPT):
                replacements["CALCULATION_NAME"] = self.calculation_name
            if name == "INPUT.txt":
                replacements["ATOM_TYPES"] = atom_types
                replacements["NUM_SPECIES"] = num_species
            if replacements:
                text = path.read_text()
                for old, new in replacements.items():
                    text = text.replace(old, new)
                path.write_text(text)

        specific = uspex_dir / "Specific"
        specific.mkdir(exist_ok=True)
        for el in composition:
            shutil.copy2(self.ctx.potcar_dir / "POTCAR_{}".format(el), specific / "POTCAR_{}".format(el))

        self.USPEX_status = "Waiting"
        self.status = "USPEX(Waiting)"
        self.USPEX_update_timestamp = get_file_timestamp(uspex_dir)
        self.USPEX_status_update_timestamp = get_time()
        print("USPEX calculation directory {} created at {}".format(uspex_dir, get_time()))
        return True

    def activate_USPEX_daemon(self):
        job_id = self.ctx.scheduler.submit(USPEX_SUBMISSION_SCRIPT, self.USPEX_directory)
        if job_id is None:  # dry run
            return False
        self.USPEX_SLURM_job_ID = job_id
        return True

    def propagate_USPEX(self):
        uspex_dir = Path(self.USPEX_directory)
        if not uspex_dir.is_dir():
            self.fail("USPEX directory {} does not exist".format(uspex_dir),
                      status="Stalled because USPEX directory missing")
            return
        result = run_script(self.ctx.uspex_status_script, ["."], uspex_dir, self.ctx.child_env())
        status, info = parse_uspex_status(result.stdout)
        if status is None:
            self.fail("could not read a status from {} (exit {}): {}".format(
                self.ctx.uspex_status_script, result.returncode,
                (result.stderr or result.stdout).strip()[-300:]),
                status="USPEX(UNKNOWN)")
            self.USPEX_status = "UNKNOWN"
            return
        previous = self.get("USPEX_status", "")
        job_id = self.get("USPEX_SLURM_job_ID", "")
        scheduler = self.ctx.scheduler

        if status == "Running" and not scheduler.is_queued(job_id):
            status = "Halted"

        if status == "Running":
            self.USPEX_status = "Running"
            for k, v in info.items():
                setattr(self, k, v)
        elif status == "DONE":
            self.USPEX_status = "DONE"
            self.USPEX_done = True
            self.USPEX_SLURM_job_ID = ""
            try:
                cif, struc_id, enthalpy = save_best_USPEX_structure(uspex_dir / "results1")
                check_cif_composition(cif, self.get("composition_dictionary"))
            except (PropagateError, OSError) as exc:
                self.USPEX_status = "Stalled"
                self.stalled_in_USPEX = True
                self.fail("USPEX finished but the best structure could not be saved: {}".format(exc),
                          status="Stalled because best USPEX structure unreadable")
                return
            self.USPEX_best_structure = str(cif)
            self.USPEX_best_structure_ID = struc_id
            if enthalpy is not None:
                self.USPEX_best_enthalpy = enthalpy
            print("USPEX calculation {} finished; best structure STRUC-{} saved to {}".format(
                self.calculation_name, struc_id, cif))
            self.USPEX_update_timestamp = get_file_timestamp(uspex_dir)
            self.USPEX_status_update_timestamp = get_time()
            self.setup_CRYSTAL(cif)
            if self.problem is None:
                self.propagate_CRYSTAL()
            return
        elif status in ("Waiting", "Halted"):
            if previous == "Submitted" and scheduler.is_queued(job_id):
                self.USPEX_status = "Submitted"  # queued; do not submit twice
            else:
                verb = "Resubmitted" if (status == "Halted" or job_id) else "Submitted"
                if self.activate_USPEX_daemon():
                    print("{} USPEX calculation {} with job id {} at {}.".format(
                        verb, self.calculation_name, self.USPEX_SLURM_job_ID, get_time()))
                    self.USPEX_status = "Submitted"
                    self.USPEX_started = True
                    self.new_USPEX_started = True
                else:
                    self.USPEX_status = status
                for k, v in info.items():
                    setattr(self, k, v)
        elif status == "Not_A_Calculation":
            self.USPEX_status = status
            self.fail("{} is not a USPEX calculation (no INPUT.txt)".format(uspex_dir))
        elif status in ("Multiple_Results", "Stalled"):
            self.USPEX_status = status
            self.USPEX_SLURM_job_ID = ""
            self.stalled_in_USPEX = True
            self.USPEX_max_percent_done = self.USPEX_min_jobs_remaining = "?"
            self.USPEX_current_generation = self.USPEX_generation_streak = "?"
            self.fail("USPEX calculation is {}".format(status))
        else:
            self.USPEX_status = "UNKNOWN"
            self.fail("unrecognized USPEX status '{}'".format(status))

        self.status = "USPEX({})".format(self.USPEX_status)
        self.USPEX_update_timestamp = get_file_timestamp(uspex_dir)
        self.USPEX_status_update_timestamp = get_time()

    # ---- CRYSTAL ---------------------------------------------------------- #
    def setup_CRYSTAL(self, reference_geom_path):
        steps = self.ctx.crystal_steps()
        if not steps:
            self.fail("no Step<n>_* folders in {}".format(self.ctx.crystal_input_dir),
                      status="Stalled because CRYSTAL inputs missing")
            return
        crystal_dir = self.ctx.project_dir / "CRYSTAL" / self.calculation_name
        crystal_dir.mkdir(parents=True, exist_ok=True)
        self.CRYSTAL_directory = str(crystal_dir)
        shutil.copy2(reference_geom_path, crystal_dir / "reference_geometry.cif")

        self.CRYSTAL_status_by_step = {}
        self.CRYSTAL_directory_by_step = {}
        for step, source in steps.items():
            step_dir = crystal_dir / source.name
            step_dir.mkdir(exist_ok=True)
            for template in sorted(source.glob("template_*")):
                shutil.copy2(template, step_dir / template.name)
            self.CRYSTAL_status_by_step[step] = "Not_Started"
            self.CRYSTAL_directory_by_step[step] = str(step_dir)
        first = next(iter(steps))
        self.CRYSTAL_current_step = first
        self.CRYSTAL_current_step_directory = self.CRYSTAL_directory_by_step[first]
        print("CRYSTAL calculation directory {} created at {}".format(crystal_dir, get_time()))
        self.setup_CRYSTAL_step()

    def setup_CRYSTAL_step(self):
        step = self.CRYSTAL_current_step
        script = self.ctx.crystal_input_dir / "instantiate_Step{}.sh".format(step)
        step_dir = Path(self.CRYSTAL_current_step_directory)
        # A retry after a failed setup: put back any template the step needs.
        source = self.ctx.crystal_steps().get(step)
        if source is not None and step_dir.is_dir():
            for template in sorted(source.glob("template_*")):
                if not (step_dir / template.name).exists():
                    shutil.copy2(template, step_dir / template.name)
        result = run_script(script, [self.calculation_name, step_dir], step_dir, self.ctx.child_env())
        if result.returncode == 0 and (step_dir / "{}.d12".format(self.calculation_name)).is_file():
            self.CRYSTAL_status_by_step[step] = "Waiting"
            self.stalled_in_CRYSTAL = False
            print("CRYSTAL Step {} of {} set up in {}".format(step, self.calculation_name, step_dir))
        else:
            self.CRYSTAL_status_by_step[step] = "Stalled"
            self.stalled_in_CRYSTAL = True
            self.fail("{} failed (exit {}): {}".format(
                script.name, result.returncode, (result.stderr or result.stdout).strip()[-500:]))
        self._update_crystal_status()

    def _update_crystal_status(self):
        self.CRYSTAL_status = self.format_CRYSTAL_status()
        self.status = "CRYSTAL({})".format(self.CRYSTAL_status)
        step_dir = self.get("CRYSTAL_current_step_directory")
        if step_dir and os.path.isdir(step_dir):
            self.CRYSTAL_update_timestamp = get_file_timestamp(step_dir)
        self.CRYSTAL_status_update_timestamp = get_time()

    def format_CRYSTAL_status(self):
        return "{}_{}".format(self.CRYSTAL_current_step,
                              self.CRYSTAL_status_by_step[self.CRYSTAL_current_step])

    def _step_needs_setup(self, step_dir):
        """True if a step folder has no CRYSTAL output and lacks the input deck
        or the job script, i.e. its setup failed or never ran."""
        step_dir = Path(step_dir)
        if not step_dir.is_dir() or (step_dir / "{}.out".format(self.calculation_name)).exists():
            return False
        has_deck = (step_dir / "{}.d12".format(self.calculation_name)).is_file()
        has_script = (step_dir / self._crystal_submission_script(step_dir)).is_file()
        return not (has_deck and has_script)

    def _crystal_submission_script(self, step_dir):
        named = "{}.slurm".format(self.calculation_name)
        return named if (step_dir / named).is_file() else "submission.slurm"

    def propagate_CRYSTAL_step(self):
        step = self.CRYSTAL_current_step
        step_dir = Path(self.CRYSTAL_current_step_directory)
        if not step_dir.is_dir():
            self.fail("CRYSTAL directory {} does not exist".format(step_dir),
                      status="Stalled because CRYSTAL directory missing")
            return
        initial = self.CRYSTAL_status_by_step.get(step, "")
        input_name = "{}.d12".format(self.calculation_name)

        checker = self.ctx.crystal_input_dir / "check_status_Step{}.sh".format(step)
        if not checker.is_file():
            checker = self.ctx.crystal_status_script
        result = run_script(checker, [input_name], step_dir, self.ctx.child_env())
        status = parse_crystal_status(result.stdout, input_name)
        if status is None:
            self.CRYSTAL_status_by_step[step] = "UNKNOWN"
            self._update_crystal_status()
            self.fail("could not read a status from {} (exit {}): {}".format(
                checker, result.returncode, (result.stderr or result.stdout).strip()[-300:]))
            return
        scheduler = self.ctx.scheduler
        job_id = self.get("CRYSTAL_SLURM_job_ID", "")

        if status == "Running" and not scheduler.is_queued(job_id):
            status = "Halted"  # output not finished but no job: it died

        if status in ("Running", "DONE"):
            self.CRYSTAL_status_by_step[step] = status
            if status == "DONE":
                self.CRYSTAL_SLURM_job_ID = ""
        elif status == "Waiting":
            if initial == "Submitted" and scheduler.is_queued(job_id):
                pass  # still queued
            else:
                script = self._crystal_submission_script(step_dir)
                new_id = scheduler.submit(script, step_dir)
                if new_id is not None:
                    self.CRYSTAL_SLURM_job_ID = new_id
                    self.CRYSTAL_status_by_step[step] = "Submitted"
                    self.CRYSTAL_started = True
                    self.new_CRYSTAL_started = True
                    print("Submitted Step {} of CRYSTAL calculation {} with job id {} at {}.".format(
                        step, self.calculation_name, new_id, get_time()))
                else:
                    self.CRYSTAL_status_by_step[step] = "Waiting"
        elif status in CRYSTAL_FAILED_STATES:
            self.CRYSTAL_status_by_step[step] = status
            self.CRYSTAL_SLURM_job_ID = ""
            self.stalled_in_CRYSTAL = True
            self.fail("CRYSTAL Step {} is {} (see {}; --reset-row {} sets CRYSTAL up afresh)".format(
                step, status, step_dir, self.compound_ID))
        else:
            self.CRYSTAL_status_by_step[step] = "UNKNOWN"
            self.fail("unrecognized CRYSTAL status '{}'".format(status))
        self._update_crystal_status()

    def propagate_CRYSTAL(self):
        by_step = self.get("CRYSTAL_status_by_step") or {}
        if not by_step or not self.get("CRYSTAL_current_step"):
            # No CRYSTAL state (e.g. the first setup failed, or it was cleared):
            # set CRYSTAL up again from the saved best USPEX structure.
            best = self.get("USPEX_best_structure")
            job_id = self.get("CRYSTAL_SLURM_job_ID", "")
            if job_id and self.ctx.scheduler.is_queued(job_id):
                self.fail("CRYSTAL state is missing in inventory.csv but job {} is still queued; "
                          "cancel it, then run again".format(job_id),
                          status="Stalled because CRYSTAL state missing")
                return
            if not best or not os.path.isfile(best):
                self.fail("CRYSTAL state is missing in inventory.csv and there is no best USPEX "
                          "structure to set it up from", status="Stalled because CRYSTAL state missing")
                return
            print("{}: no CRYSTAL state recorded; setting CRYSTAL up from {}".format(
                self.calculation_name, best))
            self.setup_CRYSTAL(best)
            if self.problem:
                return
            by_step = self.CRYSTAL_status_by_step
        for _ in range(2 * len(by_step) + 2):
            step = self.CRYSTAL_current_step
            state = by_step.get(step)
            if state == "DONE":
                later = [s for s in sorted(by_step, key=_step_sort_key)
                         if _step_sort_key(s) > _step_sort_key(step)]
                if later:
                    self.CRYSTAL_current_step = later[0]
                    self.CRYSTAL_current_step_directory = self.CRYSTAL_directory_by_step[later[0]]
                    self.setup_CRYSTAL_step()
                    if self.problem:
                        return
                    continue
                if all(v == "DONE" for v in by_step.values()):
                    self.CRYSTAL_status = "DONE"
                    self.CRYSTAL_done = True
                    self.status = "DONE"
                    self.CRYSTAL_status_update_timestamp = get_time()
                    print("{}: all CRYSTAL steps finished.".format(self.calculation_name))
                else:
                    self.fail("last CRYSTAL step finished but earlier steps did not: {}".format(by_step),
                              status="Stalled because CRYSTAL steps incomplete")
                return
            if state == "Not_Started" or self._step_needs_setup(self.CRYSTAL_current_step_directory):
                if state != "Not_Started":
                    print("{}: CRYSTAL Step {} has no input deck or job script; setting it up again"
                          .format(self.calculation_name, step))
                self.setup_CRYSTAL_step()
                if self.problem:
                    return
            step_dir = self.get("CRYSTAL_current_step_directory")
            unchanged = (step_dir and os.path.isdir(step_dir)
                         and self.get("CRYSTAL_update_timestamp") == get_file_timestamp(step_dir))
            if self.get("stalled_in_CRYSTAL", False) and unchanged:
                self.CRYSTAL_status_update_timestamp = get_time()
                self.fail("CRYSTAL Step {} is stalled ({}) and nothing changed in {}; fix the cause "
                          "and run again, or set CRYSTAL up afresh with --reset-row {}".format(
                              step, by_step.get(step), step_dir, self.compound_ID))
                return
            self.stalled_in_CRYSTAL = False
            self.propagate_CRYSTAL_step()
            if self.problem or by_step.get(self.CRYSTAL_current_step) != "DONE":
                return


# --------------------------------------------------------------------------- #
# Inventory
# --------------------------------------------------------------------------- #
def read_inventory(path):
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    for old, new in LEGACY_COLUMN_NAMES.items():
        if old in df.columns:
            if new not in df.columns:
                df[new] = df[old]
            else:
                df[new] = df[new].where(df[new] != "", df[old])
            df = df.drop(columns=[old])
    for col in STATE_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df


def write_inventory(df, path):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".inventory.", suffix=".csv", dir=str(path.parent))
    os.close(fd)
    try:
        df.to_csv(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def is_template_example_row(series):
    for example in TEMPLATE_EXAMPLE_ROWS:
        if all(str(series.get(k, "")) == v for k, v in example.items()) \
                and not str(series.get("USPEX_directory", "")):
            return True
    return False


def is_blank_row(series):
    return not any(str(v).strip() for k, v in series.items() if k != "index")


CRYSTAL_STATE_COLUMNS = [c for c in STATE_COLUMNS if c.startswith("CRYSTAL_")] + [
    "new_CRYSTAL_started", "stalled_in_CRYSTAL"]


def find_rows(df, key):
    """Indexes of the rows whose compound_ID or calculation_name is ``key``."""
    return [idx for idx in df.index
            if key and key in (df.at[idx, "compound_ID"], df.at[idx, "calculation_name"])]


def reset_crystal_state(df, idx, scheduler):
    """Clear one row's CRYSTAL state so the next pass sets CRYSTAL up again
    from the row's best USPEX structure. The old CRYSTAL folder is renamed,
    never deleted. Returns a message; raises PropagateError if the row cannot
    be reset."""
    name = df.at[idx, "calculation_name"] or df.at[idx, "compound_name"]
    uspex_done = _bool_from_str(df.at[idx, "USPEX_done"]) or df.at[idx, "USPEX_status"] == "DONE"
    if not (uspex_done and df.at[idx, "USPEX_directory"]):
        raise PropagateError("{} has no finished USPEX run; there is no CRYSTAL state to reset".format(name))
    job_id = df.at[idx, "CRYSTAL_SLURM_job_ID"]
    if job_id and scheduler.is_queued(job_id):
        raise PropagateError("{}: CRYSTAL job {} is still queued or running; cancel it (scancel {}) "
                             "before resetting".format(name, job_id, job_id))
    moved = ""
    crystal_dir = df.at[idx, "CRYSTAL_directory"]
    if crystal_dir and os.path.isdir(crystal_dir):
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = "{}.before-reset-{}".format(crystal_dir.rstrip("/"), stamp)
        n = 1
        while os.path.exists(target):
            n += 1
            target = "{}.before-reset-{}-{}".format(crystal_dir.rstrip("/"), stamp, n)
        os.rename(crystal_dir, target)
        moved = "; the old CRYSTAL folder is now {}".format(target)
    for col in CRYSTAL_STATE_COLUMNS:
        df.at[idx, col] = ""
    df.at[idx, "USPEX_status"] = "DONE"
    df.at[idx, "status"] = "USPEX(DONE)"
    df.at[idx, "row_last_updated"] = get_time()
    return "{}: CRYSTAL state cleared; CRYSTAL will be set up again from the best USPEX " \
           "structure{}".format(name, moved)


def report_missing_potcars(df, rows, ctx):
    """Print one message naming every POTCAR the new rows need but that does
    not exist (instead of one message per row). Returns the missing elements."""
    needed = {}
    for idx in rows:
        if not starts_new_uspex(df.loc[idx]):
            continue
        try:
            composition = str_to_dict(df.at[idx, "composition_dictionary"])
        except ValueError:
            continue
        if not composition or composition_problem(composition):
            continue
        for el in composition:
            needed.setdefault(el, 0)
            needed[el] += 1
    missing = ctx.missing_potcars(needed)
    if missing:
        n_rows = sum(1 for idx in rows if starts_new_uspex(df.loc[idx])
                     and set(missing) & set(_elements_of(df.at[idx, "composition_dictionary"])))
        print("POTCAR files are missing for {} element(s): {}.\n"
              "  Looked in {} (set SALSA_POTCAR_DIR to use another folder).\n"
              "  {} new candidate row(s) need them and will wait (status \"Stalled because POTCAR "
              "missing\").\n"
              "  Create them from your licensed VASP potentials with\n"
              "    \"3. USPEX_setup/USPEX_scripts/compile_POTCARs_locally.sh\" /path/to/potpaw_PBE\n"
              "  (see 3. USPEX_setup/POTCARs/README.md), then run propagate.py again.".format(
                  len(missing), " ".join(missing), ctx.potcar_dir, n_rows))
        ctx.potcars_reported = True
    return missing


def _elements_of(composition_text):
    try:
        return list(str_to_dict(composition_text))
    except ValueError:
        return []


def starts_new_uspex(series):
    """True if processing this row would set up and submit a new USPEX search
    (the same decision InventoryRow.propagate makes)."""
    status = str(series.get("status", ""))
    if series.get("source") != "new_candidate_compound" or not series.get("compound_name"):
        return False
    if status == "DONE" or "CRYSTAL" in status:
        return False
    if "USPEX" in status and series.get("USPEX_directory"):
        return False
    return not (status.startswith("Stalled") and not status.startswith("Stalled because POTCAR"))


def parse_limit(text):
    """--limit value: a non-negative integer, or 'all' (None: no limit)."""
    if str(text).strip().lower() in ("all", "none", "unlimited"):
        return None
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a number or 'all', got '{}'".format(text))
    if value < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return value


LOCK_NAME = ".propagate.lock"


def acquire_lock(project_dir):
    """Exclusive lock so two overlapping runs (e.g. from cron) cannot submit
    the same job twice. Released when the process exits."""
    handle = open(Path(project_dir) / LOCK_NAME, "w")
    try:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:  # not POSIX; run unlocked
        pass
    except OSError:
        handle.close()
        return None
    return handle


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def build_parser():
    parser = argparse.ArgumentParser(
        description="Advance every row of a SALSA project's inventory through USPEX and CRYSTAL.")
    parser.add_argument("-d", "--project_directory", required=True,
                        help="Project name (resolved as $SALSA_DIR/Projects/<name>) or a path")
    parser.add_argument("--dry-run", action="store_true",
                        help="Set everything up but submit nothing; print what would be submitted")
    parser.add_argument("--limit", metavar="N", type=parse_limit, default=DEFAULT_NEW_SEARCH_LIMIT,
                        help="Start at most N new USPEX searches in this run (default {}; 'all' "
                             "for no limit, 0 to only advance rows already started). Rows over "
                             "the limit are left for the next run".format(DEFAULT_NEW_SEARCH_LIMIT))
    parser.add_argument("--rows", metavar="ID", action="append", default=[],
                        help="Process only these rows, given by compound_ID, calculation_name or "
                             "compound_name. Repeat or separate with commas")
    parser.add_argument("--champions-only", action="store_true",
                        help="Process only rows with a non-empty champion_compound column (mark the "
                             "rows you want by putting any value there)")
    parser.add_argument("--reset-row", metavar="ID", action="append", default=[],
                        help="Clear the CRYSTAL state of the row with this compound_ID (or "
                             "calculation_name) and set CRYSTAL up again from its best USPEX "
                             "structure; the old CRYSTAL folder is renamed, not deleted. Repeat "
                             "or separate IDs with commas")
    parser.add_argument("--allow-example-rows", action="store_true",
                        help="Also process the example rows shipped in the v1.0.0 template "
                             "inventory (Ag4Br2S 'xta0x' and Ag)")
    return parser


def run(args):
    salsa_dir = default_salsa_dir()
    try:
        project_dir = resolve_project_dir(args.project_directory, salsa_dir)
    except PropagateError as exc:
        print("ERROR: {}".format(exc), file=sys.stderr)
        return EXIT_USAGE
    if not project_dir.is_dir():
        print("ERROR: project directory {} does not exist (create it with "
              "SALSA_WorkFlow_Manager.py or setup_project.sh).".format(project_dir), file=sys.stderr)
        return EXIT_USAGE
    ctx = Context(project_dir, salsa_dir, Scheduler(dry_run=args.dry_run))
    if not ctx.inventory_path.is_file():
        print("ERROR: no inventory.csv in {}".format(project_dir), file=sys.stderr)
        return EXIT_USAGE

    lock = acquire_lock(project_dir)
    if lock is None:
        print("ERROR: another propagate.py is already running for {} (lock file {}).".format(
            project_dir, project_dir / LOCK_NAME), file=sys.stderr)
        return EXIT_FAILED

    df = read_inventory(ctx.inventory_path)
    reset_keys = [k.strip() for value in args.reset_row for k in value.split(",") if k.strip()]
    for key in reset_keys:
        matches = find_rows(df, key)
        if len(matches) != 1:
            print("ERROR: --reset-row {}: {} rows have this compound_ID or calculation_name".format(
                key, len(matches) or "no"), file=sys.stderr)
            return EXIT_USAGE
        try:
            print(reset_crystal_state(df, matches[0], ctx.scheduler))
        except (PropagateError, OSError) as exc:
            print("ERROR: --reset-row {}: {}".format(key, exc), file=sys.stderr)
            return EXIT_USAGE
        write_inventory(df, ctx.inventory_path)
    selected = None
    wanted = [k.strip() for value in args.rows for k in value.split(",") if k.strip()]
    if wanted:
        selected = set()
        for key in wanted:
            matches = [idx for idx in df.index if key in (df.at[idx, "compound_ID"],
                       df.at[idx, "calculation_name"], df.at[idx, "compound_name"])]
            if not matches:
                print("ERROR: --rows {}: no row has this compound_ID, calculation_name or "
                      "compound_name".format(key), file=sys.stderr)
                return EXIT_USAGE
            selected.update(matches)
    rows_to_run, skipped_examples = [], []
    for idx, series in df.iterrows():
        if is_blank_row(series):
            continue
        if selected is not None and idx not in selected:
            continue
        if args.champions_only and not str(series.get("champion_compound", "")).strip():
            continue
        if is_template_example_row(series) and not args.allow_example_rows:
            skipped_examples.append(series.get("compound_name"))
            continue
        rows_to_run.append(idx)
    if skipped_examples:
        print("Skipping {} example row(s) from the template inventory ({}); pass "
              "--allow-example-rows to run them.".format(len(skipped_examples),
                                                        ", ".join(skipped_examples)))
    if not rows_to_run and (selected is not None or args.champions_only):
        print("Nothing to do: no row of {} matches --rows / --champions-only.".format(ctx.inventory_path))
        return EXIT_NOTHING_TO_DO
    if not rows_to_run:
        print("Nothing to do: {} has no candidate rows{}. Run stages 1-2 (or add rows) first."
              .format(ctx.inventory_path, " other than the template examples" if skipped_examples else ""))
        return EXIT_NOTHING_TO_DO

    try:
        ctx.ensure_inputs()
    except PropagateError as exc:
        print("ERROR: {}".format(exc), file=sys.stderr)
        return EXIT_USAGE

    report_missing_potcars(df, rows_to_run, ctx)
    extant_ids = [i for i in df["compound_ID"].tolist() if i]
    problems = []
    started, deferred = 0, 0
    for idx in rows_to_run:
        new_search = starts_new_uspex(df.loc[idx])
        if new_search and args.limit is not None and started >= args.limit:
            deferred += 1
            continue
        try:
            row = InventoryRow(df.loc[idx], ctx)
        except (ValueError, SyntaxError, TypeError) as exc:
            # One malformed row must not stop the others.
            name = df.at[idx, "compound_name"] or "row {}".format(idx + 1)
            message = "cannot read this inventory row: {}".format(exc)
            print("{}: {}".format(name, message))
            df.at[idx, "status"] = "Stalled because inventory row unreadable"
            df.at[idx, "row_last_updated"] = get_time()
            write_inventory(df, ctx.inventory_path)
            problems.append((name, message))
            continue
        try:
            row.propagate(extant_ids)
        except (PropagateError, OSError, ValueError, subprocess.SubprocessError) as exc:
            row.fail("error: {}".format(exc))
        for key, value in row.export_row().items():
            if key not in df.columns:
                df[key] = ""
            df.at[idx, key] = value
        write_inventory(df, ctx.inventory_path)
        if new_search and row.get("USPEX_directory"):
            started += 1
        if row.problem:
            problems.append((row.get("calculation_name") or row.get("compound_name"), row.problem))

    sched = ctx.scheduler
    if deferred:
        print("Started {} new USPEX search(es), the limit for this run; {} more candidate row(s) "
              "wait for the next run (raise it with --limit N, or --limit all).".format(
                  started, deferred))
    print("Processed {} row(s); submitted {} job(s){}.".format(
        len(rows_to_run) - deferred, len(sched.submitted),
        "; dry run, {} job(s) would have been submitted".format(len(sched.would_submit))
        if args.dry_run else ""))
    if problems:
        print("{} row(s) need attention:".format(len(problems)))
        by_message = {}
        for name, message in problems:
            by_message.setdefault(message, []).append(name)
        for message, names in by_message.items():
            if len(names) <= 3:
                for name in names:
                    print("  {}: {}".format(name, message))
            else:
                print("  {} rows ({}, ...): {}".format(len(names), ", ".join(names[:3]), message))
        return EXIT_FAILED
    return EXIT_OK


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        project_dir = resolve_project_dir(args.project_directory)
    except PropagateError:
        project_dir = None  # run() reports it
    logfile = None
    saved = sys.stdout, sys.stderr
    if project_dir is not None and project_dir.is_dir():
        logfile = open(project_dir / "log", "a")
        logfile.write("\n=== propagate.py {}{} ===\n".format(get_time(), " (dry run)" if args.dry_run else ""))
        sys.stdout, sys.stderr = Tee(saved[0], logfile), Tee(saved[1], logfile)
    try:
        return run(args)
    finally:
        sys.stdout, sys.stderr = saved
        if logfile:
            logfile.close()


if __name__ == "__main__":
    sys.exit(main())
