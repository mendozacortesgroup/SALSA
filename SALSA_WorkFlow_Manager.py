#!/usr/bin/env python3
"""
SALSA Workflow Manager

Interactive entry point for the SALSA workflow. It creates a project under
$SALSA_DIR/Projects/, then runs the steps you select:

  Stage 1  1. Substitution/   ionic substitution table from ICSD compositions
  Stage 2  2. Approximation/  interpolated candidate compounds -> inventory.csv
  Stages 3-4  propagate.py    USPEX / CRYSTAL setup and Slurm submission

Answers can be piped in, one per line. The exit status is 0 only if every
selected step succeeded; it is 1 if a step failed and 2 if input ran out
before all questions were answered.
"""

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime

REPO_DIR = os.path.dirname(os.path.abspath(__file__))

SUBSTITUTION_SCRIPTS = [
    "generate_substitutions_textual.py",
    "icsd_parser.py",
    "Semiconductors_Workflow.py",
]
APPROXIMATION_SCRIPTS = ["GenerateCandidateCompoundInventory.py"]

# Every project has exactly this layout, whether it was created by this
# script or by setup_project.sh (which calls create_project_layout below).
PROJECT_SUBDIRS = [
    "substitution_result",
    "Approximation_result",
    os.path.join("USPEX", "inputs"),
    os.path.join("CRYSTAL", "inputs"),
]

# propagate.py starts at most this many new USPEX searches per run unless told
# otherwise; the manager asks before passing a larger number.
DEFAULT_NEW_SEARCH_LIMIT = 20

STEP_TIMEOUT_S = 3600
PROPAGATE_TIMEOUT_S = 7200
# How propagate.py reports submissions: its closing summary line, or failing
# that the raw sbatch output. The manager itself never submits anything.
PROPAGATE_SUMMARY_PATTERN = re.compile(r"^Processed \d+ row\(s\); submitted (\d+) job\(s\).*$", re.M)
SLURM_SUBMIT_PATTERN = re.compile(r"Submitted batch job \d+")
# Exit statuses documented by propagate.py; any non-zero status is a failure.
PROPAGATE_EXIT_MEANINGS = {
    1: "a row failed or is stalled",
    2: "bad arguments or project layout",
    3: "nothing to do: the inventory is empty",
}

EXIT_OK = 0
EXIT_STEP_FAILED = 1
EXIT_INPUT_CLOSED = 2
EXIT_INTERRUPTED = 130
EXIT_PROJECT_EXISTS = 2  # --new-project only; the status setup_project.sh has always used

TIMESTAMP_FORMAT = "%H:%M:%S %Y-%m-%d"


class InputClosed(Exception):
    """Standard input ended before the manager got an answer."""


def get_timestamp():
    return datetime.now().strftime(TIMESTAMP_FORMAT)


def resolve_salsa_dir():
    """Return the SALSA checkout to use: $SALSA_DIR, else this script's directory."""
    salsa_dir = os.getenv("SALSA_DIR")
    if not salsa_dir:
        salsa_dir = REPO_DIR
        print(f"Note: SALSA_DIR is not set; using {salsa_dir}")
    salsa_dir = os.path.abspath(salsa_dir)
    template = os.path.join(salsa_dir, "data", "template_inventory.csv")
    if not os.path.isfile(template):
        raise SystemExit(f"Error: SALSA_DIR={salsa_dir} does not look like a SALSA checkout "
                         f"({template} is missing).")
    return salsa_dir


def read_template_header(salsa_dir):
    """Header line of data/template_inventory.csv (any data rows are ignored)."""
    path = os.path.join(salsa_dir, "data", "template_inventory.csv")
    with open(path, "r", encoding="utf-8-sig") as f:
        header = f.readline().strip()
    if not header:
        raise ValueError(f"{path} has no header line")
    return header + "\n"


