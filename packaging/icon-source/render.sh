#!/bin/sh
# Regenerate freerdp3_manager/icons/ from antenna.png (needs ImageMagick 7).
# Transparent margins are trimmed so the dish fills the icon; the result is centred on a square.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out="$here/../../freerdp3_manager/icons"
for s in 16 22 24 32 48 64 128 256; do
    magick "$here/antenna.png" -trim +repage -resize "${s}x${s}" -background none \
        -gravity center -extent "${s}x${s}" -strip "PNG32:$out/freerdp3-manager-$s.png"
done
