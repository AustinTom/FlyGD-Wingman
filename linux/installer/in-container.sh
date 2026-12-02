#!/bin/sh
# Called by steam-launch.sh as:  in-container.sh <proton> <verb> <exe> [args...]
# Runs inside EVE's Steam runtime container, so Wingman gets EVE's
# wineserver. Wingman starts first; EVE follows unchanged.
DIR=$(dirname "$(readlink -f "$0")")
PROTON="$1"
WINGMAN='C:\users\steamuser\AppData\Local\Programs\FlyGD Wingman\Wingman.exe'

# Only one Wingman per prefix: Wingman holds a single-instance mutex, but a
# second copy still costs a few seconds of startup before it notices.
# The delay lets EVE's own proton finish its prefix setup (it takes the
# prefix lock and may upgrade the prefix) before a second proton enters it.
if ! pgrep -f 'FlyGD Wingman.Wingman\.exe' >/dev/null 2>&1; then
  (sleep "${WINGMAN_DELAY:-10}" && "$PROTON" run "$WINGMAN") >>"$DIR/wingman.log" 2>&1 &
fi
exec "$@"
