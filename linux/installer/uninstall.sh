#!/usr/bin/env bash
# Remove FlyGD Wingman's Linux install (see install.sh).
#
#   uninstall.sh           remove the app, helper and launch wrapper
#   uninstall.sh --purge   also delete Wingman's settings in EVE's prefix
#
# The WebView2 runtime stays: other programs in the prefix may use it.
set -euo pipefail

DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
INFO="$DIR/install-info"
[[ -f $INFO ]] || { echo "ERROR: $INFO not found; nothing to uninstall here" >&2; exit 1; }
get() { sed -n "s/^$1=//p" "$INFO"; }
PFX="$(get prefix)"
APP_DIR="$(get app_dir)"

if pgrep -f 'FlyGD Wingman.Wingman\.exe' >/dev/null 2>&1; then
  echo "ERROR: Wingman is running. Quit it from its tray icon first." >&2
  exit 1
fi

case "$APP_DIR" in
*/drive_c/users/steamuser/AppData/Local/Programs/FlyGD\ Wingman) rm -rf "$APP_DIR" ;;
*) echo "ERROR: unexpected app path in $INFO: $APP_DIR" >&2; exit 1 ;;
esac
if [[ ${1:-} == --purge ]]; then
  rm -rf "$PFX/drive_c/users/steamuser/AppData/Local/FlyGD Wingman"
fi

systemctl --user disable --now wingman-x11mirror.service >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/wingman-x11mirror.service" "$HOME/.local/bin/wingman-x11mirror"
systemctl --user daemon-reload >/dev/null 2>&1 || true

rm -rf "$DIR"
echo "Removed. Clear EVE's Launch Options in Steam (Properties > General)."
