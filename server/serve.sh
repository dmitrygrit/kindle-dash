#!/bin/sh
# Home-server option (Raspberry Pi, NAS, always-on Mac/PC):
# re-render every 15 min and serve on http://<this-machine-ip>:8080/dashboard.png
cd "$(dirname "$0")"
python3 -m http.server 8080 >/dev/null 2>&1 &
while true; do python3 render.py --out dashboard.png; sleep 900; done
