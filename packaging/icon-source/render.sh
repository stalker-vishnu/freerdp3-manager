#!/bin/sh
# Regenerate freerdp3_manager/icons/ from the SVG sources (needs rsvg-convert from librsvg).
# 16 px uses a simplified pixel-aligned drawing; the other sizes use the main one.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out="$here/../../freerdp3_manager/icons"
for s in 16 22 24 32 48 64 128 256; do
    src="$here/freerdp3-manager.svg"
    [ "$s" = 16 ] && src="$here/freerdp3-manager-16.svg"
    rsvg-convert -w "$s" -h "$s" "$src" -o "$out/freerdp3-manager-$s.png"
done
cp "$here/freerdp3-manager.svg" "$out/freerdp3-manager.svg"
