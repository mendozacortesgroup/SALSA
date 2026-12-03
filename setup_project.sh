#!/bin/bash
# Create a new SALSA project under $SALSA_DIR/Projects/.
#
#   ./setup_project.sh project_name
#   ./setup_project.sh -n project_name [-U USPEX_input_directory] [-q]
#
# The project gets the same layout the workflow manager creates, because this
# script asks the manager to create it (SALSA_WorkFlow_Manager.py --new-project).
# Exit status: 0 created, 1 error, 2 the project already exists.

set -euo pipefail

print_usage() {
	echo ""
	echo "Usage: setup_project.sh project_name"
	echo "       setup_project.sh -n project_name [-U USPEX_input_directory] [-q]"
	echo "       setup_project.sh -h"
	echo ""
}

help_fmt=" %-28s%s\n"
print_help() {
	print_usage
	echo "positional arguments:"
	printf "$help_fmt" "project_name" "Name of the new project"
	echo "optional arguments:"
	printf "$help_fmt" "-n project_name" "Name of the new project"
	printf "$help_fmt" "-U USPEX_input_directory" "Copy this directory into the project's USPEX/inputs"
	printf "$help_fmt" "-q" "Quiet: print errors only"
	echo ""
	echo "Environment: SALSA_DIR (default: the directory holding this script),"
	echo "             PYTHON (default: python3)"
}

quiet=false
project_name=""
uspex_input_directory=""

while getopts 'n:U:qh' flag; do
	case "${flag}" in
		n) project_name="$OPTARG" ;;
		U) uspex_input_directory="$OPTARG" ;;
		q) quiet=true ;;
		h) print_help; exit 0 ;;
		*) print_usage >&2; exit 1 ;;
	esac
done
shift $((OPTIND - 1))

if [[ -z "$project_name" && $# -gt 0 ]]; then
	project_name="$1"
	shift
fi
if [[ $# -gt 0 ]]; then
	echo "ERROR: unexpected argument(s): $*" >&2
	print_usage >&2
	exit 1
fi
if [[ -z "$project_name" ]]; then
	echo "ERROR: no project name given." >&2
	print_usage >&2
	exit 1
fi
# The same rule as SALSA_WorkFlow_Manager.py: one folder name inside Projects/.
if [[ ! "$project_name" =~ ^[A-Za-z0-9_][A-Za-z0-9._+-]{0,99}$ ]]; then
	echo "ERROR: invalid project name '$project_name': use letters, digits, '_', '-', '.' and '+'" >&2
	echo "       only, starting with a letter, digit or '_', at most 100 characters." >&2
	exit 1
fi

if [[ -z "${SALSA_DIR:-}" ]]; then
	SALSA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	[[ "$quiet" == true ]] || echo "Note: SALSA_DIR is not set; using $SALSA_DIR"
fi
if [[ ! -f "$SALSA_DIR/SALSA_WorkFlow_Manager.py" || ! -f "$SALSA_DIR/data/template_inventory.csv" ]]; then
	echo "ERROR: SALSA_DIR='$SALSA_DIR' is not a SALSA checkout." >&2
	exit 1
fi
export SALSA_DIR

manager_args=(--new-project "$project_name")
if [[ -n "$uspex_input_directory" ]]; then
	if [[ ! -d "$uspex_input_directory" ]]; then
		echo "ERROR: USPEX input directory '$uspex_input_directory' does not exist." >&2
		exit 1
	fi
	manager_args+=(--uspex-input "$uspex_input_directory")
fi

PYTHON="${PYTHON:-python3}"
if [[ "$quiet" == true ]]; then
	"$PYTHON" "$SALSA_DIR/SALSA_WorkFlow_Manager.py" "${manager_args[@]}" > /dev/null
else
	# The manager prints where the project and its log are; the banner goes to
	# the log only.
	"$PYTHON" "$SALSA_DIR/SALSA_WorkFlow_Manager.py" "${manager_args[@]}"
fi