def create_project_layout(salsa_dir, project_dir, uspex_input_dir=None):
    """Create (or complete) a project directory. Existing files are never overwritten.

    Layout:
        log                       project log (banner + timestamps)
        inventory.csv             header only; Stage 2 replaces it with the candidates
        template_inventory.csv    header only; defines the inventory columns
        substitution_result/      Stage 1 outputs
        Approximation_result/     Stage 2 outputs
        USPEX/inputs/             USPEX template (copied from uspex_input_dir if given)
        CRYSTAL/inputs/           CRYSTAL template
    Returns the path of the log file.
    """
    project_name = os.path.basename(os.path.normpath(project_dir))
    os.makedirs(project_dir, exist_ok=True)

    log_file = os.path.join(project_dir, "log")
    if not os.path.exists(log_file):
        with open(log_file, "w") as f:
            f.write(f"SALSA project log for {project_name}\n")
            banner_file = os.path.join(salsa_dir, "banner.txt")
            if os.path.exists(banner_file):
                with open(banner_file, "r") as banner:
                    f.write(banner.read())
            f.write(f"Project set up at {get_timestamp()}\n")

    header = read_template_header(salsa_dir)
    for name in ("inventory.csv", "template_inventory.csv"):
        path = os.path.join(project_dir, name)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(header)

    for sub in PROJECT_SUBDIRS:
        os.makedirs(os.path.join(project_dir, sub), exist_ok=True)

    if uspex_input_dir:
        if not os.path.isdir(uspex_input_dir):
            raise FileNotFoundError(f"USPEX input directory not found: {uspex_input_dir}")
        shutil.copytree(uspex_input_dir, os.path.join(project_dir, "USPEX", "inputs"),
                        dirs_exist_ok=True)
        message = f"Copied USPEX input template from {os.path.abspath(uspex_input_dir)}"
    else:
        message = "Created empty USPEX and CRYSTAL input template directories"

    with open(log_file, "a") as f:
        f.write(f"[{get_timestamp()}] Project layout ready: inventory.csv, template_inventory.csv, "
                f"{', '.join(PROJECT_SUBDIRS)}\n")
        f.write(f"[{get_timestamp()}] {message}\n")
    return log_file


# A project name is one folder name inside Projects/: no path separators, no
# "." or "..", nothing a shell would treat specially. setup_project.sh and
# propagate.py apply the same rule.
PROJECT_NAME_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]{0,99}")
PROJECT_NAME_RULE = ("letters, digits, '_', '-', '.' and '+' only, starting with a letter, "
                     "digit or '_', at most 100 characters")


def project_name_error(name):
    """None if ``name`` is a valid project name, otherwise the reason it is not."""
    if not name:
        return "the name is empty"
    if name in (".", ".."):
        return f"'{name}' is not a project name"
    if "/" in name or "\\" in name or os.sep in name:
        return "a project name is a single folder name, without '/' or '\\'"
    if not PROJECT_NAME_PATTERN.fullmatch(name):
        return f"use {PROJECT_NAME_RULE}"
    return None


class UnsafeDeletion(ValueError):
    """Refused to delete a directory that is not a project inside Projects/."""


def remove_project_dir(projects_dir, project_dir):
    """Delete ``project_dir``, but only if it is a real directory directly inside
    ``projects_dir`` (after resolving symbolic links) with a valid project name.
    Raises UnsafeDeletion otherwise and deletes nothing."""
    name = os.path.basename(project_dir)
    reason = project_name_error(name)
    if reason:
        raise UnsafeDeletion(f"refusing to delete {project_dir}: {reason}")
    if os.path.islink(project_dir):
        raise UnsafeDeletion(f"refusing to delete {project_dir}: it is a symbolic link")
    if not os.path.isdir(project_dir):
        raise UnsafeDeletion(f"refusing to delete {project_dir}: not a directory")
    real_projects = os.path.realpath(projects_dir)
    real_target = os.path.realpath(project_dir)
    if real_target == real_projects or os.path.dirname(real_target) != real_projects:
        raise UnsafeDeletion(f"refusing to delete {project_dir}: it is not a folder directly "
                             f"inside {real_projects}")
    shutil.rmtree(real_target)


# A row whose any of these columns is filled has been worked on by propagate.py.
TRACKING_COLUMNS = ("compound_ID", "calculation_name", "status", "USPEX_directory",
                    "USPEX_SLURM_job_ID", "CRYSTAL_directory", "CRYSTAL_SLURM_job_ID")


def read_csv_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def write_csv_atomically(path, fields, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (row.get(k) or "") for k in fields})
    os.replace(tmp, path)


