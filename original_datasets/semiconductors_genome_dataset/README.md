# semiconductors_genome_dataset

The inputs of the 2023 SALSA study (Stafford et al., J. Appl. Phys. 134,
235706). The workflow manager offers every folder in `original_datasets/` as a
dataset; a new dataset must provide the same file names.

| File | Used by |
|---|---|
| `ICSD-compositions.csv` | Stage 1 (formulas only, no structures) |
| `Element_Charge_Dictionary.txt` | Stages 1 and 2 |
| `semiconductors_existing.txt` | Stage 1, `icsd_parser.py` (optional, diagnostic) |
| `known_compositions_and_properties.csv` | Stage 2 |
| `property_space_selection_criteria.csv` | Stage 2 |
| `substitutions_textual_2016.txt` | Stage 2, when selected instead of the project's Stage 1 output |

## substitutions_textual_2016.txt

The `ion_A ion_B alpha_AB` substitution table that the 2023 study's Stage 2
read. With it, the bundled Stage 2 reproduces the published
`new_candidate_compound_inventory.csv` exactly (1153 rows); see "Reproducing
the 2023 candidate list" in the top-level README.

Provenance: the file is the output `Final result/substitutions_textual.txt` of
the group's 2016 substitution-matrix pipeline (`ICSD_new_prediction`: MATLAB,
Python and C++ tools) written by Alexander Aduenko and dated 16 November 2016.
It was computed from the same `ICSD-compositions.csv` that ships here. The
2023 study used it, byte for byte, under the name
`ionic_substitution_log_correlations.txt` (MD5
`4d9d481a214fa3d2dd152ed8d2de0355`). Despite that name, the values are
`alpha_AB` itself, not its logarithm: 52,670 ordered pairs of 230 ions, with
`alpha_AB = 0` for pairs never observed.

The Stage 1 code in this repository is a Python port of the same method. It
does not reproduce this table value for value, and with its output Stage 2
yields 996 candidates instead of 1153.
