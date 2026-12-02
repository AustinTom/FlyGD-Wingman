#!/usr/bin/env bash
# Build Wingman's Windows app folder (dist/Wingman) on Linux, under Proton.
#
# The same steps as .github/actions/build-installer/action.yml up to the
# PyInstaller bundle, minus Inno Setup: Linux installs copy the app folder
# straight into EVE's prefix (linux/installer/), so no Setup.exe is needed.
#
#   linux/scripts/build-windows.sh            # build + verify -> dist/Wingman
#
# Needs: uv and cargo on Linux, Steam with Proton (Flatpak or native).
# Downloads on first run (cached in the build prefix afterwards): the stable
# Windows GNU Rust toolchain and Windows uv, both checksum-verified, plus
# Python 3.11 and the locked packages (uv), and ffmpeg/AutoHotkey/WebView2
# via the repository's own fetch scripts.
#
# Network work happens on Linux wherever Wine's TLS is unreliable: rustup
# cannot verify certificates under Wine, so the toolchain is unpacked from
# Rust's dist server and the codec's crates are vendored with Linux cargo.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

# --- Steam / Proton -------------------------------------------------------
FLATPAK_HOME="$HOME/.var/app/com.valvesoftware.Steam"
if [[ -d "$FLATPAK_HOME/.local/share/Steam" ]]; then
  STEAM_KIND=flatpak
  SANDBOX_HOME="$FLATPAK_HOME"   # what $HOME is inside the Steam sandbox
  STEAM_DIR="$HOME/.local/share/Steam"   # as seen from inside the sandbox
  HOST_STEAM_DIR="$FLATPAK_HOME/.local/share/Steam"
else
  STEAM_KIND=native
  SANDBOX_HOME="$HOME"
  STEAM_DIR="$(readlink -f "$HOME/.steam/steam" 2>/dev/null || echo "$HOME/.local/share/Steam")"
  HOST_STEAM_DIR="$STEAM_DIR"
fi
PROTON_NAME="${WINGMAN_PROTON:-Proton - Experimental}"
[[ -f "$HOST_STEAM_DIR/steamapps/common/$PROTON_NAME/proton" ]] ||
  { echo "ERROR: '$PROTON_NAME' not installed under $HOST_STEAM_DIR (set WINGMAN_PROTON)"; exit 1; }

# The build prefix and caches. Inside the Steam sandbox's home so a Flatpak
# Steam can see it; never EVE's prefix.
BUILD="$SANDBOX_HOME/wingman-build"
C="$BUILD/compat/pfx/drive_c"
mkdir -p "$BUILD/dl" "$BUILD/compat"
# Paths as Windows sees them (Z: maps /).
win() { printf 'Z:%s' "$(printf '%s' "$1" | sed 's|/|\\|g')"; }
# The build dir as seen from inside the sandbox.
if [[ $STEAM_KIND == flatpak ]]; then SB_BUILD="$HOME/wingman-build"; else SB_BUILD="$BUILD"; fi

# Run a cmd.exe line in the build prefix, logging to $BUILD/$1.log. Proton's
# own exit status does not carry cmd.exe's, so success is a marker the line
# only prints when every `&&` step before it succeeded.
wine_cmd() {
  local log="$1" line="$2"
  rm -f "$BUILD/$log.log"
  local runner="export STEAM_COMPAT_DATA_PATH='$SB_BUILD/compat' STEAM_COMPAT_CLIENT_INSTALL_PATH='$STEAM_DIR' WINEDEBUG=-all;
    python3 '$STEAM_DIR/steamapps/common/$PROTON_NAME/proton' run 'C:\\windows\\system32\\cmd.exe' /c \"($line&& echo WINE-STEP-OK) > $(win "$SB_BUILD/$log.log") 2>&1\""
  if [[ $STEAM_KIND == flatpak ]]; then
    flatpak run --filesystem="$ROOT" --command=sh com.valvesoftware.Steam -c "$runner"
  else
    sh -c "$runner"
  fi
  if ! grep -q WINE-STEP-OK "$BUILD/$log.log" 2>/dev/null; then
    tail -20 "$BUILD/$log.log" 2>/dev/null
    echo "ERROR: the $log step failed (log: $BUILD/$log.log)"
    exit 1
  fi
}
step() { printf '\n== %s\n' "$*"; }

# --- 1. Bundled third-party binaries (Linux side) --------------------------
step "Fetching ffmpeg, AutoHotkey and the WebView2 bootstrapper"
for s in fetch_ffmpeg fetch_autohotkey fetch_webview2; do
  uv run --no-sync python "packaging/$s.py"
