#!/usr/bin/env bash
set -euo pipefail

commit=42cbc83f66aa49f6709e74e241606cb900ef0e9d # v1.6.0

if [[ $# != 2 ]]; then
    printf 'Usage: %s <gSlapper-checkout> <output-directory>\n' "$0" >&2
    exit 2
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
checkout=$(realpath -- "$1")
output=$(realpath -m -- "$2")

for tool in git meson ninja patch pkg-config tar; do
    command -v "$tool" >/dev/null || { printf 'Missing build tool: %s\n' "$tool" >&2; exit 1; }
done
pkg-config --exists libsystemd || { printf 'Missing libsystemd development files.\n' >&2; exit 1; }
# Replacement refs could substitute other content for the pinned commit.
upstream=(git --no-replace-objects -C "$checkout")
if [[ $("${upstream[@]}" rev-parse --verify --quiet 'HEAD^{commit}') != "$commit" ]]; then
    printf '%s is not checked out at gSlapper v1.6.0 (%s).\n' "$checkout" "$commit" >&2
    exit 1
fi
if [[ -e $output && ! -d $output ]] || [[ -n $(ls -A -- "$output" 2>/dev/null) ]]; then
    printf '%s is not an empty directory. Choose a new output directory.\n' "$output" >&2
    exit 1
fi

# Export the commit so local edits and build files in the checkout are left out.
mkdir -p -- "$output/source"
"${upstream[@]}" archive "$commit" | tar -x -C "$output/source"
patch --directory "$output/source" --strip 1 --fuzz 0 --forward < "$root/qsw-exact.patch"

meson setup --buildtype=release --wrap-mode=nodownload "$output/build" "$output/source"
ninja -C "$output/build" -j2 gslapper
install -m 755 -- "$output/build/gslapper" "$output/gslapper-qsw"
printf 'Built %s\n' "$output/gslapper-qsw"
