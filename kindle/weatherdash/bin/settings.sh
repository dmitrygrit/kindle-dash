# ---- Edit these -------------------------------------------------------------
# Where the rendered PNG lives (any http/https URL the Kindle can reach).
# GitHub example: https://raw.githubusercontent.com/<you>/<repo>/main/dashboard.png
# Home server example: http://192.168.1.50:8080/dashboard.png
IMAGE_URL="https://raw.githubusercontent.com/YOUR_USER/kindle-dash/main/dashboard.png"

# Minutes between refreshes.
REFRESH_MINUTES=15

# Do a full (flashing) e-ink refresh every N updates to clear ghosting. 1 = always.
FULL_REFRESH_EVERY=4

# "plugged"  = Kindle stays awake, Wi-Fi stays on. Simple and reliable; keep it on a charger.
# "battery"  = suspend to RAM between updates via the RTC alarm. Weeks of battery,
#              but slightly fiddlier (only the power button wakes it to exit).
POWER_MODE="plugged"

# Optional night pause: no refreshes between these hours (24h, local Kindle time).
# Leave both empty to refresh around the clock.
QUIET_START=""   # e.g. 23
QUIET_END=""     # e.g. 6
