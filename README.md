# SALSA

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23045692.svg)](https://doi.org/10.5281/zenodo.23045692)
<!-- The badge shows the concept DOI, which always resolves to the latest version.
     RELEASE: the v1.1.0 version DOI goes in "Citing SALSA" below and in CITATION.cff. -->

SALSA (Substitution, Approximation, evoLutionary Search and Ab-initio) screens
for new semiconductors in four stages:

1. **Substitution**: score how readily ion pairs substitute for each other,
   from about 100,000 ICSD compositions.
2. **Approximation**: interpolate candidate compounds between known compounds
   that substitution allows, estimate their properties, and keep those in a
   target property window.
3. **USPEX** structure prediction of each candidate (with VASP).
4. **CRYSTAL** hybrid-DFT calculations on the predicted structures.

Stages 1-2 run on any machine with Python. Stages 3-4 need a Slurm cluster
with USPEX, VASP and CRYSTAL.

## Quickstart (Stages 1-2)

Requires **Python 3.10, 3.11 or 3.12**. From the repository root:

```sh
python3 --version                       # must be 3.10, 3.11 or 3.12
python3 -m venv .venv                   # or python3.12 -m venv .venv, etc.
source .venv/bin/activate
pip install --only-binary=:all: -r requirements-dev.txt -c constraints.txt
python -m pytest tests -q               # about 30 s
printf 'demo\n1\ny\ny\nn\n' | python SALSA_WorkFlow_Manager.py
```

Use `python3` (or `python3.12`, ...) to create the environment: some systems
have no `python` command, or one that is an older Python. Inside the activated
environment, `python` is the environment's Python.

The install line is the reproducible install: it installs the runtime
dependencies plus pytest at exactly the versions the tests passed with
(`constraints.txt`, from `pip freeze` of the tested Python 3.12 environment,
with the 3.10/3.11 versions of the few packages whose newest release dropped
those Pythons), and only as prebuilt wheels. On an unsupported Python such as
3.13 or 3.14 it therefore stops within seconds (`Cannot install numpy==1.26.4`,
`ResolutionImpossible`) instead of compiling numpy for minutes.
`pip install -r requirements-dev.txt` alone also works on 3.10-3.12 but lets
the transitive packages float to their newest releases.

The last line answers the manager's questions: project name `demo`, dataset 1
(`semiconductors_genome_dataset`), run Stage 1 `y`, run Stage 2 `y`, run
`propagate.py` `n`. It takes about 30 minutes, almost all of it in Stage 1,
and ends with a summary of each step. The candidates end up in
`Projects/demo/inventory.csv` (996 rows with the bundled data).

To reproduce the candidate list of the 2023 paper (1153 rows) in about a
minute, run Stage 2 alone on the substitution table shipped with the dataset
(answer `1` to the table question):

```sh
printf 'paper2023\n1\nn\ny\nn\n1\n' | python SALSA_WorkFlow_Manager.py
```

See [Reproducing the 2023 candidate list](#reproducing-the-2023-candidate-list)
for why the two differ. Run `python SALSA_WorkFlow_Manager.py` with no input
to answer the questions interactively, and `--help` for the options.

## Repository layout

```sh
├── 1. Substitution/            # Stage 1 scripts
├── 2. Approximation/           # Stage 2 script
├── 3. USPEX_setup/             # USPEX/VASP templates; POTCARs/ is yours to fill
├── 4. CRYSTAL_setup/           # CRYSTAL templates, basis sets, helper scripts
├── data/
│   └── template_inventory.csv  # header defining the inventory columns
├── original_datasets/
│   └── semiconductors_genome_dataset/   # the dataset of the 2023 paper
├── docs/stages_1_2.md          # how Stages 1-2 compute their results
├── tests/                      # pytest suite
├── Projects/                   # one folder per project; created on demand, not tracked
├── SALSA_WorkFlow_Manager.py   # entry point
├── propagate.py                # Stages 3-4 driver
├── setup_env.sh                # writes SALSA_DIR / VASP_PP_PATH to ~/.bashrc
├── setup_project.sh            # creates a project without running anything
├── requirements.txt, requirements-dev.txt, constraints.txt, pytest.ini
└── CITATION.cff, CHANGELOG.md, LICENSE, banner.txt
```

`data/` also holds copies of `known_compositions_and_properties.csv` and
`property_space_selection_criteria.csv` for reference. No script reads those
copies: Stage 2 reads the files in the selected dataset folder.

## Setup

**`SALSA_DIR`.** The scripts find the repository through `SALSA_DIR`. When it
is unset, `SALSA_WorkFlow_Manager.py` and `setup_project.sh` use the directory
they live in, which is all Stages 1-2 need. To set it permanently (and
`VASP_PP_PATH` for Stage 3):

```sh
./setup_env.sh                          # sets SALSA_DIR
./setup_env.sh /path/to/vasp/potentials # also sets VASP_PP_PATH (Stage 3 only)
./setup_env.sh --print                  # preview without touching ~/.bashrc
```

It writes a marked block to `~/.bashrc` (or to `$RC_FILE`), replaces that
block on later runs instead of adding another, and keeps a symlinked rc file a
symlink. Before changing the file it saves the previous version as
`~/.bashrc.salsa-backup-<date>-<time>`; if the file has a start marker without
its end marker (or repeated markers) it changes nothing and says so.

**Creating a project without running anything:**

```sh
./setup_project.sh my_project
./setup_project.sh -n my_project -U "3. USPEX_setup/DefaultUSPEXinput"   # with a USPEX template
```

It exits with status 1 on an error and 2 if the project exists. It creates
the project through `SALSA_WorkFlow_Manager.py --new-project`, so it produces
the same layout as the manager.

## The workflow manager

`python SALSA_WorkFlow_Manager.py` asks for:

1. a project name: one folder name made of letters, digits, `_`, `-`, `.`
   and `+`, starting with a letter, digit or `_` (the same rule applies to
   `--new-project`, `setup_project.sh` and `propagate.py -d`). If the project
   exists you can overwrite it fully, partially (restart from a chosen Stage 1
   script, from Stage 2, or run `propagate.py` only), pick another name, or
   cancel. Full overwrite deletes only a real folder directly inside
   `Projects/`; it refuses symbolic links and anything else;
2. a dataset folder from `original_datasets/`;
3. which steps to run: Stage 1, Stage 2, `propagate.py` (each defaults to no);
4. only when Stage 2 runs without Stage 1 and the dataset ships a
   `substitutions_textual*.txt` table: which substitution table Stage 2 should
   use (default: the project's own Stage 1 output).

A failed step stops the steps after it. The run ends with a summary listing
each step as OK, FAILED (with the reason) or NOT RUN, and a line on cluster
jobs: either that none were submitted because `propagate.py` was not run, or
what `propagate.py` itself reported. The manager never submits jobs itself.

Exit status: 0 if every selected step succeeded, 1 if a step failed, 2 if
input ended before all questions were answered, 130 if interrupted. Stage 1-2
output is shown as it runs and appended to `Projects/<name>/log`;
`propagate.py` appends its own.

### Project layout

Both the manager and `setup_project.sh` create:

| Path | Contents |
|---|---|
| `log` | timestamped project log |
| `inventory.csv` | header only at first; replaced by the Stage 2 candidates, read and updated by `propagate.py`. Re-running Stage 2 keeps the USPEX/CRYSTAL state of rows `propagate.py` has started (matched by `compound_name`; started rows that are no longer candidates stay at the end), and every previous version is kept in `inventory_backups/inventory_<date>-<time>.csv` |
| `template_inventory.csv` | header only; its columns define the inventory |
| `substitution_result/` | Stage 1 outputs |
| `Approximation_result/` | Stage 2 outputs |
| `USPEX/inputs/` | USPEX template; filled from `3. USPEX_setup/DefaultUSPEXinput` before `propagate.py` runs if empty |
| `CRYSTAL/inputs/` | CRYSTAL template; filled from `4. CRYSTAL_setup/DefaultCRYSTALinput` the same way |

## Stage 1: substitution

Scripts in `1. Substitution/`, run in this order with
`--dataset <dataset folder> --output <project folder>`. Only
`substitutions_textual.txt` is used later; the other outputs are diagnostic.

| Script | Reads | Writes (in `substitution_result/`) |
|---|---|---|
| `generate_substitutions_textual.py` | `<dataset>/Element_Charge_Dictionary.txt`, `<dataset>/ICSD-compositions.csv` | `substitutions_textual.txt` |
| `icsd_parser.py` | `substitution_result/substitutions_textual.txt`, `<dataset>/semiconductors_existing.txt` (optional) | `ions_codes`, `ions_values`, `semiconductors_existing_values.csv` (diagnostic) |
| `Semiconductors_Workflow.py` | `<dataset>/ICSD-compositions.csv`, `<dataset>/Element_Charge_Dictionary.txt` | `similar_env_count_matrix.npy`, `substitution_matrix_alpha.png` (diagnostic) |

Input formats:

- `Element_Charge_Dictionary.txt`: `Symbol AtomicNumber Charge1 Charge2 ...`
  per line, preferred charge first (`Fe 26 +3 +2 +5 +6 +4`).
- `ICSD-compositions.csv`: one quoted formula per line, every element with
  an explicit count (`"Cr2 O11 Te4"`).
- `semiconductors_existing.txt`: ions, then band gap, oxidation and reduction
  potential (`Ga:3+ N:3- 3.4 -0.0624 -0.355`).

`substitutions_textual.txt` has the header `ion_A ion_B alpha_AB` and one line
per ion pair (`Na:1+ K:1+ 2.456789`). `alpha_AB > 1` means the two ions
substitute for each other more often than the average pair. See
[docs/stages_1_2.md](docs/stages_1_2.md) for how it is computed.

## Stage 2: approximation

`2. Approximation/GenerateCandidateCompoundInventory.py --dataset <dataset folder> --output <project folder>`

| Reads | Notes |
|---|---|
| `<dataset>/known_compositions_and_properties.csv` | `Compound,Bandgap,Oxidation,Reduction`: the known compounds and their properties |
| `<dataset>/Element_Charge_Dictionary.txt` | as in Stage 1 |
| `<dataset>/property_space_selection_criteria.csv` | `Property,Minimum,Maximum,Tolerance`: the ideal window, widened by Tolerance for the target window |
| `<project>/substitution_result/substitutions_textual.txt` | or any `ion_A ion_B alpha_AB` table given with `--substitutions` |
| `<project>/template_inventory.csv` | only its header; `--template` overrides, and `data/template_inventory.csv` is the fallback |

| Writes (in `Approximation_result/`) | Contents |
|---|---|
| `candidate_compounds_upto_20_atom_generated_on_<YYYY_MM_DD>.csv` and `.pickle` | every interpolated compound with full composition and property data |
| `new_candidate_compound_inventory.csv` | the compounds in the target window, in inventory format; the manager copies it to `inventory.csv` |

A pair of known compounds is interpolated only if each ion of one has a
partner in the other with `alpha_AB >= 1` (or occurs in both); `--verbose`
lists every pair this rules out. Properties are
interpolated linearly in the parents' atom fractions. The inventory columns
are described in [docs/stages_1_2.md](docs/stages_1_2.md#inventory-columns-written-by-stage-2).

### Reproducing the 2023 candidate list

The 2023 study did not use the Stage 1 code shipped here: its Stage 2 read a
substitution table produced in 2016 by A. Aduenko's MATLAB pipeline. That table
ships as `original_datasets/semiconductors_genome_dataset/substitutions_textual_2016.txt`
(provenance in the dataset's `README.md`). With it, Stage 2 reproduces the
published `new_candidate_compound_inventory.csv` exactly: 471 of 561 compound
pairs allowed, 1153 candidates. The bundled Stage 1 is a Python port of the
same method that does not reproduce the 2016 table value for value; with its
output Stage 2 allows 380 pairs and yields 996 candidates.

```sh
# through the manager (Stage 2 only, answer 1 to the table question):
printf 'paper2023\n1\nn\ny\nn\n1\n' | python SALSA_WorkFlow_Manager.py
# or directly:
python "2. Approximation/GenerateCandidateCompoundInventory.py" \
    --dataset original_datasets/semiconductors_genome_dataset \
    --output Projects/paper2023 \
    --substitutions original_datasets/semiconductors_genome_dataset/substitutions_textual_2016.txt
```

## Stages 3-4: USPEX and CRYSTAL (`propagate.py`)

`propagate.py` reads `Projects/<name>/inventory.csv` and advances each row as
far as it can without waiting: it sets up and submits a USPEX run, records its
progress, writes the best structure as a CIF when USPEX finishes, then sets up
and submits the CRYSTAL steps one after another. It writes the state back to
`inventory.csv` and exits, so run it again (by hand or from cron) to pick up
finished jobs.

```sh
python propagate.py -d my_project --dry-run   # set up everything, submit nothing
python propagate.py -d my_project             # submit
```

Each run starts at most 20 new USPEX searches (each is a long-running daemon
job; a Stage 2 inventory has about 1000 rows); the remaining candidates wait
for later runs. Rows already started are always advanced.

```sh
python propagate.py -d my_project --limit 5          # at most 5 new searches (0: none, all: no cap)
python propagate.py -d my_project --rows ID1,ID2     # only these rows (compound_ID, calculation_name or compound_name)
python propagate.py -d my_project --champions-only   # only rows with a value in champion_compound
```

The manager runs `propagate.py -d <project> --limit 20` when you answer `y` to
the third question; when more than 20 candidates have no USPEX search yet it
first asks how many to start. It treats any non-zero exit status as a failure.

A CRYSTAL step whose setup failed (no `.d12` input or job script in its
folder) is set up again on the next run, as is a row whose CRYSTAL state is
missing from `inventory.csv`. To start a row's CRYSTAL calculations over, for
example after a CRYSTAL error or after changing `CRYSTAL/inputs`, run

```sh
python propagate.py -d my_project --reset-row <compound_ID>
```

It clears the row's CRYSTAL columns, renames its CRYSTAL folder to
`<folder>.before-reset-<date>-<time>` (nothing is deleted), and sets CRYSTAL up
again from the best USPEX structure. It refuses while the row's CRYSTAL job is
still queued.

Requirements, none of which ship with SALSA:

- a Slurm cluster (`sbatch`, `squeue`; override with `SALSA_SUBMIT_CMD` and
  `SALSA_QUEUE_CMD`);
- USPEX (the templates were written for v10.5) with VASP for its relaxations,
  and these lines, with your install paths, in `~/.bashrc`:

  ```sh
  export MCRROOT=/.../USPEX_v10.5
  export PATH=/.../USPEX_v10.5/application/archive/:$PATH
  export USPEXPATH=/.../USPEX_v10.5/application/archive/src
  export PYTHONPATH=/.../USPEX_v10.5/application/archive/src/FunctionFolder:$PYTHONPATH
  ```

  An installation guide is on the
  [Mendoza-Cortes group wiki](https://sites.google.com/view/mendozagroup/codestutorials/uspex);
- your own licensed VASP POTCAR files (see below);
- CRYSTAL for Stage 4.

Edit the Slurm templates (`3. USPEX_setup/DefaultUSPEXinput/USPEX_submission.slurm`
and `4. CRYSTAL_setup/DefaultCRYSTALinput/*/template_submission.slurm`) for
your cluster's partitions, modules and limits before the first real run.

**The CRYSTAL steps.** `propagate.py` runs one CRYSTAL step per folder named
`Step<n>_<anything>` in the project's `CRYSTAL/inputs/`, in order of `<n>`,
each set up by the matching `instantiate_Step<n>.sh`. The defaults define
`Step1_SP` and `Step2_SP`, and in this release the two are the same
calculation: the same single-point input (`template_d12.txt`, B3PW) on the same
geometry (the best USPEX structure, `reference_geometry.cif`), with
`instantiate_Step2.sh` a copy of `instantiate_Step1.sh`. This is the v1.0.0
design, carried over unchanged, so Step 2 repeats Step 1. To make the second
step do something else, edit the project's copy (`Projects/<name>/CRYSTAL/inputs/`,
filled from the defaults the first time `propagate.py` runs) before its rows
reach CRYSTAL:

- change `Step2_SP/template_d12.txt` (functional, tolerances, or an
  `OPTGEOM` optimization; rename the folder, e.g. `Step2_OPT`, if you like);
- if Step 2 should start from Step 1's result rather than from the USPEX
  structure, change `instantiate_Step2.sh` (and Step 1's job script, so it
  keeps the output geometry) to build the Step 2 input from it;
- to run Step 1 only, delete `Step2_SP/` and `instantiate_Step2.sh`.

Rows already in CRYSTAL keep the steps they were set up with; use
`--reset-row` to set them up again with the new inputs.

**What is tested.** The test suite covers Stages 1-2, the manager, the setup
scripts, and `propagate.py` against a fake Slurm with real USPEX and CRYSTAL
output files. It does not run USPEX, VASP, CRYSTAL or Slurm: check a new
cluster setup with `--dry-run` first, then with a single compound
(`--rows <compound_ID>` or `--limit 1`).

### Pseudopotentials (Stage 3 only)

VASP PAW pseudopotentials (POTCAR files) are proprietary and are **not**
distributed with SALSA. Supply your own licensed copies, then populate
`3. USPEX_setup/POTCARs/` with:

```sh
# using $VASP_PP_PATH, as set by setup_env.sh:
"3. USPEX_setup/USPEX_scripts/compile_POTCARs_locally.sh"
# or naming the directory explicitly:
"3. USPEX_setup/USPEX_scripts/compile_POTCARs_locally.sh" /path/to/potpaw_PBE
```

The source must hold one directory per element, each with a file named
`POTCAR` (the layout of VASP's `potpaw_PBE`, for example `potpaw_PBE/Ag/POTCAR`).
The script writes one `POTCAR_<Symbol>` per element to
`3. USPEX_setup/POTCARs/` (set `SALSA_POTCAR_DIR` to send them elsewhere),
reports how many it copied, and exits non-zero if it found none. Only Stage 3
needs them.

## Citing SALSA

If you use this software, please cite both the software and the paper it implements.

Software (this release):

> M. Djokic, G. Martinez, A. Aduenko, J. L. Mendoza-Cortes,
> *SALSA: Substitution Approximation evoLutionary Search and Ab-initio*,
> version 1.1.0, Zenodo (2026). https://doi.org/10.5281/zenodo.23045693
<!-- RELEASE: replace with the v1.1.0 Zenodo DOI once the new version is reserved -->

Paper:

> S. M. Stafford, A. Aduenko, M. Djokic, Y.-H. Lin, J. L. Mendoza-Cortes,
> Transforming materials discovery for artificial photosynthesis:
> High-throughput screening of earth-abundant semiconductors,
> *J. Appl. Phys.* **134**, 235706 (2023). https://doi.org/10.1063/5.0178907
> (preprint: arXiv:2310.00118)

Machine-readable metadata is in `CITATION.cff`.

Software authorship and paper authorship are not the same list, and neither
contains the other. `CITATION.cff` lists the people who wrote this code;
`preferred-citation` within it gives the paper's byline, unchanged. Gabriel
Martinez adapted the group's separate working scripts into the single
generalizable pipeline released here, under the guidance of Marcus Djokic;
Alexander Aduenko wrote the similarity-matrix work that the substitution stage
was adapted from.

## Versions

| Version | Contents |
|---|---|
| **v1.0.0** | SALSA as published in 2023: substitution, approximation, USPEX structure prediction, CRYSTAL setup (stages 1-4). |
| **v1.1.0** | Bug fixes for stages 1-4: the restored stage 3-4 driver, correct CRYSTAL inputs, honest exit codes, one project layout, the 2016 substitution table, tests. |
| **v2.0.0** | Adds stage 5, hybrid-DFT convex-hull phase stability analysis. |

## License

MIT - see `LICENSE`. Note that VASP pseudopotentials are separately licensed
and are not covered by it.
