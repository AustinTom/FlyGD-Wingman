#!/bin/sh
# Steam launch option for EVE Online:   <path>/steam-launch.sh %command%
#
# Starts FlyGD Wingman in EVE's Proton prefix *inside EVE's own Steam
# session*, then runs EVE exactly as Steam asked. Wingman must share EVE's
# wineserver to see and switch between the EVE windows, and a second
# wineserver on the same prefix (what a separately launched Proton or
# protontricks run would start) is how prefixes get corrupted.
#
# Steam's %command% is usually
#   <runtime entry point> [options] -- <...>/proton waitforexitandrun <exe>
# so the runtime container is entered first. This script splits the command
# at the `proton` argument and puts in-container.sh in front of it, which
# starts Wingman with that same proton (`proton run`), in the same
# container, before handing over to EVE.
#
# WINGMAN_DISABLE=1 %command%  (in front of this script) skips Wingman.
DIR=$(dirname "$(readlink -f "$0")")
if [ -n "$WINGMAN_DISABLE" ]; then
  exec "$@"
fi

n=0
for arg in "$@"; do
  n=$((n + 1))
  case "$arg" in
  */proton)
    # Rebuild argv as: <args before proton> in-container.sh <proton ...>
    i=0
    for a in "$@"; do
      i=$((i + 1))
      if [ "$i" -eq 1 ]; then set --; fi
      if [ "$i" -eq "$n" ]; then set -- "$@" "$DIR/in-container.sh"; fi
      set -- "$@" "$a"
    done
    exec "$@"
    ;;
  esac
done

echo "flygd-wingman: no proton in the launch command; starting EVE without Wingman" >&2
exec "$@"
