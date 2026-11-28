#!/bin/sh
# Kindle side of kindle-solar-dashboard.
# Shows the today / week / month images from the server and switches between them
# with the Kindle's buttons. Copy to /mnt/us/dash.sh on the Kindle and start it with:
#
#     sh /mnt/us/dash.sh > /tmp/dash.log 2>&1 &
#
# Stop it with:   pkill -f dash.sh; pkill waitforkey
# (run those in an interactive SSH session, see the README for why)

trap "" HUP                 # keep running after the SSH session that started it closes

# ---- settings ----
BASE="http://192.168.1.10:8080"   # the server running render.py and kindle-http.service
POLL=10                     # seconds between checks for a new image
NEXT_KEYS="194 104"         # Kindle 4: Home, Next page (check yours with: waitforkey)
PREV_KEYS="193"             # Kindle 4: Previous page
BACK_AFTER=600              # seconds on week/month before returning to today (0 = never)
FULL_EVERY=10               # full screen flash every this many redraws, to clear ghosting
# ------------------

echo day > /tmp/dash_view
rm -f /tmp/dash_kick /tmp/dash.png
lipc-set-prop com.lab126.powerd preventScreenSaver 1

# --- button watcher: changes the view and pokes the main loop ---
(
  while true; do
    out=$(waitforkey) || { sleep 1; continue; }
    set -- $out
    [ "$2" = "1" ] || continue                     # presses only, ignore releases
    old=$(cat /tmp/dash_view); v=$old
    case " $NEXT_KEYS " in *" $1 "*)
      case $v in day) v=week;; week) v=month;; *) v=day;; esac;; esac
    case " $PREV_KEYS " in *" $1 "*)
      case $v in day) v=month;; month) v=week;; *) v=day;; esac;; esac
    if [ "$v" != "$old" ]; then
      echo $v > /tmp/dash_view
      touch /tmp/dash_kick
    fi
  done
) &

# --- main loop: fetch the current view, redraw when it changes ---
n=0; shown=""; since=0
while true; do
  v=$(cat /tmp/dash_view)
  if [ "$v" != day ] && [ "$BACK_AFTER" -gt 0 ] && [ $since -ge $BACK_AFTER ]; then
    v=day; echo day > /tmp/dash_view
  fi
  case $v in
    week)  url="$BASE/kindle-week.png" ;;
    month) url="$BASE/kindle-month.png" ;;
    *)     url="$BASE/kindle.png" ;;
  esac
  # busybox wget won't overwrite an existing file, so stream to stdout instead
  if wget -q -O - "$url" > /tmp/dash.tmp && [ -s /tmp/dash.tmp ]; then
    if [ "$v" != "$shown" ] || ! cmp -s /tmp/dash.tmp /tmp/dash.png; then
      mv /tmp/dash.tmp /tmp/dash.png
      if [ "$v" != "$shown" ] || [ $((n % FULL_EVERY)) -eq 0 ]; then
        eips -f -g /tmp/dash.png     # full flash on a view change, and every FULL_EVERY redraws
      else
        eips -g /tmp/dash.png
      fi
      [ "$v" != "$shown" ] && since=0
      shown=$v; n=$((n+1))
    fi
  fi
  i=0
  while [ $i -lt $POLL ] && [ ! -f /tmp/dash_kick ]; do sleep 1; i=$((i+1)); done
  rm -f /tmp/dash_kick
  if [ "$shown" = day ]; then since=0; else since=$((since+i)); fi
done
