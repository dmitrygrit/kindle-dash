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
    python3 render.py --view morning     # force one screen, whatever the time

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
    # "Before you leave" screen (morning.py), shown from start_hour up
    # to end_hour. Any other time shows the weather screen with the rain chart.
    "morning_view": {
        "enabled": True,
        "weekdays_only": False,
        "start_hour": 0,
        "end_hour": 24,
        "subway_lines": ["1", "2", "3", "B"],
        "bus_route": "M11",
        "bus_stop_id": "404320",    # 6-digit code on the bus stop sign
    },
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
        "hourly": "precipitation_probability,precipitation,weather_code,apparent_temperature",
        "temperature_unit": unit,
        "precipitation_unit": "inch" if unit == "fahrenheit" else "mm",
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
        "hours": parse_hours(d.get("hourly") or {}),
        "feels_hours": [(dt.datetime.fromisoformat(t), f) for t, f in zip(
            (d.get("hourly") or {}).get("time", []),
            (d.get("hourly") or {}).get("apparent_temperature", [])) if f is not None],
        "fahrenheit": unit == "fahrenheit",
    }


def parse_hours(h):
    """Open-Meteo stamps each rain value with the END of the hour it covers,
    so the 3 PM value is the chance of rain between 2 and 3 PM. Shift it back
    to the start of the hour, which is how people read a chart."""
    out = []
    for t, pop, amt, code in zip(h.get("time", []),
                                 h.get("precipitation_probability", []),
                                 h.get("precipitation", []),
                                 h.get("weather_code", [])):
        if pop is None:
            continue
        out.append({"start": dt.datetime.fromisoformat(t) - dt.timedelta(hours=1),
                    "pop": pop, "amount": amt or 0, "code": code})
    return out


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