def backup_inventory(project_dir):
    """Copy inventory.csv to inventory_backups/inventory_<date>-<time>.csv
    (every generation is kept). Returns the backup path."""
    backup_dir = os.path.join(project_dir, "inventory_backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = os.path.join(backup_dir, f"inventory_{stamp}.csv")
    n = 1
    while os.path.exists(backup):
        n += 1
        backup = os.path.join(backup_dir, f"inventory_{stamp}_{n}.csv")
    shutil.copy2(os.path.join(project_dir, "inventory.csv"), backup)
    return backup


def merge_candidates(inventory_file, candidate_file):
    """New Stage 2 candidates plus the state of rows already started.

    A candidate whose compound_name matches a started row of the old
    inventory gets that row's values in every column the candidate leaves
    empty (job IDs, directories, status, ...). Started rows that are no longer
    candidates are kept at the end, so their jobs stay tracked. Returns
    (fields, rows, n_rows, carried, kept), or fields=None when no old row was
    started (the candidates then replace the inventory unchanged)."""
    old_fields, old_rows = read_csv_rows(inventory_file)
    started = [r for r in old_rows if any((r.get(c) or "").strip() for c in TRACKING_COLUMNS)]
    if not started:
        return None, None, 0, 0, 0
    new_fields, new_rows = read_csv_rows(candidate_file)
    fields = new_fields + [c for c in old_fields if c not in new_fields]
    by_name = {}
    for r in started:
        by_name.setdefault(r.get("compound_name", ""), r)
    used, carried = set(), 0
    for row in new_rows:
        old = by_name.get(row.get("compound_name", ""))
        if old is None or id(old) in used:
            continue
        used.add(id(old))
        carried += 1
        for col in old_fields:
            if not (row.get(col) or "").strip() and (old.get(col) or "").strip():
                row[col] = old[col]
    leftovers = [r for r in started if id(r) not in used]
    rows = new_rows + leftovers
    return fields, rows, len(rows), carried, len(leftovers)


def find_shipped_substitution_tables(dataset_path):
    """Precomputed substitution tables shipped inside a dataset directory."""
    if not dataset_path or not os.path.isdir(dataset_path):
        return []
    return sorted(os.path.join(dataset_path, name) for name in os.listdir(dataset_path)
                  if name.startswith("substitutions_textual") and name.endswith(".txt"))


class SALSAWorkflowManager:
    def __init__(self, salsa_dir=None):
        self.salsa_dir = salsa_dir or resolve_salsa_dir()

        self.project_name = ""
        self.project_dir = ""
        self.dataset_path = ""
        self.selected_dataset = ""
        self.log_file = None

        # Directory paths
        self.substitution_dir = os.path.join(self.salsa_dir, "1. Substitution")
        self.approximation_dir = os.path.join(self.salsa_dir, "2. Approximation")
        self.uspex_setup_dir = os.path.join(self.salsa_dir, "3. USPEX_setup")
        self.crystal_setup_dir = os.path.join(self.salsa_dir, "4. CRYSTAL_setup")
        self.projects_dir = os.path.join(self.salsa_dir, "Projects")
        self.datasets_dir = os.path.join(self.salsa_dir, "original_datasets")
        self.data_dir = os.path.join(self.salsa_dir, "data")

        # Workflow flags
        self.run_substitution = False
        self.run_approximation = False
        self.run_propagate = False
        self.substitution_start_script = 0
        self.substitutions_override = None
        self._is_partial_overwrite = False

        # (step label, status, detail); status is "ok", "failed" or "not run"
        self.results = []
        self.propagate_report = None  # submission report from propagate.py output

    # ------------------------------------------------------------------ io
    def ask(self, prompt):
        """input() that turns end-of-input into InputClosed."""
        try:
            return input(prompt)
        except EOFError:
            print()
            raise InputClosed(prompt.strip())

    def log_message(self, message, print_to_console=True):
        """Log message to project log file and optionally print to console"""
        log_entry = f"[{get_timestamp()}] {message}"
        if print_to_console:
            print(log_entry)
        if self.log_file:
            with open(self.log_file, 'a') as f:
                f.write(log_entry + "\n")

    def record(self, step, status, detail=""):
        self.results.append((step, status, detail))
        self.log_message(f"{step}: {status}" + (f" ({detail})" if detail else ""), print_to_console=False)

    def run_command(self, cmd, cwd, timeout, log_output=True):
        """Run cmd, echoing its combined output to the console (and the project log).

        Returns (returncode, output); returncode is None if the command timed out.
        """
        env = os.environ.copy()
        env["SALSA_DIR"] = self.salsa_dir
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("MPLBACKEND", "Agg")
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        timed_out = threading.Event()

        def _kill():
            timed_out.set()
            proc.kill()

        timer = threading.Timer(timeout, _kill)
        timer.start()
        lines = []
        log = open(self.log_file, "a") if (self.log_file and log_output) else None
        try:
            for line in proc.stdout:
                sys.stdout.write(line)
                lines.append(line)
                if log:
                    log.write(line)
            proc.wait()
        finally:
            timer.cancel()
            if log:
                log.close()
        return (None if timed_out.is_set() else proc.returncode), "".join(lines)

    def run_script(self, script_path, args, timeout=STEP_TIMEOUT_S):
        """Run one Python stage script. Returns (ok, detail, output)."""
        name = os.path.basename(script_path)
        if not os.path.isfile(script_path):
            return False, f"{name} not found at {script_path}", ""
        self.log_message(f"Running {name}")
        try:
            rc, output = self.run_command([sys.executable, script_path, *args],
                                          cwd=self.project_dir, timeout=timeout)
        except OSError as e:
            return False, f"could not start {name}: {e}", ""
        if rc is None:
            return False, f"{name} timed out after {timeout} s", output
        if rc != 0:
            return False, f"{name} exited with status {rc}", output
        return True, "", output

    # ------------------------------------------------------------- prompts
    def prompt_project_name(self):
        """Prompt user for project name and validate it"""
        while True:
            self.project_name = self.ask("Enter project name: ").strip()

            if not self.project_name:
                print("Project name cannot be empty. Please try again.")
                continue

            reason = project_name_error(self.project_name)
            if reason:
                print(f"Invalid project name '{self.project_name}': {reason}. Please try again.")
                continue

            self.project_dir = os.path.join(self.projects_dir, self.project_name)

            if os.path.exists(self.project_dir):
                choice = self.handle_existing_project()
                if choice == "retry":
                    continue
                elif choice == "full_overwrite":
                    try:
                        remove_project_dir(self.projects_dir, self.project_dir)
                    except UnsafeDeletion as e:
                        print(f"Error: {e}. Nothing was deleted; choose another name.")
                        continue
                    self._is_partial_overwrite = False
                    break
                elif choice == "partial_overwrite":
                    self._is_partial_overwrite = True
                    break
                elif choice == "cancel":
                    print("Project setup canceled.")
                    return False
            else:
                self._is_partial_overwrite = False
                break

        print(f"Project name set to: {self.project_name}")
        return True

    def handle_existing_project(self):
        """Handle existing project with multiple options"""
        print(f"\nProject '{self.project_name}' already exists.")
        print("Choose an option:")
        print("1. Full overwrite (delete everything and start fresh)")
        print("2. Partial overwrite (keep some results, re-run selected steps)")
        print("3. Choose different project name")
        print("4. Cancel")

        while True:
            choice = self.ask("Enter your choice (1-4): ").strip()

            if choice == "1":
                confirm = self.ask(f"This will DELETE ALL data in '{self.project_name}'. "
                                   "Are you sure? (y/N): ").strip().lower()
                if confirm in ('y', 'yes'):
                    return "full_overwrite"
                continue
            elif choice == "2":
                return "partial_overwrite"
            elif choice == "3":
                return "retry"
            elif choice == "4":
                return "cancel"
            else:
                print("Please enter 1, 2, 3, or 4")

    def handle_partial_overwrite(self):
        """Handle partial overwrite by selecting which steps to re-run"""
        print(f"\nPartial overwrite for project '{self.project_name}'")

        # Projects made by older versions may lack parts of the layout.
        self.log_file = create_project_layout(self.salsa_dir, self.project_dir)
        self._is_partial_overwrite = True

        print("Select which step to start from:")
        print("1. Substitution step (re-run all substitution scripts)")
        print("2. Approximation step (keep substitution results)")
        print("3. Run propagate.py only (keep all analysis results)")

        while True:
            step_choice = self.ask("Enter step to start from (1-3): ").strip()

            if step_choice == "1":
                print("\nSubstitution step has multiple scripts:")
                for i, script in enumerate(SUBSTITUTION_SCRIPTS, 1):
                    print(f"  {i}. {script}")

                while True:
                    script_choice = self.ask(
                        f"Start from which script? (1-{len(SUBSTITUTION_SCRIPTS)}): ").strip()
                    try:
                        script_idx = int(script_choice) - 1
                    except ValueError:
                        print("Please enter a valid number")
                        continue
                    if 0 <= script_idx < len(SUBSTITUTION_SCRIPTS):
                        break
                    print(f"Please enter a number between 1 and {len(SUBSTITUTION_SCRIPTS)}")

                self.clear_partial_results("substitution", script_idx)
                self.run_substitution = True
                self.run_approximation = True
                self.substitution_start_script = script_idx
                self.run_propagate = self.prompt_propagate()
                return

            elif step_choice == "2":
                self.clear_partial_results("approximation", 0)
                self.run_substitution = False
                self.run_approximation = True
                self.run_propagate = self.prompt_propagate()
                return

            elif step_choice == "3":
                self.run_substitution = False
                self.run_approximation = False
                self.run_propagate = True
                return

            else:
                print("Please enter 1, 2, or 3")

    def prompt_propagate(self):
        return self.prompt_yes_no(
            "Also run propagate.py (Stages 3-4; may submit cluster jobs)? (y/N): ")

    def clear_partial_results(self, start_step, script_index=0):
        """Clear results from specified step onwards"""
        print(f"Clearing results from {start_step} step onwards...")

        if start_step == "substitution":
            substitution_result_dir = os.path.join(self.project_dir, "substitution_result")
            if os.path.exists(substitution_result_dir):
                files_to_clear = []
                if script_index <= 0:
                    files_to_clear.extend(["substitutions_textual.txt"])
                if script_index <= 1:
                    files_to_clear.extend(["ions_codes", "ions_values", "semiconductors_existing_values.csv"])
                if script_index <= 2:
                    files_to_clear.extend(["similar_env_count_matrix.npy", "substitution_matrix_alpha.png"])

                for file in files_to_clear:
                    file_path = os.path.join(substitution_result_dir, file)
                    if os.path.exists(file_path):
                        os.remove(file_path)
                        print(f"  Removed: {file}")

            # Approximation results depend on substitution results
            self.clear_partial_results("approximation", 0)

        elif start_step == "approximation":
            approximation_result_dir = os.path.join(self.project_dir, "Approximation_result")
            if os.path.exists(approximation_result_dir):
                for file in os.listdir(approximation_result_dir):
                    file_path = os.path.join(approximation_result_dir, file)
                    if os.path.isfile(file_path):
                        os.remove(file_path)
                        print(f"  Removed: {file}")

        print("Partial cleanup completed.")

    def list_available_datasets(self):
        """List all available datasets in original_datasets directory"""
        if not os.path.exists(self.datasets_dir):
            print(f"Error: Datasets directory not found at {self.datasets_dir}")
            return []
        return sorted(item for item in os.listdir(self.datasets_dir)
                      if os.path.isdir(os.path.join(self.datasets_dir, item)))

    def prompt_dataset_selection(self):
        """Prompt user to select a dataset"""
        datasets = self.list_available_datasets()

        if not datasets:
            print("No datasets found in original_datasets directory")
            return False

        print("\nAvailable datasets:")
        for i, dataset in enumerate(datasets, 1):
            print(f"  {i}. {dataset}")

        while True:
            choice = self.ask(f"\nSelect dataset (1-{len(datasets)}): ").strip()
            if not choice:
                continue
            try:
                choice_idx = int(choice) - 1
            except ValueError:
                print("Please enter a valid number")
                continue
            if 0 <= choice_idx < len(datasets):
                self.selected_dataset = datasets[choice_idx]
                self.dataset_path = os.path.join(self.datasets_dir, self.selected_dataset)
                break
            print(f"Please enter a number between 1 and {len(datasets)}")

        print(f"Selected dataset: {self.selected_dataset}")
        return True

    def setup_project_structure(self):
        """Create the project directory with the standard layout"""
        print(f"\nSetting up project structure for '{self.project_name}'...")
        self.log_file = create_project_layout(self.salsa_dir, self.project_dir)
        print(f"Project structure created at: {self.project_dir}")

    def prompt_workflow_steps(self):
        """Prompt user which workflow steps to run"""
        print("\nSALSA Workflow Steps:")
        print("1. Substitution - Generate the ionic substitution table (Stage 1)")
        print("2. Approximation - Generate candidate compound inventory (Stage 2)")
        print("3. Run propagate.py - USPEX and CRYSTAL setup; may submit cluster jobs (Stages 3-4)")

        self.run_substitution = self.prompt_yes_no("\nRun substitution step? (y/N): ")
        self.run_approximation = self.prompt_yes_no("Run approximation step? (y/N): ")
        self.run_propagate = self.prompt_yes_no("Run propagate.py? (y/N): ")
        self.substitution_start_script = 0

    def prompt_substitution_table(self):
        """When Stage 2 runs without Stage 1, offer tables shipped with the dataset."""
        self.substitutions_override = None
        if not self.run_approximation or self.run_substitution:
            return
        shipped = find_shipped_substitution_tables(self.dataset_path)
        if not shipped:
            return
        print("\nSubstitution table for the approximation step:")
        print("  0. This project's Stage 1 output (substitution_result/substitutions_textual.txt)")
        for i, path in enumerate(shipped, 1):
            print(f"  {i}. {os.path.basename(path)} (shipped with the dataset)")
        while True:
            choice = self.ask(f"Select table (0-{len(shipped)}) [0]: ").strip()
            if choice in ("", "0"):
                return
            try:
                idx = int(choice)
            except ValueError:
                idx = -1
            if 1 <= idx <= len(shipped):
                self.substitutions_override = shipped[idx - 1]
                return
            print(f"Please enter a number between 0 and {len(shipped)}")

    def prompt_yes_no(self, message, default=False):
        """Prompt user for yes/no response"""
        while True:
            response = self.ask(message).strip().lower()
            if response in ['y', 'yes']:
                return True
            elif response in ['n', 'no']:
                return False
            elif response == '':
                return default
            else:
                print("Please enter 'y' for yes or 'n' for no")

    # --------------------------------------------------------------- steps
    @staticmethod
    def banner(title):
        print("\n" + "=" * 50)
        print(title)
        print("=" * 50)

    def run_substitution_step(self):
        """Run the Stage 1 scripts in order. Returns True on success."""
        self.banner("RUNNING SUBSTITUTION STEP")
        self.log_message("Starting substitution step")

        for i, script in enumerate(SUBSTITUTION_SCRIPTS):
            if i < self.substitution_start_script:
                print(f"Skipping: {script} (starting from script {self.substitution_start_script + 1})")
                continue
            ok, detail, _ = self.run_script(os.path.join(self.substitution_dir, script),
                                            ['--dataset', self.dataset_path, '--output', self.project_dir])
            if not ok:
                self.log_message(f"FAILED: {detail}")
                print(f"✗ Failed: {script}")
                self.record("Stage 1 substitution", "failed", detail)
                return False
            self.log_message(f"Completed {script}")
            print(f"✓ Completed: {script}")

        self.record("Stage 1 substitution", "ok")
        return True

    def run_approximation_step(self):
        """Run Stage 2 and copy its inventory to inventory.csv. Returns True on success."""
        self.banner("RUNNING APPROXIMATION STEP")
        self.log_message("Starting approximation step")

        args = ['--dataset', self.dataset_path, '--output', self.project_dir]
        if self.substitutions_override:
            args += ['--substitutions', self.substitutions_override]
            self.log_message(f"Using substitution table {self.substitutions_override}")

        for script in APPROXIMATION_SCRIPTS:
            ok, detail, _ = self.run_script(os.path.join(self.approximation_dir, script), args)
            if not ok:
                self.log_message(f"FAILED: {detail}")
                print(f"✗ Failed: {script}")
                self.record("Stage 2 approximation", "failed", detail)
                return False
            self.log_message(f"Completed {script}")
            print(f"✓ Completed: {script}")

        ok, detail = self.update_inventory_with_candidates()
        self.record("Stage 2 approximation", "ok" if ok else "failed", detail)
        return ok

    def update_inventory_with_candidates(self):
        """Replace inventory.csv with the Stage 2 candidates, carrying over the
        job state of rows propagate.py has already worked on. Returns (ok, detail)."""
        candidate_file = os.path.join(self.project_dir, "Approximation_result",
                                      "new_candidate_compound_inventory.csv")
        main_inventory_file = os.path.join(self.project_dir, "inventory.csv")

        if not os.path.isfile(candidate_file):
            detail = "new_candidate_compound_inventory.csv was not written"
            self.log_message(f"FAILED: {detail}; inventory.csv unchanged")
            return False, detail
        try:
            carried = kept = 0
            if os.path.exists(main_inventory_file):
                backup = backup_inventory(self.project_dir)
                self.log_message(f"Backed up the existing inventory to {os.path.relpath(backup, self.project_dir)}")
                fields, rows, n_rows, carried, kept = merge_candidates(main_inventory_file, candidate_file)
            else:
                fields = None
            if fields is None:  # nothing tracked yet: the candidates as written by Stage 2
                shutil.copy2(candidate_file, main_inventory_file)
                with open(main_inventory_file, newline="") as f:
                    n_rows = max(sum(1 for _ in f) - 1, 0)
            else:
                write_csv_atomically(main_inventory_file, fields, rows)
        except (OSError, csv.Error) as e:
            detail = f"could not update inventory.csv: {e}"
            self.log_message(f"FAILED: {detail}")
            return False, detail

        self.log_message(f"Updated inventory.csv with {n_rows} rows")
        if carried or kept:
            self.log_message(f"Kept the USPEX/CRYSTAL state of {carried} candidate(s) already started, "
                             f"and {kept} started row(s) that are no longer Stage 2 candidates")
        print(f"✓ Updated inventory.csv with {n_rows} rows")
        return True, f"{n_rows} rows in inventory.csv"

    def run_propagate_step(self):
        """Run propagate.py -d <project>. Returns True if it exited with status 0."""
        self.banner("RUNNING PROPAGATE.PY")
        self.log_message("Starting propagate.py")

        try:
            self.setup_calculation_templates()
        except OSError as e:
            detail = f"could not copy USPEX/CRYSTAL templates: {e}"
            self.log_message(f"FAILED: {detail}")
            self.record("Stages 3-4 propagate.py", "failed", detail)
            return False

        propagate_script = os.path.join(self.salsa_dir, "propagate.py")
        if not os.path.isfile(propagate_script):
            detail = f"propagate.py not found at {propagate_script}"
            self.log_message(f"FAILED: {detail}")
            self.record("Stages 3-4 propagate.py", "failed", detail)
            return False

        limit = self.choose_propagate_limit()
        self.log_message(f"Running propagate.py -d {self.project_name} --limit {limit}")
        try:
            # propagate.py appends its own output to the project log
            rc, output = self.run_command([sys.executable, propagate_script, '-d', self.project_name,
                                           '--limit', limit],
                                          cwd=self.salsa_dir, timeout=PROPAGATE_TIMEOUT_S,
                                          log_output=False)
        except OSError as e:
            rc, output = 1, f"could not start propagate.py: {e}"
        self.propagate_report = self.submission_report(output)

        if rc is None:
            detail = f"propagate.py timed out after {PROPAGATE_TIMEOUT_S} s"
        elif rc != 0:
            detail = f"propagate.py exited with status {rc}"
            if rc in PROPAGATE_EXIT_MEANINGS:
                detail += f", {PROPAGATE_EXIT_MEANINGS[rc]}"
        else:
            detail = ""
        if detail:
            self.log_message(f"FAILED: {detail}")
            print("✗ Failed: propagate.py")
            self.record("Stages 3-4 propagate.py", "failed", detail)
            return False
        self.log_message("propagate.py exited with status 0")
        self.record("Stages 3-4 propagate.py", "ok")
        return True

    def count_new_candidates(self):
        """Rows of inventory.csv that would start a new USPEX search."""
        path = os.path.join(self.project_dir, "inventory.csv")
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
        except (OSError, csv.Error):
            return 0
        count = 0
        for row in rows:
            status = (row.get("status") or "").strip()
            if (row.get("source") == "new_candidate_compound" and row.get("compound_name")
                    and not row.get("USPEX_directory")
                    and not status.startswith(("DONE", "CRYSTAL"))
                    and (not status.startswith("Stalled") or status.startswith("Stalled because POTCAR"))):
                count += 1
        return count

    def choose_propagate_limit(self):
        """The --limit for propagate.py: the default, or the user's answer when
        more candidates than that are waiting for a USPEX search."""
        pending = self.count_new_candidates()
        if pending <= DEFAULT_NEW_SEARCH_LIMIT:
            return str(DEFAULT_NEW_SEARCH_LIMIT)
        print(f"\n{pending} candidate rows have no USPEX search yet; each search is a "
              "long-running cluster job.")
        while True:
            answer = self.ask("How many new USPEX searches should propagate.py start now? "
                              f"(a number, or 'all') [{DEFAULT_NEW_SEARCH_LIMIT}]: ").strip().lower()
            if answer == "":
                return str(DEFAULT_NEW_SEARCH_LIMIT)
            if answer == "all" or answer.isdigit():
                return answer
            print("Please enter a number or 'all'")

    @staticmethod
    def submission_report(output):
        """One honest sentence about submissions, based only on what propagate.py printed."""
        summaries = PROPAGATE_SUMMARY_PATTERN.findall(output)
        if summaries:
            line = PROPAGATE_SUMMARY_PATTERN.search(output).group(0).strip()
            return f"propagate.py reports: {line}"
        n_sbatch = len(SLURM_SUBMIT_PATTERN.findall(output))
        if n_sbatch:
            return (f"propagate.py printed {n_sbatch} 'Submitted batch job' line(s); "
                    "check them with squeue.")
        return ("propagate.py did not report any job submissions (its output has no "
                "'submitted N job(s)' summary). The manager itself submits nothing.")

    def setup_calculation_templates(self):
        """Copy the default USPEX and CRYSTAL inputs into the project if its template dirs are empty"""
        print("Setting up calculation input templates...")
        for label, inputs_dir, default_dir in (
                ("USPEX", os.path.join(self.project_dir, "USPEX", "inputs"),
                 os.path.join(self.uspex_setup_dir, "DefaultUSPEXinput")),
                ("CRYSTAL", os.path.join(self.project_dir, "CRYSTAL", "inputs"),
                 os.path.join(self.crystal_setup_dir, "DefaultCRYSTALinput"))):
            os.makedirs(inputs_dir, exist_ok=True)
            if os.listdir(inputs_dir) or not os.path.isdir(default_dir):
                continue
            shutil.copytree(default_dir, inputs_dir, dirs_exist_ok=True)
            self.log_message(f"Copied {label} input templates")
            print(f"✓ Copied {label} input templates")

    # ------------------------------------------------------------- summary
    def print_summary(self):
        """Print what ran and what did not. Returns the process exit status."""
        self.banner("SUMMARY")
        for step, status, detail in self.results:
            line = f"  {step:<26} {status.upper()}"
            if detail:
                line += f"  ({detail})"
            print(line)
            self.log_message(f"Summary: {line.strip()}", print_to_console=False)

        if self.propagate_report is None:
            jobs = "No cluster jobs were submitted: propagate.py was not run."
        else:
            jobs = self.propagate_report
        print(jobs)
        self.log_message(jobs, print_to_console=False)

        failed = [step for step, status, _ in self.results if status == "failed"]
        if failed:
            self.log_message(f"SALSA workflow finished with FAILED step(s): {', '.join(failed)}")
            status = EXIT_STEP_FAILED
        elif not any(status == "ok" for _, status, _ in self.results):
            self.log_message("SALSA workflow finished: no steps were selected")
            status = EXIT_OK
        else:
            self.log_message("SALSA workflow finished: every selected step succeeded")
            status = EXIT_OK
        if self.log_file:
            print(f"Project log: {self.log_file}")
        return status

    def run_selected_steps(self):
        """Run the selected steps; a failed step stops the steps that depend on it."""
        steps = [
            ("Stage 1 substitution", self.run_substitution, self.run_substitution_step),
            ("Stage 2 approximation", self.run_approximation, self.run_approximation_step),
            ("Stages 3-4 propagate.py", self.run_propagate, self.run_propagate_step),
        ]
        failed = False
        for label, selected, func in steps:
            if not selected:
                self.record(label, "not run", "not selected")
            elif failed:
                self.record(label, "not run", "an earlier step failed")
            elif not func():
                failed = True

    def run_workflow(self):
        """Run the interactive workflow. Returns the process exit status."""
        print("SALSA Workflow Manager")
        print("=" * 50)

        try:
            if not self.prompt_project_name():
                return EXIT_OK

            if not self.prompt_dataset_selection():
                return EXIT_STEP_FAILED

            if self._is_partial_overwrite:
                self.handle_partial_overwrite()
            else:
                self.setup_project_structure()
                self.prompt_workflow_steps()

            self.prompt_substitution_table()
            self.run_selected_steps()
            return self.print_summary()

        except InputClosed as e:
            message = f"Input ended while waiting for an answer to '{e}'. Nothing further was run."
            print(f"\nError: {message}", file=sys.stderr)
            self.log_message(message, print_to_console=False)
            if self.results:
                self.print_summary()
            return EXIT_INPUT_CLOSED
        except KeyboardInterrupt:
            print("\n\nWorkflow interrupted by user")
            self.log_message("Workflow interrupted by user", print_to_console=False)
            return EXIT_INTERRUPTED
        except Exception as e:
            print(f"\nError: {e}", file=sys.stderr)
            self.log_message(f"Workflow failed with error: {e}", print_to_console=False)
            return EXIT_STEP_FAILED


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="SALSA_WorkFlow_Manager.py",
        description="Create a SALSA project and run its workflow steps. Without options the "
                    "manager asks for the project name, dataset and steps; answers can be "
                    "piped in, one per line.",
        epilog="Example (new project, Stages 1-2 only):\n"
               "  printf 'demo\\n1\\ny\\ny\\nn\\n' | python SALSA_WorkFlow_Manager.py\n\n"
               "Exit status: 0 every selected step succeeded, 1 a step failed, "
               "2 input ended early, 130 interrupted.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--new-project", metavar="NAME",
                        help="create Projects/NAME with the standard layout and exit "
                             "(what setup_project.sh runs)")
    parser.add_argument("--uspex-input", metavar="DIR",
                        help="with --new-project: copy DIR into the project's USPEX/inputs")
    args = parser.parse_args(argv)
    if args.uspex_input and not args.new_project:
        parser.error("--uspex-input requires --new-project")
    return args


