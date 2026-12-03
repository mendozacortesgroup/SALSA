# Changelog

All notable changes to SALSA (Substitution Approximation evoLutionary Search and
Ab-initio) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-03

Bug-fix release for stages 1-4. Every fix below has a test in `tests/`
(`python -m pytest tests -q`), and a full stage 1 -> 2 run on the bundled data
gives output byte-identical to v1.0.0. Stages 3-4 were tested against a fake
SLURM scheduler and real USPEX output, not on a live cluster.

### Fixed

- `propagate.py` was truncated and did nothing, while the workflow manager
  reported it as completed. The complete 2023 stage 3-4 driver is restored and
  fixed: it uses the repository's folder layout and works with its
  space-containing folder names; it reads the CRYSTAL status checker's output
  correctly; it takes the best USPEX structure by structure ID (it used to read
  the wrong column and write an empty CIF); state saved in `inventory.csv`
  survives a reload; a missing POTCAR leaves the row stalled instead of being
  overwritten; failures give a non-zero exit status; and the template's example
  rows are never submitted by accident.
- `instantiate_D12.py` wrote wrong CRYSTAL inputs for structures with
  symmetry: symmetry-unique atoms were labelled with the wrong elements
  (rocksalt AgBr came out as two Ag atoms), the cell came from a re-standardized
  lattice, the basis section repeated one block per atom, and atoms carried the
  bare atomic number instead of the basis set's number (247 for Ag with an ECP).
  The geometry is now written in the setting CRYSTAL assumes for `0 0 0` with
  the CIF's own cell. Checked against all 206 structures of the convex-hull
  study: the same space group as the real deck for 206 of 206.
- Stage 1 and stage 2 scripts exit with status 1 on a missing input instead of 0.
- The workflow manager tracks each step, stops the steps that depend on a
  failed one, prints a summary (OK / FAILED with reason / NOT RUN) and exits
  non-zero after a failure (1), early end of input (2) or an interrupt (130).
  It reports what `propagate.py` submitted instead of claiming success.
- Partial overwrite no longer turns on cluster submission by itself; it asks,
  defaulting to no.