def sample_data(now):
    today = now.date()
    start = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    pops = [5, 5, 10, 15, 30, 45, 65, 80, 90, 85, 70, 55, 35, 20, 10, 5, 5, 0, 0, 0, 5, 10, 10, 5]
    hilo = [(53, 40, 3), (62, 43, 0), (62, 46, 5), (59, 48, 0), (64, 48, 23)]
    codes = [45, 0, 3, 0, 3]
    return {
        "temp": 40, "feels": 40, "humidity": 99, "wind": 1, "wind_dir": 0,
        "code": 45, "is_day": True,
        "days": [{"date": (today + dt.timedelta(days=i)).isoformat(),
                  "code": codes[i], "hi": h, "lo": l, "pop": p}
                 for i, (h, l, p) in enumerate(hilo)],
        "hours": [{"start": start + dt.timedelta(hours=i), "pop": p,
                   "amount": 0.08 if p >= 50 else 0, "code": 61 if p >= 50 else 3}
                  for i, p in enumerate(pops)],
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


SNOW_CODES = (71, 73, 75, 77, 85, 86)
HOURS_SHOWN = 24
LIKELY, POSSIBLE = 50, 30           # % chance: "likely" and "possible"


def next_hours(hours, now):
    start = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    return [h for h in hours if h["start"] >= start][:HOURS_SHOWN]


def hour_text(t):
    return t.strftime("%-I %p")


def rain_summary(hours):
    """One plain sentence, e.g. 'Rain likely 2 PM to 7 PM'."""
    if not hours:
        return "Hourly forecast unavailable"
    peak = max(h["pop"] for h in hours)
    if peak < POSSIBLE:
        return "No rain or snow expected"
    limit, word = (LIKELY, "likely") if peak >= LIKELY else (POSSIBLE, "possible")
    runs = []                       # [first, last] index of each wet stretch
    for i, h in enumerate(hours):
        if h["pop"] >= limit:
            if runs and runs[-1][1] == i - 1:
                runs[-1][1] = i
            else:
                runs.append([i, i])
    wet = [h for a, b in runs for h in hours[a:b + 1]]
    snow = [h["code"] in SNOW_CODES for h in wet]
    kind = "Snow" if all(snow) else "Rain or snow" if any(snow) else "Rain"

    def span(a, b):
        begin = hour_text(hours[a]["start"])
        end = hour_text(hours[b]["start"] + dt.timedelta(hours=1))
        to_edge = b == len(hours) - 1
        if a == 0:
            return "all day and night" if to_edge else "now until " + end
        return "from " + begin if to_edge else "%s to %s" % (begin, end)

    text = "%s %s %s" % (kind, word, span(*runs[0]))
    if len(runs) == 2:
        text += ", then " + span(*runs[1])
    elif len(runs) > 2:
        text += ", then on and off"
    return text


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

def what_to_take(wx, now, size):
    """(icon image, headlines, detail): umbrella and coat advice from morning.py,
    or just the current conditions if the advice can't be worked out."""
    try:
        import morning
        icon, umbrella, _ = morning.umbrella_advice(wx, now)
        coat, detail = morning.coat_advice(wx, now)
        if icon == "umbrella":
            return morning.draw_umbrella(size), [umbrella, coat], detail
        lines = [umbrella, coat]
    except Exception as e:
        print("clothing advice failed:", repr(e), file=sys.stderr)
        icon, label = describe(wx["code"])
        lines, detail = [label], ""
    if icon == "sun" and not wx["is_day"]:
        icon = "moon"
    return draw_icon(icon, size, 6 * size / 170), lines, detail


def render(cfg, wx, now):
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
    y = int(28 * u)
    hline(y)
    f_head = font("Bold", 74 * u)
    d.text((mx, y + 18 * u), cfg["location_name"], font=f_head, fill=0)
    date_s = now.strftime("%a, %b ") + str(now.day)
    d.text((W - mx - text_w(d, date_s, f_head), y + 18 * u), date_s, font=f_head, fill=0)
    y2 = int(y + 124 * u)
    hline(y2)

    # --- current conditions
    f_big = font("Bold", 190 * u)
    temp_s = "%d%s%s" % (round(wx["temp"]), deg, unit)
    d.text((mx + 20 * u, y2 + 4 * u), temp_s, font=f_big, fill=0)
    f_sub = font("Regular", 34 * u)
    sub = "Feels %d%s  ·  %s  ·  Humidity %d%%" % (
        round(wx["feels"]), deg, wind_text(wx["wind"], wx["wind_dir"], cfg["units"]),
        round(wx["humidity"]))
    y3 = int(y2 + 288 * u)
    d.text((mx + 26 * u, y3 - 62 * u), sub, font=f_sub, fill=grey)
    hline(y3)

    # right side: what to take and wear
    icon_sz = int(170 * u)
    ix = int(W * 0.575)
    iy = int(y2 + (y3 - y2 - icon_sz) / 2)
    icon, lines, detail = what_to_take(wx, now, icon_sz)
    img.paste(icon, (ix, iy))
    tx = ix + icon_sz + 18 * u
    room = W - mx - tx

    def fitted(weight, size, texts):
        """The largest font, up to size, at which every text fits the column."""
        f = font(weight, size * u)
        while size > 20 and max(text_w(d, t, f) for t in texts) > room:
            size -= 1
            f = font(weight, size * u)
        return f

    f_take, f_detail = fitted("Bold", 50, lines), fitted("Regular", 32, [detail])
    lh = 62 * u
    mid = (y2 + y3) / 2
    ty = mid - (lh * len(lines) + (46 * u if detail else 0)) / 2 + lh / 2
    for i, ln in enumerate(lines):
        d.text((tx, ty + i * lh), ln, font=f_take, fill=0, anchor="lm")
    if detail:
        d.text((tx, ty + len(lines) * lh - 6 * u), detail, font=f_detail, fill=grey, anchor="lm")

    # --- chance of rain, hour by hour
    y4 = int(y3 + 300 * u)
    draw_hourly(d, next_hours(wx.get("hours", []), now), mx, W - mx, y3, u,
                metric=cfg["units"] != "fahrenheit")
    hline(y4)

    # --- 5-day forecast
    days = wx["days"][:5]
    col_w = (W - 2 * mx) / len(days)
    f_day = font("SemiBold", 36 * u)
    f_hi = font("Bold", 50 * u)
    f_lo = font("Medium", 38 * u)
    f_pop = font("Regular", 28 * u)
    top = y4 + 14 * u
    fi = int(100 * u)
    for i, day in enumerate(days):
        cx = mx + col_w * (i + 0.5)
        kind, _ = describe(day["code"])
        img.paste(draw_icon(kind, fi, 6 * u), (int(cx - fi / 2), int(top)))
        name = "Today" if i == 0 else dt.date.fromisoformat(day["date"]).strftime("%a")
        d.text((cx - text_w(d, name, f_day) / 2, top + 100 * u), name, font=f_day, fill=0)
        hi, lo = "%d%s" % (round(day["hi"]), deg), "%d%s" % (round(day["lo"]), deg)
        gap = 14 * u
        x = cx - (text_w(d, hi, f_hi) + gap + text_w(d, lo, f_lo)) / 2
        base = top + 194 * u        # shared baseline for high and low
        d.text((x, base), hi, font=f_hi, fill=0, anchor="ls")
        d.text((x + text_w(d, hi, f_hi) + gap, base), lo, font=f_lo, fill=grey, anchor="ls")
        if day["pop"] >= 20:
            s = "%d%% %s" % (day["pop"], "snow" if day["code"] in SNOW_CODES else "rain")
            d.text((cx - text_w(d, s, f_pop) / 2, top + 206 * u), s, font=f_pop, fill=grey)

    if cfg.get("show_updated_time"):
        f_up = font("Regular", 22 * u)
        s = "Updated " + now.strftime("%-I:%M %p")
        d.text((W - mx - text_w(d, s, f_up), H - 34 * u), s, font=f_up, fill=150)

    if cfg["landscape"] and cfg.get("rotate_degrees"):
        img = img.rotate(cfg["rotate_degrees"], expand=True)
    return img


def draw_hourly(d, hours, x0, x1, top, u, metric=False):
    """Sentence plus one bar per hour. Black bars: rain is more likely than not."""
    f_title = font("SemiBold", 38 * u)
    f_lab = font("Medium", 25 * u)
    d.text((x0, top + 18 * u), rain_summary(hours), font=f_title, fill=0)
    if not hours:
        return
    total = sum(h["amount"] for h in hours)
    note = "Chance per hour"
    if total >= (0.05 if not metric else 1):
        note += "  ·  " + ("%.1f mm" if metric else "%.1f in") % total + " total"
    if text_w(d, rain_summary(hours), f_title) + text_w(d, note, f_lab) + 40 * u < x1 - x0:
        d.text((x1, top + 28 * u), note, font=f_lab, fill=90, anchor="ra")

    axis_w = 82 * u                 # room for the 50% / 100% labels
    left, base, full = x0 + axis_w, top + 252 * u, 146 * u
    for pct in (50, 100):
        gy = base - full * pct / 100
        d.line([left, gy, x1, gy], fill=200, width=max(1, int(2 * u)))
        d.text((left - 12 * u, gy), "%d%%" % pct, font=f_lab, fill=90, anchor="rm")

    slot = (x1 - left) / HOURS_SHOWN
    for i, h in enumerate(hours):
        bx = left + slot * i
        bh = full * h["pop"] / 100
        if bh >= 1:
            pad = 5 * u
            d.rounded_rectangle([bx + pad, base - bh, bx + slot - pad, base],
                                radius=min(5 * u, bh / 2),
                                fill=0 if h["pop"] >= LIKELY else 150,
                                corners=(True, True, False, False))
        if i % 3 == 0:              # time label sits under the start of its hour
            d.line([bx, base, bx, base + 8 * u], fill=0, width=max(1, int(2 * u)))
            lab = "Now" if i == 0 else hour_text(h["start"])
            d.text((bx, base + 10 * u), lab, font=f_lab, fill=0,
                   anchor="la" if i == 0 else "ma")
    d.line([left, base, x1, base], fill=0, width=max(2, int(2 * u)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "dashboard.png"))
    ap.add_argument("--sample", action="store_true", help="offline sample data")
    ap.add_argument("--view", choices=["auto", "weather", "morning"], default="auto")
    ap.add_argument("--now", help="pretend it is this local time, e.g. 2026-12-28T07:42")
    a = ap.parse_args()

    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(a.config):
        with open(a.config) as fh:
            user = json.load(fh)
        user["morning_view"] = {**cfg["morning_view"], **user.get("morning_view", {})}
        cfg.update(user)
    zone = ZoneInfo(cfg["timezone"])
    now = dt.datetime.fromisoformat(a.now).replace(tzinfo=zone) if a.now else dt.datetime.now(zone)

    if a.sample:
        wx, alert = sample_data(now)
    else:
        wx, alert = fetch_weather(cfg), None

    img = None
    if a.view != "weather":
        try:                 # a problem here must never stop the weather screen
            import morning
            if a.view == "morning" or morning.is_morning(cfg, now):
                extras = morning.sample_extras(cfg) if a.sample else morning.gather(cfg, now)
                if not a.sample:
                    alert = fetch_alert(cfg)
                img = morning.render_morning(cfg, wx, alert, extras, now)
        except Exception as e:
            print("morning screen failed, showing weather:", repr(e), file=sys.stderr)
    if img is None:
        img = render(cfg, wx, now)
    tmp = a.out + ".tmp.png"
    img.save(tmp, optimize=True)
    os.replace(tmp, a.out)   # atomic, so the Kindle never fetches a half-written file
    print("wrote", a.out, img.size)


if __name__ == "__main__":
    main()
