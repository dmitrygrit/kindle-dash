#!/bin/sh
# Kindle weather dashboard loop. Started by the "Weather Dashboard" scriptlet; `dash.sh once` draws one update.
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/settings.sh"
PNG="$DIR/../dashboard.png"
TMP="$DIR/../dashboard.tmp.png"
LOG="$DIR/../dash.log"
PIDFILE=/tmp/weatherdash.pid

log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

show() {  # show <file> [full]
  if command -v fbink >/dev/null 2>&1; then
    if [ "$2" = full ]; then fbink -q -c -f -g file="$1"; else fbink -q -g file="$1"; fi
  else
    if [ "$2" = full ]; then eips -c; eips -f -g "$1"; else eips -g "$1"; fi
  fi
}

wifi_up() {
  lipc-set-prop com.lab126.wifid enable 1 2>/dev/null
  i=0
  while [ $i -lt 45 ]; do
    [ "$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)" = "CONNECTED" ] && return 0
    sleep 1; i=$((i + 1))
  done
  return 1
}

fetch() {
  rm -f "$TMP"
  # Kindle CA bundles are often stale, so fall back to -k for this public image.
  curl -fsSL --max-time 30 -o "$TMP" "$IMAGE_URL" 2>>"$LOG" \
    || curl -fsSLk --max-time 30 -o "$TMP" "$IMAGE_URL" 2>>"$LOG" \
    || wget -q -O "$TMP" "$IMAGE_URL" 2>>"$LOG"
  [ -s "$TMP" ] && mv "$TMP" "$PNG"
}

battery() { gasgauge-info -c 2>/dev/null || lipc-get-prop com.lab126.powerd battLevel 2>/dev/null; }

in_quiet_hours() {
  [ -z "$QUIET_START" ] || [ -z "$QUIET_END" ] && return 1
  h=$(date +%H | sed 's/^0//'); h=${h:-0}
  if [ "$QUIET_START" -gt "$QUIET_END" ]; then
    [ "$h" -ge "$QUIET_START" ] || [ "$h" -lt "$QUIET_END" ]
  else
    [ "$h" -ge "$QUIET_START" ] && [ "$h" -lt "$QUIET_END" ]
  fi
}

suspend_for() {  # sleep $1 seconds, suspending to RAM in battery mode
  secs=$1
  if [ "$POWER_MODE" != "battery" ]; then sleep "$secs"; return; fi
  sleep 10  # grace period so you can still kill the loop over SSH
  if [ -e /sys/devices/platform/mxc_rtc.0/wakeup_enable ]; then
    echo -n "$secs" > /sys/devices/platform/mxc_rtc.0/wakeup_enable   # PW2/3/4, Voyage, Oasis
  else
    for rtc in /sys/class/rtc/rtc1 /sys/class/rtc/rtc0; do         # newer (e.g. PW5)
      [ -e "$rtc/wakealarm" ] || continue
      echo 0 > "$rtc/wakealarm"; echo "+$secs" > "$rtc/wakealarm"; break
    done
  fi
  echo mem > /sys/power/state
}

refresh() {
  if wifi_up && fetch; then
    n=$(( ${n:-0} + 1 ))
    if [ "$n" -ge "$FULL_REFRESH_EVERY" ] || [ "$1" = full ]; then show "$PNG" full; n=0
    else show "$PNG"; fi
    log "updated (battery $(battery))"
  else
    log "fetch failed; keeping previous image"
    eips 1 1 "  offline - retrying  " >/dev/null 2>&1
  fi
  [ "$POWER_MODE" = "battery" ] && lipc-set-prop com.lab126.wifid enable 0 2>/dev/null
}

if [ "$1" = once ]; then refresh full; exit 0; fi

echo $$ > "$PIDFILE"
log "starting (mode=$POWER_MODE, every ${REFRESH_MINUTES}m)"
# Take over the screen: stop the Kindle UI and keep the screensaver away.
stop lab126_gui 2>/dev/null || /etc/init.d/framework stop 2>/dev/null
initctl stop webreader >/dev/null 2>&1
lipc-set-prop com.lab126.powerd preventScreenSaver 1
echo powersave > /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null
sleep 3
refresh full
while true; do
  suspend_for $((REFRESH_MINUTES * 60))
  in_quiet_hours || refresh
done