done

# --- 2. Windows Rust toolchain + settings codec ---------------------------
TOOLCHAIN="$C/rust/toolchain"
if [[ ! -x "$TOOLCHAIN/bin/cargo.exe" ]]; then
  step "Downloading the stable Windows GNU Rust toolchain"
  curl -sSfL https://static.rust-lang.org/dist/channel-rust-stable.toml -o "$BUILD/dl/stable.toml"
  read -r URL HASH < <(python3 - "$BUILD/dl/stable.toml" <<'PY'
import sys, tomllib
t = tomllib.load(open(sys.argv[1], "rb"))["pkg"]["rust"]["target"]["x86_64-pc-windows-gnu"]
print(t["xz_url"], t["xz_hash"])
PY
  )
  F="$BUILD/dl/$(basename "$URL")"
  curl -sSfL "$URL" -o "$F"
  echo "$HASH  $F" | sha256sum -c -
  rm -rf "$BUILD/dl/rust-x" && mkdir -p "$BUILD/dl/rust-x" "$TOOLCHAIN"
  tar xJf "$F" -C "$BUILD/dl/rust-x"
  X="$(ls -d "$BUILD"/dl/rust-x/rust-*)"
  for c in rustc cargo rust-std-x86_64-pc-windows-gnu rust-mingw; do cp -a "$X/$c/." "$TOOLCHAIN/"; done
fi

step "Building the settings codec for Windows"
cargo vendor --locked --manifest-path packaging/settings-codec/Cargo.toml "$BUILD/vendor" >/dev/null
wine_cmd codec "set PATH=C:\\rust\\toolchain\\bin;%PATH%&& set CARGO_HOME=C:\\rust\\cargo-home&& cargo build --release --locked --offline --manifest-path $(win "$ROOT/packaging/settings-codec/Cargo.toml") --target-dir C:\\build\\codec-target --config source.crates-io.replace-with=\\\"vendored\\\" --config source.vendored.directory=\\\"Z:$SB_BUILD/vendor\\\""
cp "$C/build/codec-target/release/wingman-settings-codec.exe" packaging/bin/
# Reads crate licences from Linux cargo's registry; `cargo vendor` above
# populated it from the same Cargo.lock.
uv run --no-sync python packaging/settings-codec/collect_licenses.py >/dev/null

# --- 3. Windows Python environment ------------------------------------------
if [[ ! -f "$C/build/uv/uv.exe" ]]; then
  step "Downloading Windows uv"
  V="$(uv --version | awk '{print $2}')"
  A=uv-x86_64-pc-windows-msvc.zip
  curl -sSfL "https://github.com/astral-sh/uv/releases/download/$V/$A" -o "$BUILD/dl/$A"
  curl -sSfL "https://github.com/astral-sh/uv/releases/download/$V/$A.sha256" -o "$BUILD/dl/$A.sha256"
  (cd "$BUILD/dl" && sha256sum -c "$A.sha256")
  mkdir -p "$C/build/uv"
  python3 -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$BUILD/dl/$A" "$C/build/uv"
fi
UVENV="set UV_CACHE_DIR=C:\\build\\uv-cache&& set UV_PYTHON_INSTALL_DIR=C:\\build\\pythons&& set UV_LINK_MODE=copy&& set UV_PROJECT_ENVIRONMENT=C:\\build\\venv&& cd /d $(win "$ROOT")"
step "Syncing the locked Windows environment (Python 3.11 + build group)"
wine_cmd uvsync "$UVENV&& C:\\build\\uv\\uv.exe sync --locked --group build --python 3.11"

# --- 4. PyInstaller ---------------------------------------------------------
step "Freezing Wingman and the stream mirror"
PY="C:\\build\\venv\\Scripts\\python.exe"
wine_cmd pyinstaller "cd /d $(win "$ROOT")&& $PY -m PyInstaller packaging\\uploader.spec --noconfirm --workpath C:\\build\\work --distpath C:\\build\\dist&& $PY -m PyInstaller packaging\\mirror.spec --noconfirm --workpath C:\\build\\work-mirror --distpath C:\\build\\mirror-build"
cp -a "$C/build/mirror-build/bin/." "$C/build/dist/Wingman/_internal/bin/"

rm -rf dist/Wingman && mkdir -p dist && cp -a "$C/build/dist/Wingman" dist/Wingman

# --- 5. The CI bundle checks ------------------------------------------------
step "Verifying the bundle"
uv run --no-sync --group build python linux/scripts/verify_bundle.py dist/Wingman
echo
echo "Built: $ROOT/dist/Wingman"
