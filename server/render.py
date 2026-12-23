#!/usr/bin/env python3
"""
Kindle weather dashboard renderer.

Fetches weather from Open-Meteo (free, no API key) and active alerts from the
US National Weather Service (US only, optional), then draws a grayscale PNG
sized for a Kindle screen.

Usage:
    python3 render.py                    # uses config.json next to this file
    python3 render.py --sample           # offline sample data (no network)
    python3 render.py --out dash.png --config my.json

Requires: Pillow  (pip install pillow)
"""
import argparse
import datetime as dt
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(HERE, "fonts")

DEFAULT_CONFIG = {
    "location_name": "New York",
    "latitude": 40.7128,
    "longitude": -74.0060,
    "timezone": "America/New_York",
    "units": "fahrenheit",          # or "celsius"
    # Screen size of the Kindle in PORTRAIT pixels (how the framebuffer sees it).
    # Paperwhite 3/4 (7th/10th gen), Voyage, Oasis 2: 1072 x 1448
    # Paperwhite 5 / Signature (11th gen):          1236 x 1648
    # Basic Kindle (10th gen), Paperwhite 1/2:        758 x 1024
    "screen_width": 1072,
    "screen_height": 1448,
    # Draw the dashboard in landscape (like the reference photo) and rotate it
    # so it shows correctly when the Kindle is on its side.
    "landscape": True,
    "rotate_degrees": 90,           # try 270 if it shows upside down
    "nws_alerts": True,             # US only; set False elsewhere
    "show_updated_time": True,
}

# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------

UA = "kindle-weather-dashboard/1.0"


def http_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def fetch_weather(cfg):
    unit = cfg["units"]
    params = {
        "latitude": cfg["latitude"],
        "longitude": cfg["longitude"],
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "wind_speed_10m,wind_direction_10m,weather_code,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max",
        "temperature_unit": unit,
        "wind_speed_unit": "mph" if unit == "fahrenheit" else "kmh",
        "timezone": cfg["timezone"],
        "forecast_days": 5,
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    d = http_json(url)
    c, daily = d["current"], d["daily"]
    days = []
    for i, date in enumerate(daily["time"]):
        days.append({
            "date": date,
            "code": daily["weather_code"][i],
            "hi": daily["temperature_2m_max"][i],
            "lo": daily["temperature_2m_min"][i],
            "pop": daily["precipitation_probability_max"][i] or 0,
        })
    return {
        "temp": c["temperature_2m"],
        "feels": c["apparent_temperature"],
        "humidity": c["relative_humidity_2m"],
        "wind": c["wind_speed_10m"],
        "wind_dir": c["wind_direction_10m"],
        "code": c["weather_code"],
        "is_day": bool(c.get("is_day", 1)),
        "days": days,
    }


def fetch_alert(cfg):
    """Most severe active NWS alert headline, or None. US only."""
    if not cfg.get("nws_alerts"):
        return None
    try:
        url = "https://api.weather.gov/alerts/active?point=%.4f,%.4f" % (
            cfg["latitude"], cfg["longitude"])
        d = http_json(url, {"Accept": "application/geo+json"})
    except Exception as e:  # alerts are optional; never break the dashboard
        print("alert fetch failed:", e, file=sys.stderr)
        return None
    rank = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3, "Unknown": 4}
    feats = sorted(d.get("features", []),
                   key=lambda f: rank.get(f["properties"].get("severity"), 5))
    return feats[0]["properties"]["event"] if feats else None


def sample_data():
    today = dt.date.today()
    hilo = [(53, 40, 3), (62, 43, 0), (62, 46, 5), (59, 48, 0), (64, 48, 23)]
    codes = [45, 0, 3, 0, 3]
    return {
        "temp": 40, "feels": 40, "humidity": 99, "wind": 1, "wind_dir": 0,
        "code": 45, "is_day": True,
        "days": [{"date": (today + dt.timedelta(days=i)).isoformat(),
                  "code": codes[i], "hi": h, "lo": l, "pop": p}
                 for i, (h, l, p) in enumerate(hilo)],
    }, "Cold Weather Advisory"


# WMO weather codes -> (icon, label)
def describe(code):
    if code == 0: return "sun", "Clear"
    if code in (1, 2): return "partly", "Partly Cloudy"
    if code == 3: return "cloud", "Cloudy"
    if code in (45, 48): return "fog", "Fog"
    if code in (51, 53, 55, 56, 57): return "rain", "Drizzle"
    if code in (61, 63, 65, 66, 67, 80, 81, 82): return "rain", "Rain"
    if code in (71, 73, 75, 77, 85, 86): return "snow", "Snow"
    if code in (95, 96, 99): return "storm", "Thunderstorm"
    return "cloud", "—"


