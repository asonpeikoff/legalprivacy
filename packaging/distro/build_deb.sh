#!/bin/sh
# Build the official-archive style Debian package (source, and a binary to test) from committed files.
#   MAINT="Name <address>" packaging/distro/build_deb.sh [ref] [output folder]
# Needs: build-essential debhelper dh-python lintian devscripts
set -eu
here=$(cd "$(dirname "$0")" && pwd); ref=${1:-HEAD}; out=${2:-$here/../../dist/debian}
: "${MAINT:?set MAINT to \"Name <address>\": it is published in the package}"
mkdir -p "$out"; out=$(cd "$out" && pwd)
orig=$(python3 "$here/make_source.py" --ref "$ref" --out "$out")
ver=$(basename "$orig" | sed 's/^legalprivacy_//; s/\.orig\.tar\.xz$//')
rm -rf "$out/legalprivacy-$ver"; tar -C "$out" -xf "$orig"; cd "$out/legalprivacy-$ver"
cp -r "$here/debian" debian
mkdir debian/bin; cp "$here/legalprivacy.sh" debian/bin/legalprivacy; chmod +x debian/bin/legalprivacy
cp "$here/legalprivacy.1" "$here/legalprivacy@.service" debian/
sed -i "s|@MAINTAINER@|$MAINT|" debian/control
cat > debian/changelog <<EOF
legalprivacy ($ver-1) unstable; urgency=medium

  * Initial release. (Closes: #${ITP:-nnnn})

 -- $MAINT  $(date -R)
EOF
dpkg-buildpackage -us -uc -d
cd "$out"; lintian --profile debian --display-info ./*.changes || true
