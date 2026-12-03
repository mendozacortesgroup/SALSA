#!/bin/bash
# Usage: instantiate_StepN.sh calculation_name step_directory
#
# Writes <calculation_name>.d12 and submission.slurm in step_directory from the
# templates copied there by propagate.py, using ../reference_geometry.cif.
# propagate.py sets SALSA_PYTHON to the interpreter it runs under, so the same
# Python (with ASE) is used here; otherwise python3 from PATH is used.
#
# Site-specific modules may be loaded here, e.g.:
#   ml GCC/9.3.0 OpenMPI/4.0.3 > /dev/null 2>&1

set -euo pipefail

if [[ $# -ne 2 ]]; then
	echo "Usage: $(basename "$0") calculation_name step_directory" >&2
	exit 2
fi
if [[ -z "${SALSA_DIR:-}" ]]; then
	echo "ERROR: SALSA_DIR is not set. Run setup_env.sh from the repository root." >&2
	exit 1
fi
if [[ ! -d "$2" ]]; then
	echo "ERROR: step directory '$2' does not exist." >&2
	exit 1
fi

calcname="$1"
cd "$2"
python_exe="${SALSA_PYTHON:-python3}"
infile="../reference_geometry.cif"
outfile="${calcname}.d12"
basis_sets="$SALSA_DIR/4. CRYSTAL_setup/DefaultBasisSetsCRYSTAL"
template_file="template_d12.txt"

for f in "$infile" "$template_file" template_submission.slurm; do
	if [[ ! -f "$f" ]]; then
		echo "ERROR: $(pwd)/$f does not exist." >&2
		exit 1
	fi
done

"$python_exe" "$SALSA_DIR/4. CRYSTAL_setup/CRYSTAL_Scripts/instantiate_D12.py" \
	-f "$infile" -of "$outfile" -k 40 -t "$calcname" -tf "$template_file" -bs "$basis_sets"

# Escape characters that are special in a sed replacement.
calcname_sed=$(printf '%s' "$calcname" | sed -e 's/[\/&|]/\\&/g')
sed "s|CALCULATION_NAME|${calcname_sed}|g" template_submission.slurm > submission.slurm
rm -f template_submission.slurm
