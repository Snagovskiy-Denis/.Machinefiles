#!/usr/bin/env bash
# Test setup-credstore.sh with dummy secrets in a throwaway home.
#
# The real HOME is never reassigned: only child processes get HOME="$test_home".
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
script=$repo/setup-credstore.sh
test_home=$(mktemp -d /tmp/test_home.XXXXXX)

cleanup() {
    if [[ ! $test_home =~ ^/tmp/test_home\.[A-Za-z0-9]{6}$ || $test_home == "$HOME" ]]; then
        printf 'refusing to delete: %s\n' "$test_home" >&2
        exit 1
    fi
    in_test_home gpgconf --kill all || true
    in_test_home gpgconf --remove-socketdir 2>/dev/null || true
    rm -rf -- "$test_home"
}
trap cleanup EXIT

# env -i: PASSWORD_STORE_DIR, GNUPGHOME etc. of the real session must not leak in
in_test_home() { env -i HOME="$test_home" PATH="${test_path:-$PATH}" LANG=C "$@"; }

fail() { printf 'FAIL: %s\n' "$1" >&2; exit 1; }

# expect CODE ARGS...: run the script and check its exit code
expect() {
    local want=$1 got=0
    shift
    in_test_home "$BASH" "$script" "$@" >>"$test_home/output" 2>&1 || got=$?
    [[ $got -eq $want ]] || { cat "$test_home/output" >&2; fail "'$*' returned $got, expected $want"; }
    printf 'ok: exit %s for: %s\n' "$want" "$*"
}

# expect_value FILE NAME VALUE: decrypt in the same way as crontab does
expect_value() {
    local got
    got=$(in_test_home systemd-creds --user decrypt --name="$2" "$store/$1" - | od -An -c)
    [[ $got == "$(printf '%s' "$3" | od -An -c)" ]] || fail "wrong value in $1"
    printf 'ok: value of %s\n' "$1"
}

store=$test_home/.config/credstore.encrypted
dummy_pass='dummy-PASS $x "q" \n %s'
dummy_login='dummy-login@example.com'

# Missing dependencies: checked first, as on a fresh machine
mkdir "$test_home/empty"
test_path=$test_home/empty expect 6 dummy.com 1

mkdir -m 700 "$test_home/.gnupg"
in_test_home gpg --batch --quiet --passphrase '' --quick-gen-key dummy@example.com default default never 2>/dev/null
in_test_home pass init dummy@example.com >/dev/null
insert() { in_test_home pass insert --multiline "$1" >/dev/null; }
printf '%s\n%s\n\ntrailing \nfifth\n' "$dummy_pass" "$dummy_login" | insert dummy.com
printf 'nested\n' | insert web/nested.org

expect 0 dummy.com 1
expect 0 dummy.com 2
expect 0 dummy.com 5
expect 0 web/nested.org 1
expect_value dummy-pass dummy "$dummy_pass"
expect_value dummy-login dummy "$dummy_login"
expect_value dummy-line5 dummy fifth
expect_value nested-pass nested nested

before=$(sha256sum "$store"/*)
expect 2 dummy.com 1
expect 1
expect 1 dummy.com
expect 1 dummy.com 0
expect 1 dummy.com x
expect 3 missing.com 1
expect 3 web 1  # a directory, not an entry
printf 'garbage' > "$test_home/.password-store/broken.com.gpg"
expect 3 broken.com 1  # gpg itself exits with 2 here
expect 4 dummy.com 3
expect 4 dummy.com 4
expect 4 dummy.com 99

printf 'other\n' | insert other.com
mkdir "$test_home/stub"
printf '#!/bin/sh\nexit 2\n' > "$test_home/stub/systemd-creds"
chmod +x "$test_home/stub/systemd-creds"
test_path=$test_home/stub:$PATH expect 5 other.com 1

[[ $(sha256sum "$store"/*) == "$before" ]] || fail 'a failed run changed the credstore'
[[ -z $(find "$store" -name '.setup.*') ]] || fail 'temporary files left behind'
for value in "$dummy_pass" "$dummy_login"; do
    ! grep -qF -- "$value" "$test_home/output" || fail 'a secret was printed'
done

printf '\nOK: setup-credstore works\n'
