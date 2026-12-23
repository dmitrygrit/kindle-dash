#!/bin/sh
# Stop the loop and bring the normal Kindle UI back.
[ -f /tmp/weatherdash.pid ] && kill "$(cat /tmp/weatherdash.pid)" 2>/dev/null
rm -f /tmp/weatherdash.pid
lipc-set-prop com.lab126.powerd preventScreenSaver 0
start lab126_gui 2>/dev/null || /etc/init.d/framework start 2>/dev/null
