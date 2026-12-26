#!/usr/bin/env bash
# Copy one line of a pass entry into an encrypted credential for cron jobs.
#
# Usage: setup-credstore.sh PASS_ENTRY LINE
#   setup-credstore.sh cronometer.com 1  ->  cronometer-pass
#   setup-credstore.sh cronometer.com 2  ->  cronometer-login
#   any other line N                     ->  cronometer-lineN
#
# Exit codes:
#   0  created
#   1  general error, including wrong arguments
#   2  the credential already exists, it was not touched
#   3  pass did not return the entry
#   4  the line is empty or ends with whitespace
#   5  encryption failed
#   6  a dependency is not installed
set +x  # never trace: values would be printed
set -Eeuo pipefail
trap 'exit 1' ERR  # commands may fail with 2-6 too, do not let their codes out

die() {
    printf 'error: %s\n' "$2" >&2
    exit "$1"
}

[[ $# -eq 2 && -n $1 && $2 =~ ^[1-9][0-9]*$ ]] || die 1 "usage: ${0##*/} PASS_ENTRY LINE"
entry=$1
line=$2

for command in pass gpg systemd-creds; do
    command -v "$command" >/dev/null || die 6 "$command is not installed"
done

name=${entry##*/}
name=${name%.*}
[[ -n $name ]] || die 1 "cannot make a credential name from '$entry'"

case $line in
    1) file=$name-pass ;;
    2) file=$name-login ;;
    *) file=$name-line$line ;;
esac

store=$HOME/.config/credstore.encrypted
target=$store/$file
[[ ! -e $target && ! -L $target ]] || die 2 "$file already exists"

# For a directory `pass show` prints a listing and succeeds, so look for the file.
[[ -f ${PASSWORD_STORE_DIR:-$HOME/.password-store}/$entry.gpg ]] || die 3 "no '$entry' in pass"

declare +x value  # not exported, even if the caller has such a variable
value=$(pass show -- "$entry" | sed -n "${line}p") || die 3 "pass failed to show '$entry'"
[[ -n $value ]] || die 4 "line $line of '$entry' is empty"
[[ $value != *[[:space:]] ]] || die 4 "line $line of '$entry' ends with whitespace"

mkdir -p "$store"
tmp=$(mktemp -d "$store/.setup.XXXXXX")
trap 'rm -rf "$tmp"' EXIT

# printf is a shell builtin, so the value is not visible in the process list
printf '%s' "$value" | systemd-creds --user encrypt --name="$name" - "$tmp/credential" \
    || die 5 "failed to encrypt $file"

# Unlike mv, ln never replaces a file that has appeared in the meantime
if ! ln -T "$tmp/credential" "$target" 2>/dev/null; then
    [[ ! -e $target ]] || die 2 "$file already exists"
    die 1 "cannot write $target"
fi
printf 'created: %s (--name=%s)\n' "$file" "$name"
