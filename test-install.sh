#!/usr/bin/env bash
# Install dotfiles into a throwaway HOME, as if on a clean machine.
#
# Tests the git index (committed + staged files), i.e. what a fresh clone would
# contain after the next commit. Untracked and unstaged changes are not tested.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
test_home=$(mktemp -d -t test_home.XXXXXX)
trap 'rm -rf "$test_home"' EXIT

git -C "$repo" checkout-index --all --prefix="$test_home/.Machinefiles/"

# env -i: nothing from the current session may leak into the installation
env -i HOME="$test_home" PATH="$PATH" LANG=C \
    make --no-print-directory -C "$test_home/.Machinefiles" install-dotfiles

# Stow does not look inside directories it links as a whole, so check them here.
# Absolute links may work on this machine but break on another one.
bad=$(find "$test_home" -type l \( -lname '/*' -o -xtype l \) -printf '%P -> %l\n')
if [[ -n $bad ]]; then
    printf '\nFAIL: absolute or broken symlinks:\n%s\n' "$bad" >&2
    exit 1
fi

printf '\nOK: dotfiles install cleanly\n'
