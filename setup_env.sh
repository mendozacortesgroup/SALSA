#!/bin/bash
# Configure the shell environment SALSA needs.
#
#   ./setup_env.sh                      # set SALSA_DIR only
#   ./setup_env.sh /path/to/vasp/pot    # also set VASP_PP_PATH (stage 3 only)
#   ./setup_env.sh --print              # show the block, change nothing
#
# Appends a marked block to ~/.bashrc. Re-running replaces that block rather
# than adding a duplicate, so it is safe to run as often as you like. Set
# RC_FILE to write somewhere other than ~/.bashrc. A symlinked rc file stays a
# symlink: the file it points to is rewritten in place.

set -euo pipefail

SALSA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RC="${RC_FILE:-$HOME/.bashrc}"
VASP_POT=""
PRINT_ONLY=0

for arg in "$@"; do
    case "$arg" in
        --print) PRINT_ONLY=1 ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        -*)
            echo "ERROR: unknown option '$arg'." >&2
            echo "  usage: $0 [--print] [/path/to/vasp/potentials]" >&2
            exit 1
            ;;
        *)
            if [[ -n "$VASP_POT" ]]; then
                echo "ERROR: more than one pseudopotential directory given" >&2
                echo "       ('$VASP_POT' and '$arg')." >&2
                exit 1
            fi
            VASP_POT="$arg"
            ;;
    esac
done

if [[ -n "$VASP_POT" ]]; then
    if [[ ! -d "$VASP_POT" ]]; then
        echo "ERROR: '$VASP_POT' is not a directory." >&2
        exit 1
    fi
    # Store an absolute path: the value is read from ~/.bashrc in shells whose
    # working directory has nothing to do with where this script was run.
    VASP_POT="$(cd "$VASP_POT" && pwd)"
    # A VASP pseudopotential tree holds per-element subdirectories each with a POTCAR.
    if ! compgen -G "$VASP_POT/*/POTCAR" > /dev/null; then
        echo "WARNING: no */POTCAR found under '$VASP_POT'." >&2
        echo "         Expected a layout like <dir>/Ag/POTCAR, <dir>/Br/POTCAR, ..." >&2
    fi
fi

# Single-quote values for the shell that will source the rc file, so that a
# path containing $, `, " or \ is stored literally ('\'' closes the quote,
# adds a literal ', and reopens it).
shell_quote() {
    local q="'\\''"
    printf "'%s'" "${1//\'/$q}"
}

BLOCK="# >>> SALSA environment >>>
export SALSA_DIR=$(shell_quote "$SALSA_ROOT")"
if [[ -n "$VASP_POT" ]]; then
    BLOCK="$BLOCK
export VASP_PP_PATH=$(shell_quote "$VASP_POT")"
fi
BLOCK="$BLOCK
# <<< SALSA environment <<<"

if [[ $PRINT_ONLY -eq 1 ]]; then
    echo "$BLOCK"
    exit 0
fi

# Remove any previous SALSA block, then append the current one. The new
# content is built in a temporary file and written back through the existing
# path with cat, which keeps a symlinked rc file a symlink and keeps the
# target's inode and permissions (sed -i would replace either with a new file).
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
if grep -q '^# >>> SALSA environment >>>' "$RC" 2>/dev/null; then
    sed '/^# >>> SALSA environment >>>$/,/^# <<< SALSA environment <<<$/d' "$RC" > "$TMP"
    echo "Replaced the existing SALSA block in $RC"
else
    [[ -e "$RC" ]] && cat "$RC" > "$TMP"
    echo "Adding a SALSA block to $RC"
fi

# Deleting the block leaves behind the blank line that separated it, so without
# this every run would add one more. Command substitution strips all trailing
# newlines.
if [[ -s "$TMP" ]]; then
    printf '%s\n' "$(cat "$TMP")" > "$TMP.trim"
    mv "$TMP.trim" "$TMP"
fi
printf '\n%s\n' "$BLOCK" >> "$TMP"
cat "$TMP" > "$RC"

echo
echo "  SALSA_DIR     = $SALSA_ROOT"
[[ -n "$VASP_POT" ]] && echo "  VASP_PP_PATH  = $VASP_POT" \
                     || echo "  VASP_PP_PATH  = (unset - required only for stage 3)"
echo
echo "Run 'source $RC' or open a new shell to apply."