def wind_text(speed, direction, units):
    unit = "mph" if units == "fahrenheit" else "km/h"
    calm = 3 if units == "fahrenheit" else 5
    if speed < calm:
        return "Calm"
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return "Wind %s %d %s" % (dirs[int((direction + 22.5) // 45) % 8], round(speed), unit)


# --------------------------------------------------------------------------
# Drawing helpers
# --------------------------------------------------------------------------

def font(weight, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, "Inter-%s.otf" % weight), int(size))


def text_w(draw, s, f):
    return draw.textlength(s, font=f)


def draw_icon(kind, size, stroke):
    """Line-art weather icon, drawn at 4x and downsampled for smooth edges."""
    S = 4
    n, w = size * S, max(2, int(stroke * S))
    im = Image.new("L", (n, n), 255)
    d = ImageDraw.Draw(im)

    def sun(cx, cy, r, rays=True):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=w)
        if rays:
            for k in range(8):
                a = k * math.pi / 4
                r1, r2 = r * 1.55, r * 2.15
                d.line([cx + r1 * math.cos(a), cy + r1 * math.sin(a),
                        cx + r2 * math.cos(a), cy + r2 * math.sin(a)], fill=0, width=w)
                for (x, y) in [(cx + r1 * math.cos(a), cy + r1 * math.sin(a)),
                               (cx + r2 * math.cos(a), cy + r2 * math.sin(a))]:
                    d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=0)

    def cloud(cx, cy, s):
        # filled silhouette on a mask, then outline = mask minus eroded mask
        m = Image.new("L", (n, n), 0)
        md = ImageDraw.Draw(m)
        h = s * 0.34
        md.rounded_rectangle([cx - s * 0.55, cy, cx + s * 0.55, cy + h],
                             radius=h / 2, fill=255)
        for bx, by, r in ((-0.20, 0.06, 0.24), (0.12, -0.02, 0.32)):
            md.ellipse([cx + s * bx - s * r, cy + s * by - s * r,
                        cx + s * bx + s * r, cy + s * by + s * r], fill=255)
        inner = m.filter(ImageFilter.MinFilter(2 * (w // 2) + 1))
        im.paste(255, mask=m)
        im.paste(0, mask=ImageChops.subtract(m, inner))

    def moon(cx, cy, r):
        m = Image.new("L", (n, n), 0)
        md = ImageDraw.Draw(m)
        md.ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
        md.ellipse([cx - r * 0.35, cy - r * 1.25, cx + r * 1.65, cy + r * 0.75], fill=0)
        inner = m.filter(ImageFilter.MinFilter(2 * (w // 2) + 1))
        im.paste(0, mask=ImageChops.subtract(m, inner))

    c = n / 2
    if kind == "sun":
        sun(c, c, n * 0.17)
    elif kind == "moon":
        moon(c, c, n * 0.30)
    elif kind == "partly":
        sun(c + n * 0.12, c - n * 0.14, n * 0.13)
        cloud(c - n * 0.05, c + n * 0.10, n * 0.42)
    elif kind == "cloud":
        cloud(c, c - n * 0.05, n * 0.70)
    elif kind == "fog":
        cloud(c, c - n * 0.14, n * 0.60)
        for k, (a, b) in enumerate([(0.24, 0.76), (0.28, 0.72), (0.32, 0.68)]):
            y = c + n * (0.18 + k * 0.09)
            d.line([n * a, y, n * b, y], fill=0, width=w)
    elif kind in ("rain", "snow", "storm"):
        cloud(c, c - n * 0.14, n * 0.60)
        if kind == "rain":
            for x in (-0.18, 0, 0.18):
                d.line([c + n * x, c + n * 0.20, c + n * (x - 0.05), c + n * 0.36],
                       fill=0, width=w)
        elif kind == "snow":
            for x, y in ((-0.18, 0.24), (0, 0.32), (0.18, 0.24)):
                r = n * 0.03
                d.ellipse([c + n * x - r, c + n * y - r, c + n * x + r, c + n * y + r], fill=0)
        else:
            pts = [(0.04, 0.16), (-0.06, 0.30), (0.04, 0.30), (-0.04, 0.44)]
            d.line([(c + n * x, c + n * y) for x, y in pts], fill=0, width=w, joint="curve")
    elif kind == "warning":
        m = n * 0.10
        tri = [(c, m), (n - m, n - m * 1.1), (m, n - m * 1.1)]
        tw = int(w * 1.6)
        d.line(tri + [tri[0], tri[1]], fill=0, width=tw, joint="curve")
        d.line([c, n * 0.36, c, n * 0.62], fill=0, width=int(w * 1.6))
        r = w * 1.1
        d.ellipse([c - r, n * 0.74 - r, c + r, n * 0.74 + r], fill=0)
    return im.resize((size, size), Image.LANCZOS)


# --------------------------------------------------------------------------
# Layout (mirrors the reference photo)
# --------------------------------------------------------------------------

def render(cfg, wx, alert, now):
    pw, ph = cfg["screen_width"], cfg["screen_height"]
    W, H = (ph, pw) if cfg["landscape"] else (pw, ph)
    u = W / 1448.0                     # scale unit, tuned on a 1448-wide canvas
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    deg = "°"
    unit = "F" if cfg["units"] == "fahrenheit" else "C"
    mx = int(48 * u)
    line_w = max(2, int(2 * u))
    grey = 90

    def hline(y):
        d.line([mx, y, W - mx, y], fill=0, width=line_w)

    # --- header: location + date
    y = int(40 * u)
    hline(y)
    f_head = font("Bold", 74 * u)
    d.text((mx, y + 40 * u), cfg["location_name"], font=f_head, fill=0)
    date_s = now.strftime("%a, %b ") + str(now.day)
    d.text((W - mx - text_w(d, date_s, f_head), y + 26 * u), date_s, font=f_head, fill=0)
    y2 = int(y + 170 * u)
    hline(y2)

    # --- current conditions
    f_big = font("Bold", 230 * u)
    temp_s = "%d%s%s" % (round(wx["temp"]), deg, unit)
    d.text((mx + 20 * u, y2 + 18 * u), temp_s, font=f_big, fill=0)
    f_sub = font("Regular", 34 * u)
    sub = "Feels %d%s  ·  %s  ·  Humidity %d%%" % (
        round(wx["feels"]), deg, wind_text(wx["wind"], wx["wind_dir"], cfg["units"]),
        round(wx["humidity"]))
    y3 = int(y2 + 345 * u)
    d.text((mx + 26 * u, y3 - 60 * u), sub, font=f_sub, fill=grey)
    hline(y3)

    # right side: alert if any, otherwise today's condition
    icon_sz = int(190 * u)
    ix = int(W * 0.565)
    iy = int(y2 + (y3 - y2 - icon_sz) / 2)
    if alert:
        img.paste(draw_icon("warning", icon_sz, 9 * u), (ix, iy))
        label = alert
    else:
        kind, label = describe(wx["code"])
        if kind == "sun" and not wx["is_day"]:
            kind, label = "moon", "Clear Night"
        img.paste(draw_icon(kind, icon_sz, 6 * u), (ix, iy))
    f_alert = font("SemiBold", 46 * u)
    tx = ix + icon_sz + 40 * u
    lines = wrap(d, label, f_alert, W - mx - tx)
    lh = 56 * u
    ty = iy + icon_sz / 2 - lh * len(lines) / 2
    for i, ln in enumerate(lines):
        d.text((tx, ty + i * lh), ln, font=f_alert, fill=0)

    # --- 5-day forecast
    days = wx["days"][:5]
    col_w = (W - 2 * mx) / len(days)
    f_day = font("SemiBold", 40 * u)
    f_hi = font("Bold", 62 * u)
    f_lo = font("Medium", 44 * u)
    f_pop = font("Regular", 30 * u)
    top = y3 + 40 * u
    fi = int(120 * u)
    for i, day in enumerate(days):
        cx = mx + col_w * (i + 0.5)
        kind, _ = describe(day["code"])
        img.paste(draw_icon(kind, fi, 6 * u), (int(cx - fi / 2), int(top)))
        name = "Today" if i == 0 else dt.date.fromisoformat(day["date"]).strftime("%a")
        rows = [(name, f_day, 0, 135), ("%d%s" % (round(day["hi"]), deg), f_hi, 0, 185),
                ("%d%s" % (round(day["lo"]), deg), f_lo, grey, 265)]
        if day["pop"] >= 20:
            rows.append(("%d%% rain" % day["pop"], f_pop, grey, 325))
        for s, f, col, dy in rows:
            d.text((cx - text_w(d, s, f) / 2 + (6 * u if deg in s else 0), top + dy * u),
                   s, font=f, fill=col)

    if cfg.get("show_updated_time"):
        f_up = font("Regular", 22 * u)
        s = "Updated " + now.strftime("%-I:%M %p")
        d.text((W - mx - text_w(d, s, f_up), H - 38 * u), s, font=f_up, fill=150)

    if cfg["landscape"] and cfg.get("rotate_degrees"):
        img = img.rotate(cfg["rotate_degrees"], expand=True)
    return img


def wrap(d, text, f, max_w):
    words, lines, cur = text.split(), [], ""
    for w_ in words:
        t = (cur + " " + w_).strip()
        if text_w(d, t, f) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w_
    if cur:
        lines.append(cur)
    return lines[:3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "dashboard.png"))
    ap.add_argument("--sample", action="store_true", help="offline sample data")
    a = ap.parse_args()

    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(a.config):
        with open(a.config) as fh:
            cfg.update(json.load(fh))
    now = dt.datetime.now(ZoneInfo(cfg["timezone"]))

    if a.sample:
        wx, alert = sample_data()
    else:
        wx, alert = fetch_weather(cfg), fetch_alert(cfg)

    img = render(cfg, wx, alert, now)
    tmp = a.out + ".tmp.png"
    img.save(tmp, optimize=True)
    os.replace(tmp, a.out)   # atomic, so the Kindle never fetches a half-written file
    print("wrote", a.out, img.size)


if __name__ == "__main__":
    main()
