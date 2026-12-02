#!/usr/bin/env bash
# Install FlyGD Wingman for EVE Online on Linux (Steam + Proton).
#
#   ./install.sh            install or update
#   ./uninstall.sh          remove (installed alongside, see below)
#
# What it does:
#   1. copies the Windows app folder into EVE's Proton prefix, at the path
#      the Windows installer uses (%LOCALAPPDATA%\Programs\FlyGD Wingman);
#   2. installs the WebView2 runtime into that prefix if it is missing;
#   3. installs wingman-x11mirror (live previews) as a systemd user service;
#   4. installs the Steam launch wrapper and prints the launch option to
#      paste into EVE's Properties.
# EVE must have been started once through Steam (so its prefix exists) and
# must not be running while this runs.
set -euo pipefail

PKG="$(cd "$(dirname "$0")" && pwd)"
EVE_APPID=8500
say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# --- Steam layout -----------------------------------------------------------
# Every path below is a host path. Flatpak Steam's own ~/.var/app directory is
# also mounted at that same path inside its sandbox, so the same strings work
# for the launch option, for Proton, and for this script.
FLATPAK_HOME="$HOME/.var/app/com.valvesoftware.Steam"
if [[ -d "$FLATPAK_HOME/.local/share/Steam/steamapps/compatdata/$EVE_APPID" ]]; then
  STEAM_KIND=flatpak
  STEAM_HOME="$FLATPAK_HOME"
  STEAM="$FLATPAK_HOME/.local/share/Steam"
else
  STEAM_KIND=native
  STEAM_HOME="$HOME"
  STEAM=""
  for d in "$HOME/.local/share/Steam" "$HOME/.steam/steam" "$HOME/.steam/debian-installation"; do
    if [[ -d "$d/steamapps/compatdata/$EVE_APPID" ]]; then STEAM="$(readlink -f "$d")"; break; fi
  done
  [[ -n $STEAM ]] || die "EVE's Proton prefix was not found. Start EVE once through Steam, then run this again."
fi
# WINGMAN_COMPAT points at another compatdata directory, for testing an
# install in a throwaway prefix instead of EVE's.
COMPAT="${WINGMAN_COMPAT:-$STEAM/steamapps/compatdata/$EVE_APPID}"
PFX="$COMPAT/pfx"
[[ -d "$PFX/drive_c" ]] || die "EVE's prefix at $PFX is incomplete. Start EVE once through Steam first."

# The Proton EVE last ran with: config_info's second line is a path inside
# it (…/files/share/fonts/).
PROTON_DIR="$(sed -n 2p "$COMPAT/config_info" 2>/dev/null | sed 's|/files/.*||')"
# Flatpak Steam may record it as the sandbox sees it ($HOME there is the app
# directory); map that to the host path, which is valid in both places.
if [[ $STEAM_KIND == flatpak ]]; then
  PROTON_DIR="${PROTON_DIR/#$HOME\/.local\/share\/Steam/$STEAM}"
fi
[[ -n $PROTON_DIR && -f "$PROTON_DIR/proton" ]] ||
  die "could not work out which Proton EVE uses (from $COMPAT/config_info)"

INSTALL_DIR="$STEAM_HOME/.local/share/flygd-wingman"
APP_DIR="$PFX/drive_c/users/steamuser/AppData/Local/Programs/FlyGD Wingman"

if pgrep -f 'exefile\.exe|evelauncher\.exe|FlyGD Wingman.Wingman\.exe' >/dev/null 2>&1; then
  die "EVE or Wingman is running. Close them (and let Steam show EVE as stopped), then run this again."
fi

# Run a Windows program in EVE's prefix. Only safe while EVE is NOT running:
# this is a separate Proton session with its own wineserver.
in_prefix() {
  local runner="STEAM_COMPAT_DATA_PATH='$COMPAT' STEAM_COMPAT_CLIENT_INSTALL_PATH='$STEAM' WINEDEBUG=-all python3 '$PROTON_DIR/proton' run $*"
  if [[ $STEAM_KIND == flatpak ]]; then
    flatpak run --command=sh com.valvesoftware.Steam -c "$runner"
  else
    sh -c "$runner"
  fi
}