def new_project(salsa_dir, name, uspex_input_dir=None):
    """Non-interactive project creation. Returns the process exit status."""
    reason = project_name_error(name)
    if reason:
        print(f"Error: invalid project name '{name}': {reason}.", file=sys.stderr)
        return EXIT_STEP_FAILED
    project_dir = os.path.join(salsa_dir, "Projects", name)
    if os.path.exists(project_dir):
        print(f"Error: cannot set up '{name}': {project_dir} already exists.", file=sys.stderr)
        return EXIT_PROJECT_EXISTS
    if uspex_input_dir and not os.path.isdir(uspex_input_dir):
        print(f"Error: USPEX input directory not found: {uspex_input_dir}", file=sys.stderr)
        return EXIT_STEP_FAILED
    print(f'Setting up a project named "{name}".')
    log_file = create_project_layout(salsa_dir, project_dir, uspex_input_dir)
    print(f"Project created at {project_dir}")
    print(f"Project log: {log_file}")
    return EXIT_OK


def main(argv=None):
    # Show progress immediately even when stdout is a pipe or a file (| tee, > log).
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    args = parse_args(argv)
    try:
        salsa_dir = resolve_salsa_dir()
    except SystemExit as e:
        print(e, file=sys.stderr)
        return EXIT_STEP_FAILED
    if args.new_project:
        return new_project(salsa_dir, args.new_project, args.uspex_input)
    return SALSAWorkflowManager(salsa_dir).run_workflow()


if __name__ == "__main__":
    sys.exit(main())
