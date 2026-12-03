# Stages 1 and 2 in detail

This page describes what the Stage 1 and Stage 2 scripts compute. The
[README](../README.md) lists each script's input and output files.

## Stage 1: substitution (`1. Substitution/`)

The workflow manager runs the three scripts in this order. Each takes
`--dataset <dataset dir> --output <project dir>` and exits with status 1 if an
input is missing.

### generate_substitutions_textual.py

Turns the ICSD compositions into a table of ion-pair substitution scores
`alpha_AB`. This table is the only Stage 1 output that Stage 2 reads.

1. **Assign ionic charges.** Each formula (for example `Na2SO4`) is split into
   elements and counts. Charges are taken from `Element_Charge_Dictionary.txt`
   by minimizing

   `cost = 1000 * |sum(count * charge)| + sum(charge indices)`

   so that charge neutrality comes first and, among neutral options, the
   charges listed first in the dictionary are preferred. Compounds that contain
   D or T, have no neutral assignment, or have more than one equally good
   assignment are skipped.
2. **Find single substitutions.** Each compound becomes a set of ions.
   Duplicate ion sets are merged and their repetition counts kept. Two ion sets
   of the same size that differ in exactly one ion (for example Na2SO4 and
   K2SO4: Na+ and K+) add `min(repetition_1, repetition_2)` to
   `num_matches[A, B]`.
3. **Normalize by abundance.**
   `fractional[A, B] = num_matches[A, B] / max(1, sqrt(occ[A] * occ[B]))`,
   where `occ[X]` is the number of distinct ion sets that contain ion X. Pairs
   involving an ion seen in 10 or fewer ion sets are discarded.
4. **Scale to the mean.** `alpha_AB = fractional[A, B] / mean(fractional)`,
   the mean taken over all retained entries (the diagonal is set to 1). `alpha_AB > 1` means A and B
   substitute for each other more often than the average pair. Only pairs with
   `alpha_AB > 0` are written, with six decimals.

The method follows the 2016 MATLAB pipeline by A. Aduenko (see
`original_datasets/semiconductors_genome_dataset/README.md`), but it does not
reproduce that pipeline's table value for value.

### icsd_parser.py (diagnostic output)

Encodes the substitution table and the known semiconductors numerically:

- `ions_codes`: `code ion` per line, for example `1 Na:1+`.
- `ions_values`: `code_A code_B alpha_AB charge_A charge_B`, where the two
  charges are divided by their common factors (`Ti:4+ Si:4+` gives `1 1`).
- `semiconductors_existing_values.csv`: one row per line of
  `semiconductors_existing.txt`: ion codes, then band gap, oxidation potential
  and reduction potential.

`--variant X` reads `semiconductors_existingX.txt` and writes
`semiconductors_existingX_values.csv`. No later stage reads these files.

### Semiconductors_Workflow.py (diagnostic output)

Repeats the charge assignment and counts, for every pair of observed ions, how
many pairs of compounds differ only by that substitution
(`similar_env_count_matrix.npy`). It then divides by both ions' frequencies,
adds the identity, scales to unit mean, adds the smallest nonzero value, takes
`log10`, and plots the result as `substitution_matrix_alpha.png`. Stage 2 does
not read either file.

## Stage 2: approximation (`2. Approximation/GenerateCandidateCompoundInventory.py`)

1. **Charges of the known compounds.** Each compound in
   `known_compositions_and_properties.csv` gets ionic charges as in Stage 1.
2. **Allowed pairs.** A pair of known compounds may be interpolated only if
   every ion of each compound either occurs in the other compound or has a
   partner ion there with `alpha_AB >= 1`. An ion pair that is missing from the
   table counts as `alpha_AB = 0`.
3. **Interpolation.** Only pairs of binary compounds are interpolated. If the
   two compounds share an ion, the result is a ternary series (for example
   Ag2S + AgBr gives Ag3SBr, Ag4SBr2, Ag5S2Br, ...); otherwise it is a
   quaternary series. Every distinct composition with at most 20 atoms in its
   formula is kept.
4. **Properties.** Each property column (here `Bandgap`, `Oxidation`,
   `Reduction`) is interpolated linearly in the parents' atom fractions.
5. **Selection.** `property_space_selection_criteria.csv` defines an ideal
   region (Minimum/Maximum) and a target region (widened by Tolerance). The
   `candidate_compounds_*` files hold every interpolated compound;
   `new_candidate_compound_inventory.csv` holds those in the target region,
   flagged `interpolated_properties_in_ideal_region` = 1 or 0.

### Inventory columns written by Stage 2

| Column | Meaning | Example |
|---|---|---|
| `compound_name` | standardized formula | `Ag3SBr` |
| `composition_dictionary` | element counts | `Ag:3::S:1::Br:1` |
| `source` | origin of the row | `new_candidate_compound` |
| `interpolated_property_dictionary` | interpolated properties | `Bandgap:1.696::Oxidation:1.166::Reduction:-0.010` |
| `interpolated_properties_in_target_region` | inside the target region | `1` |
| `interpolated_properties_in_ideal_region` | inside the ideal region | `0` |
| `parent_1_compound_name`, `parent_2_compound_name` | parents | `Ag2S`, `AgBr` |
| `parent_1_fraction`, `parent_2_fraction` | parents' atom fractions | `0.6`, `0.4` |

The remaining columns of `template_inventory.csv` (`USPEX_*`, `CRYSTAL_*`,
`champion_compound`, ...) are left empty for `propagate.py` to fill.
