#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ! $1 =~ ^(v[0-9]+\.[0-9]+\.[0-9]+|dev-[0-9a-f]{12})$ ]]; then
    printf 'Usage: %s <vMAJOR.MINOR.PATCH|dev-12hex> <output-directory>\n' "$0" >&2
    exit 2
fi
if [[ $(uname -m) != x86_64 ]]; then
    printf 'Build the x86_64 AppImage on an x86_64 Linux host.\n' >&2
    exit 2
fi

version=$1
mkdir -p -- "$2"
output=$(realpath -- "$2")
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
appdir=$work/AppDir
payload=$appdir/payload

download() {
    local url=$1 target=$2 digest=$3
    curl --fail --silent --show-error --location --retry 3 --retry-max-time 90 --max-time 45 \
        --output "$target" "$url"
    printf '%s  %s\n' "$digest" "$target" | sha256sum --check
}

download https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage \
    "$work/appimagetool" ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
runtime_revision=dd6cebedcbddde9c82f89b011e8e1d40b6e43868
download https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
    "$work/runtime" 2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
mkdir -p -- "$appdir/usr/share/licenses/type2-runtime"
download "https://raw.githubusercontent.com/AppImage/type2-runtime/$runtime_revision/LICENSE" \
    "$appdir/usr/share/licenses/type2-runtime/LICENSE" aa154fc9070614bbe7921f89db11efd1dba7a1f3a41685958110e2230f9c0ca1
printf 'Source and build recipe for the embedded AppImage runtime\nhttps://github.com/AppImage/type2-runtime/tree/%s\n' \
    "$runtime_revision" > "$appdir/usr/share/licenses/type2-runtime/SOURCE"
chmod +x -- "$work/appimagetool"

install -D -m 755 -- "$root/bin/quickshell-wallpaper" "$payload/bin/quickshell-wallpaper"
install -D -m 644 -- "$root/LICENSE" "$payload/LICENSE"
install -D -m 644 -- "$root/hypr/wallpaper.lua" "$payload/hypr/wallpaper.lua"
install -D -m 644 -t "$payload/backend" -- "$root"/backend/*.py
install -D -m 644 -t "$payload/quickshell/wallpaper" -- "$root"/quickshell/wallpaper/*.{qml,js}
(
    cd -- "$payload"
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d ' ' -f 1
) > "$appdir/payload.sha256"
install -m 755 -- "$root/packaging/appimage/AppRun" "$appdir/AppRun"
install -m 644 -- "$root/packaging/appimage/quickshell-wallpaper."{desktop,xpm} "$appdir/"

asset=quickshell-wallpaper-$version-x86_64.AppImage
ARCH=x86_64 VERSION="${version#v}" "$work/appimagetool" --appimage-extract-and-run \
    --no-appstream --runtime-file "$work/runtime" "$appdir" "$work/$asset"
(cd -- "$work" && sha256sum -- "$asset") > "$work/$asset.sha256"
install -m 755 -- "$work/$asset" "$output/$asset"
install -m 644 -- "$work/$asset.sha256" "$output/$asset.sha256"