say "Steam:   $STEAM_KIND ($STEAM)"
say "Prefix:  $PFX"
say "Proton:  $PROTON_DIR"

# --- 1. The app -------------------------------------------------------------
[[ -f "$PKG/Wingman/Wingman.exe" ]] || die "Wingman/Wingman.exe missing from this package"
say "Installing Wingman into EVE's prefix..."
rm -rf "$APP_DIR.new"
mkdir -p "$(dirname "$APP_DIR")"
cp -a "$PKG/Wingman" "$APP_DIR.new"
rm -rf "$APP_DIR"
mv "$APP_DIR.new" "$APP_DIR"

# --- 2. WebView2 ------------------------------------------------------------
# Same detection as installer.iss / ui/preflight.py: the Evergreen runtime's
# client key records its version under `pv`.
webview2_present() {
  grep -A8 -i -F 'EdgeUpdate\\Clients\\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}]' \
    "$PFX/system.reg" "$PFX/user.reg" 2>/dev/null | grep -q -E '"pv"="[1-9]'
}
if webview2_present; then
  say "WebView2 runtime already installed."
else
  say "Installing the WebView2 runtime (Microsoft's bootstrapper downloads it)..."
  # Run from the prefix's own temp folder: a package unpacked under a long
  # path can exceed Windows' 260-character limit ("file not found").
  mkdir -p "$PFX/drive_c/windows/temp"
  cp "$PKG/MicrosoftEdgeWebview2Setup.exe" "$PFX/drive_c/windows/temp/"
  in_prefix "'C:\\windows\\temp\\MicrosoftEdgeWebview2Setup.exe'" /silent /install || true
  rm -f "$PFX/drive_c/windows/temp/MicrosoftEdgeWebview2Setup.exe"
  webview2_present || die "the WebView2 runtime did not install; Wingman's window would stay blank"
fi

# --- 3. Live preview helper -------------------------------------------------
say "Installing the live preview helper..."
install -Dm755 "$PKG/x11mirror/wingman-x11mirror" "$HOME/.local/bin/wingman-x11mirror"
install -Dm644 "$PKG/x11mirror/wingman-x11mirror.service" "$HOME/.config/systemd/user/wingman-x11mirror.service"
if systemctl --user daemon-reload 2>/dev/null; then
  systemctl --user enable --now wingman-x11mirror.service >/dev/null 2>&1 ||
    say "  (could not start the service; run: systemctl --user enable --now wingman-x11mirror)"
  systemctl --user restart wingman-x11mirror.service >/dev/null 2>&1 || true
else
  say "  (no systemd user session; start ~/.local/bin/wingman-x11mirror yourself)"
fi

# --- 4. Launch wrapper ------------------------------------------------------
mkdir -p "$INSTALL_DIR"
install -m755 "$PKG/steam-launch.sh" "$PKG/in-container.sh" "$PKG/uninstall.sh" "$INSTALL_DIR/"
cat >"$INSTALL_DIR/install-info" <<EOF
steam_kind=$STEAM_KIND
prefix=$PFX
app_dir=$APP_DIR
installed=$(date -u +%Y-%m-%dT%H:%M:%SZ)
version=$(cat "$PKG/VERSION" 2>/dev/null || echo unknown)
EOF

say ""
say "Done. One manual step: in Steam, right-click EVE Online > Properties >"
say "General > Launch Options, and set it to:"
say ""
say "    \"$INSTALL_DIR/steam-launch.sh\" %command%"
say ""
say "Wingman then starts about 10 seconds after EVE's launcher. Steam shows EVE"
say "as running until you quit Wingman from its tray icon."
say "To remove everything: $INSTALL_DIR/uninstall.sh"
