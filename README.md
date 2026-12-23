# Kindle weather dashboard

A dashboard like the reference photo: location, date, big current temperature,
"feels like / wind / humidity", active weather alert (US), and a 5-day forecast.

## How it works

A Kindle can't comfortably run a modern renderer, so the work is split in two:

1. **Renderer (somewhere else)** – `server/render.py` pulls weather from
   [Open-Meteo](https://open-meteo.com) (free, no API key) plus alerts from the US
   National Weather Service, and draws a grayscale PNG at the Kindle's exact pixel size.
2. **Kindle** – a homescreen scriptlet stops the normal Kindle UI, then every N minutes
   turns on Wi-Fi, downloads the PNG and paints it with `eips` (or `fbink` if installed).

## 1. Set up the renderer

Edit `server/config.json`: `location_name`, `latitude`, `longitude`, `timezone`,
`units`, and the screen size for your model:

| Model | screen_width × screen_height |
|---|---|
| Paperwhite 3 / 4, Voyage, Oasis 2/3 | 1072 × 1448 |
| Paperwhite 5 / Signature (11th gen) | 1236 × 1648 |
| Basic Kindle, Paperwhite 1 / 2 | 758 × 1024 |

Test locally: `pip install pillow && python3 server/render.py --sample` writes `server/dashboard.png`.

Then pick one place to host it:

**Option A – GitHub (free, nothing to keep running).** Make a *public* repo with this
folder's contents (including `.github/workflows/render.yml`). In the repo's
Settings → Actions → General, set Workflow permissions to "Read and write". Run the
workflow once from the Actions tab. Your image URL is
`https://raw.githubusercontent.com/<you>/<repo>/main/dashboard.png`.

**Option B – a computer on your network** (Raspberry Pi, NAS, always-on Mac).
Run `server/serve.sh`; the URL is `http://<that-machine's-ip>:8080/dashboard.png`.

## 2. Install on the Kindle

This uses **scriptlets**, the KindleModding way of adding launchers: any `.sh` file in
the Kindle's `documents` folder shows up in the library like a book, and tapping it runs
it. No KUAL needed. Jobman and KPM aren't needed for this either, but they don't conflict.
Optional extra: FBInk for cleaner screen refreshes (the script falls back to `eips`).

1. Plug the Kindle into your computer. It mounts as a USB drive.
2. Copy `kindle/weatherdash/` to the drive root, so it sits at `weatherdash/` next to `documents/`.
3. Copy both files in `kindle/documents/` into the Kindle's `documents/` folder.
4. Edit `weatherdash/bin/settings.sh`: set `IMAGE_URL`, and optionally
   `REFRESH_MINUTES`, `POWER_MODE` and quiet hours.
5. Eject. Two items appear in the library (it can take a minute to index):
   * **Weather Dashboard (test)** draws one update and leaves the Kindle as is. Use it
     first to check the URL. If the image is upside down, set `rotate_degrees` to 270 in
     `config.json`.
   * **Weather Dashboard** takes over the screen and keeps refreshing.

**To exit:** restart the Kindle (hold power about 10 s, then choose Restart). The
dashboard doesn't auto-start, so a restart brings the normal Kindle back.
`weatherdash/bin/stop.sh` does the same over SSH.

## Power

* `POWER_MODE="plugged"` (default): Kindle stays awake on a charger. Most reliable.
* `POWER_MODE="battery"`: suspends to RAM between updates using the RTC wake alarm and
  turns Wi-Fi off in between. With 30-minute refreshes this lasts weeks; RTC paths vary
  by model, so test it with `dash.log` before relying on it.

Logs: `weatherdash/dash.log` on the Kindle drive.
