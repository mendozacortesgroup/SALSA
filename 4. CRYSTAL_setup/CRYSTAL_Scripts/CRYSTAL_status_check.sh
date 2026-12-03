#!/bin/bash

# Completed on March 25 2023


print_usage() {
	echo ""
	echo "Usage: CRYSTAL_status_check.sh [input_file(s)] [input_directory(s)]" 
	echo "       CRYSTAL_status_check.sh -f in_file [-k DONE_kw] [-o out_extension] [-s submission_extension] [-i in_extension]"
	echo "       CRYSTAL_status_check.sh -d directory_depth [-p parent_directory] [-k DONE_kw] [-o out_extension] [-s submission_extension] [-i in_extension]"
	echo "       CRYSTAL_status_check.sh -h "
	echo ""
	echo "Statuses: DONE (normal termination: the final 'EEEEEEEEEE TERMINATION' line, or the -k"
	echo "keyword, and no CRYSTAL error), Error ('ERROR **** ... ****' or 'SCF ENDED - TOO MANY"
	echo "CYCLES' in the output), Timed_Out, Running, Stalled (no output change for 2 h),"
	echo "Waiting (input and job script, no output yet), Files_Missing, Nonexistant."
	echo ""
}


help_fmt=" %-25s%s\n"
print_help() {
	print_usage

	echo "positional arguments:"
	printf "$help_fmt" "input_list" "List of files and/or directories to check. If nothing given, look in '.' for files with input extension." 

	echo "optional arguments:"
	printf "$help_fmt" "-f in_file"  "Single input file to check. If this flag is given, -d and -p flags are ignored."
	printf "$help_fmt" "-d directory_depth"  "Directory depth at which to check all statuses."
	printf "$help_fmt" "-p parent_directory" "Directory from which to search at some depth. Default is '.'."
	printf "$help_fmt" "-k DONE_keyword"  "Keyword which, if found in an out file, also indicates the status is DONE. Default is 'TOTAL CPU TIME'."
	printf "$help_fmt" "-o out_extension"  "Extension of CRYSTAL out files. Default is '.out'."
	printf "$help_fmt" "-s submission_extension"  "Extension of CRYSTAL submission files. Default is '.slurm'."
	printf "$help_fmt" "-i in_extension"  "Extension of CRYSTAL input files. Default is '.d12'."
#	printf "$help_fmt" "-e exclude_status"   "Status(es) to exclude in printed results. Use format 'status1|status2' to exclude multiple statuses."
	printf "$help_fmt" "-h" "Print this help message and exit."
	echo ""
}

# default flag values
DONE_kw="TOTAL CPU TIME"
# CRYSTAL ends every run that finishes normally with this line (intermediate
# "EEEEEEEEEE INT_CALC TERMINATION" / "SCF TERMINATION" lines do not match).
# "TOTAL CPU TIME" alone is not enough: some CRYSTAL23 builds never print it.
normal_end_pattern='^ *EEEEEEEEEE TERMINATION'
# CRYSTAL reports fatal errors as " ERROR **** <ROUTINE> **** <message>". Lines
# such as "ERROR ON BORN TENSORS:" in a normal FREQ output do not match.
error_pattern='ERROR \*\*\*\*|SCF ENDED - TOO MANY CYCLES'
submission_extension=".slurm"
out_extension=".out"
in_extension=".d12"

# parse single character flags
# for more info see: stackoverflow.com/a/21128172/7839195
while getopts ':f:d:p:k:o:s:i:h' flag; do
  case "${flag}" in
	f) in_file=$OPTARG
	;;

	d) directory_depth=$OPTARG
	;;

	p) parent_directory=$OPTARG
	;;

	k) DONE_kw=$OPTARG
	;;

	o) out_extension=$OPTARG
	;;

	s) submission_extension=$OPTARG
	;;

	i) in_extension=$OPTARG
	;;

#	e) exclude_status=$OPTARG
#	;;
#
	h) print_help
	exit 0 
	;;
	
	*) print_usage
	exit 1 
	;;
  esac
done

Max () {
	arr=("$@")
	IFS=$'\n'
	echo "${arr[*]}" | sort -nr | head -n1
}

TimeSinceModified () {
	lastModificationSeconds=$(date -r "$1" +%s)
	currentSeconds=$(date +%s)
	echo $((currentSeconds - lastModificationSeconds))
}	


CheckStatus () {
	infile="$1"
	base="${infile%.d[0-9]*}"
	outfile="${base}${out_extension}"
	subfile="${base}${submission_extension}"
	# propagate.py's instantiate_Step*.sh scripts name the job script
	# submission.slurm; accept it when <name>.slurm does not exist.
	if [[ ! -f "$subfile" && -f "$(dirname "$infile")/submission${submission_extension}" ]]; then
		subfile="$(dirname "$infile")/submission${submission_extension}"
	fi

	if [[ ! -f "$outfile" ]]; then
		if [[ ! -f "$infile" || ! -f "$subfile" ]]; then
			status="Files_Missing"
		else
			status="Waiting"
		fi
	elif grep -qE -- "$error_pattern" "$outfile"; then
		status="Error"
	elif grep -qE -- "$normal_end_pattern" "$outfile" || grep -q -- "$DONE_kw" "$outfile"; then
		status="DONE"
	else
		timed_out_str="TIME LIMIT"
		timesincemod=$(TimeSinceModified "$outfile")
		haltedthresh=7200
		if tail -n 1 "$outfile" | grep -q -- "$timed_out_str"; then
			status="Timed_Out"
		elif [[ $timesincemod -gt $haltedthresh ]]; then
			status="Stalled"
		else
			status="Running"
		fi
	fi

	echo "$status"
}

# -------------------------------------------------------------------------------------------------------------------
# End of functions
# -------------------------------------------------------------------------------------------------------------------

in_list=()
if [[ -n "${in_file:-}" ]]; then
	in_list=( "$in_file" )
elif [[ -n "${directory_depth:-}" ]]; then
	if [[ -n "${parent_directory:-}" ]]; then
		cd "$parent_directory" || exit 1
	fi
	while IFS= read -r -d '' f; do
		in_list+=( "$f" )
	done < <(find . -mindepth "$((directory_depth + 1))" -maxdepth "$((directory_depth + 1))" -type f -name "*${in_extension}" -print0 | sort -z)
else
	shift $((OPTIND - 1))
	if [[ $# -eq 0 ]]; then
		set -- .
	fi
	for f in "$@"; do
		if [[ -d "$f" ]]; then
			while IFS= read -r -d '' g; do
				in_list+=( "$g" )
			done < <(find "$f" -mindepth 1 -maxdepth 1 -type f -name "*${in_extension}" -print0 | sort -z)
		else
			in_list+=( "$f" )
		fi
	done
fi

if [[ ${#in_list[@]} -eq 0 ]]; then
	echo "No *${in_extension} input files found." >&2
	exit 1
fi

max_in_length=$(( $(printf "%s\n" "${in_list[@]}" | wc -L) + 2 ))
printout_fmt=" %-${max_in_length}s%s\n"

for f in "${in_list[@]}"; do
	if [[ -f "$f" ]]; then
		status=$(CheckStatus "$f")
	else
		status=Nonexistant
	fi
	printf "$printout_fmt" "$f" "$status"
done
