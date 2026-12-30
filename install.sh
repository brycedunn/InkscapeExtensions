#!/usr/bin/env bash
# ./install.sh                crosshatch fill + offset series
# ./install.sh --silhouette   also inkscape-silhouette with the Cameo 5 Alpha changes
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dest="${INKSCAPE_EXT_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/inkscape/extensions}"
mkdir -p "$dest"
cp "$here"/extensions/* "$dest"/

if [ "${1:-}" = "--silhouette" ]; then
    sha=740fbf528654f1b64852d07e6ac717c0e80383d5
    tmp="$(mktemp -d)"
    curl -fsSL "https://github.com/fablabnbg/inkscape-silhouette/archive/$sha.zip" -o "$tmp/up.zip"
    unzip -q "$tmp/up.zip" -d "$tmp"
    src="$tmp/inkscape-silhouette-$sha"
    cp -r "$src"/sendto_silhouette.* "$src"/silhouette_multi.* "$src"/render_silhouette_regmarks.* "$src"/silhouette "$dest"/
    cp "$here"/cameo5-alpha/files/silhouette/*.py "$dest"/silhouette/
    rm -rf "$tmp"
fi
echo "Installed to $dest. Restart Inkscape."
