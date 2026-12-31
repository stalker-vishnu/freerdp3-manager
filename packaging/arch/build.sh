#!/bin/sh
# Build the Arch package from the current state of the source tree.
#   ./build.sh            -> freerdp3-manager-<ver>-<rel>-any.pkg.tar.zst in this directory
# Install:  sudo pacman -U freerdp3-manager-*.pkg.tar.zst
set -eu

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
name=freerdp3-manager

ver=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$root/freerdp3_manager/__init__.py")
pkgver=$(sed -n 's/^pkgver=//p' "$here/PKGBUILD")
if [ "$ver" != "$pkgver" ]; then
    echo "Version mismatch: __init__.py=$ver, PKGBUILD pkgver=$pkgver" >&2
    exit 1
fi

tarball="$here/$name-$ver.tar.gz"
tar -C "$root" \
    --exclude='__pycache__' --exclude='*.pyc' \
    --transform "s,^,$name-$ver/," \
    -czf "$tarball" freerdp3_manager README.md LICENSE

sum=$(sha256sum "$tarball" | cut -d' ' -f1)
sed -i "s/^sha256sums=.*/sha256sums=('$sum')/" "$here/PKGBUILD"

cd "$here"
makepkg -f --cleanbuild
command -v namcap >/dev/null && namcap PKGBUILD ./$name-$ver-*.pkg.tar.zst || true
