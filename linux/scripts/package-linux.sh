#!/usr/bin/env bash
# Package the Linux install: dist/FlyGD-Wingman-Linux-<version>.tar.gz
#
# Run linux/scripts/build-windows.sh first (it produces dist/Wingman and
# fetches the WebView2 bootstrapper). This adds the native preview helper,
# the installer scripts and the launch wrapper.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
VERSION="$(uv run --no-sync python -c 'import wingman; print(wingman.__version__)')"
NAME="FlyGD-Wingman-Linux-$VERSION"
OUT="dist/$NAME"

[[ -f dist/Wingman/Wingman.exe ]] || { echo "ERROR: run linux/scripts/build-windows.sh first" >&2; exit 1; }
[[ -f packaging/bin/MicrosoftEdgeWebview2Setup.exe ]] ||
  { echo "ERROR: packaging/bin/MicrosoftEdgeWebview2Setup.exe missing" >&2; exit 1; }

make -s -C linux/x11mirror clean wingman-x11mirror

rm -rf "$OUT" && mkdir -p "$OUT/x11mirror"
cp -a dist/Wingman "$OUT/Wingman"
cp packaging/bin/MicrosoftEdgeWebview2Setup.exe "$OUT/"
cp linux/installer/install.sh linux/installer/uninstall.sh \
  linux/installer/steam-launch.sh linux/installer/in-container.sh "$OUT/"
cp linux/x11mirror/wingman-x11mirror linux/x11mirror/wingman-x11mirror.c \
  linux/x11mirror/Makefile linux/x11mirror/wingman-x11mirror.service \
  linux/x11mirror/README.md "$OUT/x11mirror/"
cp linux/installer/README.md "$OUT/README.md"
echo "$VERSION" >"$OUT/VERSION"
chmod +x "$OUT"/*.sh

tar -C dist -czf "dist/$NAME.tar.gz" "$NAME"
rm -rf "$OUT"
echo "Packaged: $ROOT/dist/$NAME.tar.gz ($(du -h "dist/$NAME.tar.gz" | cut -f1))"
