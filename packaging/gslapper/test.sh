#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    printf 'Usage: %s <build.sh-output-directory>\n' "$0" >&2
    exit 2
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
output=$(realpath -- "$1")
build=$output/build
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

pass() {
    printf 'ok: %s\n' "$*"
}

[[ -x $output/gslapper-qsw ]] || fail "$output has no gslapper-qsw. Run build.sh first"

# Upstream tests, unchanged.
ninja -C "$build" -j2 test-output-description test-watch-list test-holder-args >"$work/ninja.log" ||
    { cat -- "$work/ninja.log"; fail 'upstream tests do not build'; }
meson test -C "$build" --no-rebuild --print-errorlogs output-description watch-list-injection holder-args

# Handler tests. The unpatched copy checks that they catch the upstream behavior.
cp -R -- "$output/source" "$work/stock"
patch --directory "$work/stock" --strip 1 --fuzz 0 --reverse --silent < "$root/qsw-exact.patch"
read -ra libraries <<< "$(pkg-config --cflags --libs wayland-client wayland-egl egl gstreamer-1.0 \
    gstreamer-video-1.0 gstreamer-gl-1.0 libsystemd)"

compile_cases() {
    local source=$1 target=$2
    shift 2
    local sources=() name
    for name in output_metadata process_utils glad cflogprinter ipc state cache scaling transition playlist; do
        sources+=("$source/src/$name.c")
    done
    cc -w -g -DHAVE_SYSTEMD "$@" -I "$source/src" -I "$source/inc" -I "$build/libprotocols.a.p" \
        -o "$target" "$root/tests/test_qsw_exact.c" "${sources[@]}" "$build/libprotocols.a" \
        "${libraries[@]}" -ldl -lm -pthread
}
compile_cases "$output/source" "$work/patched-cases"
compile_cases "$work/stock" "$work/stock-cases" -DQSW_STOCK

# Each case gets its own empty home, so none can read or change the user's files.
run_case() {
    local home
    home=$(mktemp -d -p "$work")
    (cd -- "$home" && timeout 20 env -u XDG_STATE_HOME -u NOTIFY_SOCKET HOME="$home" "$1" "$2") >"$work/log" 2>&1
}

mapfile -t cases < <("$work/patched-cases")
((${#cases[@]} == 23)) || fail "expected 23 cases, found ${#cases[@]}"
for name in "${cases[@]}"; do
    run_case "$work/patched-cases" "$name" || { cat -- "$work/log"; fail "$name"; }
    pass "$name"
done
for name in overlap longer-selector description-selector missing-name replug replug-after-close \
    watch-lists keeps-saved-state; do
    status=0
    run_case "$work/stock-cases" "$name" || status=$?
    # A failed check exits with 1. Any other status means the case did not run.
    if [[ $status != 1 ]] || ! grep -q '^line [0-9]*: ' "$work/log"; then
        cat -- "$work/log"
        fail "$name should fail a check on unpatched gSlapper (status $status)"
    fi
    pass "$name fails on unpatched gSlapper"
done

for name in "${cases[@]}"; do
    [[ $name == stock-* ]] || continue
    run_case "$work/stock-cases" "$name" || { cat -- "$work/log"; fail "$name on unpatched gSlapper"; }
    pass "$name on unpatched gSlapper"
done

# Command line. A fake pidof records process checks, and no compositor is reachable.
mkdir -- "$work/bin" "$work/home" "$work/runtime"
printf '#!/bin/sh\necho called >> "%s"\nexit 1\n' "$work/pidof.log" > "$work/bin/pidof"
chmod +x -- "$work/bin/pidof"
player() {
    timeout 20 env -u WAYLAND_SOCKET PATH="$work/bin:$PATH" HOME="$work/home" \
        XDG_STATE_HOME="$work/state" XDG_RUNTIME_DIR="$work/runtime" WAYLAND_DISPLAY=absent \
        "$output/gslapper-qsw" "$@"
}

player --qsw-capabilities >"$work/marker" 2>"$work/errors" || fail 'capability probe failed'
printf 'qsw-exact-v1\n' | cmp - "$work/marker" || fail 'capability marker differs'
[[ ! -s $work/errors && ! -e $work/pidof.log ]] || fail 'capability probe checked processes or printed errors'
pass 'capability marker'

expect_error() {
    local message=$1 status=0
    shift
    player "$@" >"$work/log" 2>&1 || status=$?
    if [[ $status != 1 ]] || ! grep -qF -- "$message" "$work/log"; then
        cat -- "$work/log"
        fail "expected '$message' from: $*"
    fi
    pass "'$message' from: $*"
}
for selector in '' '*' 'DP-*' all All ALL; do
    expect_error 'needs one connector name' --qsw-exact "$selector" /video.mp4
done
expect_error 'needs one connector name' --qsw-exact /video.mp4
expect_error 'needs one connector name' --qsw-exact DP-1 DP-2 /video.mp4
for option in --restore --save-state --auto-stop; do
    expect_error 'cannot be used with' --qsw-exact "$option" DP-1 /video.mp4
done
# A valid selector, and a wildcard without the flag, both get as far as Wayland.
expect_error 'Unable to connect to the compositor' --qsw-exact --no-save-state DP-1 /video.mp4
expect_error 'Unable to connect to the compositor' --no-save-state '*' /video.mp4
# Listing outputs wins over exact mode in both argument orders, so it needs no connector.
expect_error 'Unable to connect to the compositor' --qsw-exact -d
expect_error 'Unable to connect to the compositor' -d --qsw-exact
[[ -s $work/pidof.log ]] || fail 'the fake pidof was never used, so the probe check proves nothing'

readelf -d "$output/gslapper-qsw" >"$work/dynamic"
grep -q 'NEEDED.*libsystemd' "$work/dynamic" || fail 'gslapper-qsw is not linked to libsystemd'
pass 'linked to libsystemd'