- End of input exits with a message instead of a traceback; `--help` prints usage.
- `setup_project.sh` quotes its paths (the USPEX template copy failed on the
  repository's own folder name but reported success), stops on errors, never
  creates `/Projects` when `SALSA_DIR` is unset, and no longer needs the
  missing `data/defaults.json` or `jq`.
- One project layout: `setup_project.sh` and the manager create the same
  folders, and new projects start with an empty inventory (v1.0.0 copied two
  example rows into every project).
- `setup_env.sh` keeps a symlinked `~/.bashrc` a symlink and quotes stored
  paths, so `$`, backticks or quotes in the repository path are not expanded.
- Stage 2 keeps the sign and exponent of substitution probabilities and treats
  an ion pair missing from the table as alpha = 0 instead of failing.
- Stage 3-4 shell scripts are executable, quote their paths and exit non-zero
  on failure; `CRYSTAL_status_check.sh` recognizes `submission.slurm`.

### Added

- `original_datasets/semiconductors_genome_dataset/substitutions_textual_2016.txt`,
  the 2016 substitution table that the 2023 study's stage 2 read. With it,
  stage 2 reproduces the published 1153-row candidate inventory exactly; the
  bundled stage 1 gives 996 rows. Stage 2 options `--substitutions` and
  `--template` select the table and the inventory template.
- `propagate.py --dry-run` (set everything up, submit nothing) and
  `--allow-example-rows`; environment overrides `SALSA_POTCAR_DIR`,
  `SALSA_SUBMIT_CMD` and `SALSA_QUEUE_CMD`.
- `SALSA_WorkFlow_Manager.py --new-project NAME`.
- `requirements-dev.txt` and a pytest suite.

### Changed

- Supported Python: 3.10-3.12. `spglib` added; `ipython` dropped; `chemparse`
  pinned.
- The README is rewritten around a quickstart, with input and output tables
  checked against a run; the algorithm notes moved to `docs/stages_1_2.md`.

## [1.0.0] - 2026-09-29

Archived on Zenodo: https://doi.org/10.5281/zenodo.23045693

First public release: the SALSA pipeline as used in the 2023 paper
([J. Appl. Phys. 134, 235706](https://doi.org/10.1063/5.0178907); preprint [arXiv:2310.00118](https://arxiv.org/abs/2310.00118)), cleaned for
distribution. Covers stages 1-4 - ionic substitution, property approximation,
USPEX structure prediction and CRYSTAL setup. Stage 5, hybrid-DFT convex-hull
phase stability, follows in v2.0.0.

Every behavioral change below was verified by running the code rather than by
reading it, including against real SLURM on MSU HPCC where the scheduler's own
behavior is what is under test.

### Added

- `setup_env.sh`, which writes a marked `SALSA_DIR` (and optional
  `VASP_PP_PATH`) block to `~/.bashrc`. Re-running replaces that block instead
  of appending a duplicate. `--print` previews without writing; `RC_FILE`
  redirects the target file.
- `requirements.txt` with pinned versions, replacing a prose `pip install` line
  that listed the standard-library module `zipfile` and omitted two packages the
  code actually imports. Requires Python >= 3.10.
- `LICENSE` (MIT) and `CITATION.cff`, with the 2023 paper as the preferred
  citation.
- `CHANGELOG.md`, `.gitignore` and `.gitattributes`.
- `3. USPEX_setup/POTCARs/README.md` documenting the pseudopotential policy.

### Fixed

- **`checkStatus_local.py` treated any scheduler failure as "job finished".**
  A bare `except: return True` meant that if `squeue` was missing or erroring,
  USPEX was told the job had completed and advanced past results that were
  never produced. It now raises instead. Note the distinction that matters
  here: once a job ages past SLURM's `MinJobAge`, `squeue -j <id>` exits
  non-zero with `Invalid job id specified`, and that *is* the ordinary
  completion signal - it is reported as finished, while any other failure
  raises. Both branches were exercised against SLURM 26.05.3.
- **`compile_POTCARs_locally.sh` copied nothing while reporting success.**
  Unquoted variables word-split on the space in `3. USPEX_setup`, so every
  `cp` failed silently, all 118 elements printed "Copied", and the script
  exited 0 - while `mkdir -p` created stray directories relative to the
  caller's working directory. Variables are quoted, a failed copy is now fatal,
  and the script reports counts and exits non-zero when it finds nothing.
- **Stale `Scripts/` directory layout.** Seven call sites across
  `setup_project.sh`, `SALSA_WorkFlow_Manager.py`, `print_bandgap_CRYSTAL.sh`
  and `instantiate_Step{1,2}.sh` referenced a `Scripts/` directory that does
  not exist in the repository, so project setup and the CRYSTAL helpers failed
  outright. They now point at the real locations (`data/`, `banner.txt`,
  `4. CRYSTAL_setup/CRYSTAL_Scripts/`).
- **`$SALSA_CIR` typo** in `instantiate_Step{1,2}.sh` left the basis-set path
  empty, and the path it built referenced a `ReferenceFiles/` layout that no
  longer exists.
- **`sed -i 's/CALCULATION_NAME/$calcname/g'`** was single-quoted, so it wrote
  the literal text `$calcname` into every generated submission script instead
  of the calculation name.
- **Hardcoded absolute path** `/mnt/home/staf6068/SALSA/...` in
  `submitJob_local.py`, replaced by `SALSA_DIR` with a path-relative fallback.
- **`#!/usr/bin/env python`** in the two CRYSTAL helper scripts, which fails on
  systems that ship only `python3`. Both are now `python3` and executable, and
  their callers invoke them through `python3` explicitly.
- **README** corrected throughout: the Python range said 3.6-3.9 when the pinned
  dependencies require >= 3.10; the manual `export SALSA_DIR = "..."` example
  was not valid bash; and the directory tree listed files that no longer exist.

### Removed

- 89 licensed VASP POTCAR files, purged from the full history with
  `git filter-repo`. These are proprietary and cannot be redistributed; supply
  your own and point `VASP_PP_PATH` at them. They are needed only for stage 3.
- `Projects/`, 626 files and roughly 90 MB of `CHGCAR`, `WAVECAR` and further
  POTCAR data belonging to a specific study rather than to the tool. The
  directory is now created at runtime by `setup_project.sh` and is gitignored.
- `.DS_Store` and `__pycache__` artifacts.

Together these reduced the tracked tree from 825 to 138 files and the packed
repository from about 15 MB to 1.1 MB.
