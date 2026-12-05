#!/usr/bin/env bash
# Wrap the one-file Linux program (dist/legalprivacy-launch, from PyInstaller) in an AppImage.
#   packaging/linux/build-appimage.sh dist/legalprivacy-launch dist/legalprivacy-x86_64.AppImage [appimagetool]
set -euo pipefail
BIN=${1:?program}; OUT=${2:?output}; TOOL=${3:-appimagetool}
HERE=$(cd "$(dirname "$0")" && pwd)
APPDIR=$(mktemp -d)/legalprivacy.AppDir
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/128x128/apps"
install -m 0755 "$BIN" "$APPDIR/usr/bin/legalprivacy"
install -m 0755 "$HERE/AppRun" "$APPDIR/AppRun"
install -m 0644 "$HERE/legalprivacy.desktop" "$APPDIR/legalprivacy.desktop"
install -m 0644 "$HERE/legalprivacy.desktop" "$APPDIR/usr/share/applications/legalprivacy.desktop"
install -m 0644 "$HERE/legalprivacy.png" "$APPDIR/legalprivacy.png"
install -m 0644 "$HERE/legalprivacy.png" "$APPDIR/usr/share/icons/hicolor/128x128/apps/legalprivacy.png"
ln -s legalprivacy.png "$APPDIR/.DirIcon"
# --appimage-extract-and-run: works where FUSE is missing (CI runners, containers)
ARCH=x86_64 "$TOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$OUT"
chmod +x "$OUT"
echo "Built $OUT"
