#!/bin/bash
# Configure the shell environment SALSA needs.
#
#   ./setup_env.sh                      # set SALSA_DIR only
#   ./setup_env.sh /path/to/vasp/pot    # also set VASP_PP_PATH (stage 3 only)
#   ./setup_env.sh --print              # show the block, change nothing
#
# Appends a marked block to ~/.bashrc. Re-running replaces that block rather
# than adding a duplicate, so it is safe to run as often as you like. Before
# changing the file it saves a copy as ~/.bashrc.salsa-backup-<date>-<time>,
# and it refuses to touch a file whose SALSA markers do not pair up. Set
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

# Remove any previous SALSA block, then append the current one. Markers are
# matched ignoring surrounding whitespace (and a DOS line ending). A block is
# replaced only when there is exactly one start and one end marker, in that
# order; anything else (e.g. a start marker whose end was deleted by hand)
# stops the script before the rc file is touched, because deleting "from the
# start marker on" would delete the rest of the file.
START_RE='^[ \t]*# >>> SALSA environment >>>[ \t\r]*$'
END_RE='^[ \t]*# <<< SALSA environment <<<[ \t\r]*$'
TMP="$(mktemp)"
trap 'rm -f "$TMP" "$TMP.trim"' EXIT
if [[ -e "$RC" ]]; then
    markers="$(awk -v s="$START_RE" -v e="$END_RE" '
        $0 ~ s { printf "S%d ", NR } $0 ~ e { printf "E%d ", NR }' "$RC")"
    read -r -a found <<< "$markers"
    if [[ ${#found[@]} -eq 0 ]]; then
        cat "$RC" > "$TMP"
        echo "Adding a SALSA block to $RC"
    elif [[ ${#found[@]} -eq 2 && ${found[0]} == S* && ${found[1]} == E* ]]; then
        awk -v s="$START_RE" -v e="$END_RE" '
            $0 ~ s { skip = 1 } !skip { print } skip && $0 ~ e { skip = 0 }' "$RC" > "$TMP"
        echo "Replacing the existing SALSA block in $RC"
    else
        echo "ERROR: $RC has unmatched or repeated SALSA markers (line numbers: ${found[*]})." >&2
        echo "       Expected one '# >>> SALSA environment >>>' line followed by one" >&2
        echo "       '# <<< SALSA environment <<<' line. Fix the file by hand, then run" >&2
        echo "       this script again. $RC was not changed." >&2
        exit 1
    fi
else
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

if [[ -e "$RC" ]] && cmp -s "$TMP" "$RC"; then
    echo "$RC already has this block; nothing changed."
else
    if [[ -e "$RC" ]]; then
        BACKUP="$RC.salsa-backup-$(date +%Y%m%d-%H%M%S)"
        cp -pL -- "$RC" "$BACKUP"
        echo "Saved the previous version as $BACKUP"
    fi
    # Written back through the existing path with cat, which keeps a symlinked
    # rc file a symlink and keeps the target's inode and permissions.
    cat "$TMP" > "$RC"
fi

echo
echo "  SALSA_DIR     = $SALSA_ROOT"
[[ -n "$VASP_POT" ]] && echo "  VASP_PP_PATH  = $VASP_POT" \
                     || echo "  VASP_PP_PATH  = (unset - required only for stage 3)"
echo
echo "Run 'source $RC' or open a new shell to apply."
