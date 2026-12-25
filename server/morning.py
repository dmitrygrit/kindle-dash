"""
Morning "before you leave" screen: umbrella and coat advice, subway status,
live or scheduled bus times and air quality. render.py shows it on the days and hours
set under "morning_view" in config.json.

Every source except the weather is optional: if one fails, its part of the
screen says so and the rest is still drawn.
"""
import collections
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile

from PIL import Image, ImageDraw

from render import (LIKELY, POSSIBLE, SNOW_CODES, UA, describe, draw_icon, font,
                    http_json, next_hours, rain_summary, text_w, wind_text)

HERE = os.path.dirname(os.path.abspath(__file__))
TIMES_FILE = os.path.join(HERE, "bus_times.json")

BUS_GTFS = "https://rrgtfsfeeds.s3.amazonaws.com/gtfs_m.zip"           # Manhattan buses
SUBWAY_GTFS = "https://rrgtfsfeeds.s3.amazonaws.com/gtfs_subway.zip"
ALERTS = "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fsubway-alerts.json"
BUS_LIVE = "https://bustime-classic.mta.info/api/siri/stop-monitoring.json?"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality?"

GOOD, NOT_RUNNING, UNKNOWN = "Good service", "Not running", "Status unavailable"


def is_morning(cfg, now):
    m = cfg["morning_view"]
    return bool(m["enabled"]) and now.weekday() < 5 and m["start_hour"] <= now.hour < m["end_hour"]


def attempt(what, fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        print("%s failed: %s" % (what, e), file=sys.stderr)
        return None


# --------------------------------------------------------------------------
# Timetable (MTA static schedules, no key needed)
# --------------------------------------------------------------------------

def service_days(z, first, last):
    """{date: set of service ids running that day}, with holidays applied."""
    def rows(name):
        return csv.DictReader(io.TextIOWrapper(z.open(name), "utf-8-sig"))
    names = "monday tuesday wednesday thursday friday saturday sunday".split()
    cal = list(rows("calendar.txt"))
    out, day = {}, first
    while day <= last:
        s = day.strftime("%Y%m%d")
        out[day.isoformat()] = {r["service_id"] for r in cal
                                if r[names[day.weekday()]] == "1"
                                and r["start_date"] <= s <= r["end_date"]}
        day += dt.timedelta(days=1)
    for r in rows("calendar_dates.txt"):
        day = dt.datetime.strptime(r["date"], "%Y%m%d").date().isoformat()
        if day in out:
            (out[day].add if r["exception_type"] == "1" else out[day].discard)(r["service_id"])
    return out


def open_zip(url, tmp):
    path = os.path.join(tmp, "gtfs.zip")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    return zipfile.ZipFile(path)


def download_times(m, today):
    first, last = today - dt.timedelta(days=21), today + dt.timedelta(days=14)
    stop, route = m["bus_stop_id"], m["bus_route"]
    out = {"checked": today.isoformat(), "route": route, "stop_id": stop}
    with tempfile.TemporaryDirectory() as tmp:
        with open_zip(BUS_GTFS, tmp) as z:
            days = service_days(z, first, last)
            with z.open("stops.txt") as f:
                names = {r["stop_id"]: r["stop_name"]
                         for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig"))}
            if stop not in names:
                raise ValueError("bus stop %s is not in the MTA timetable" % stop)
            out["stop_name"] = names[stop].title().replace("/", " & ")
            with z.open("trips.txt") as f:
                service = {r["trip_id"]: r["service_id"]
                           for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig"))
                           if r["route_id"] == route}
            by_service = collections.defaultdict(set)
            with z.open("stop_times.txt") as f:
                for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                    if r["stop_id"] == stop and r["trip_id"] in service:
                        by_service[service[r["trip_id"]]].add(r["departure_time"][:5])
            if not by_service:
                raise ValueError("%s does not use bus stop %s" % (route, stop))
            out["days"] = {d: sorted(set().union(*(by_service.get(s, set()) for s in ids)))
                           for d, ids in days.items()}
            out["days"] = {d: t for d, t in out["days"].items() if t}
    with tempfile.TemporaryDirectory() as tmp:
        with open_zip(SUBWAY_GTFS, tmp) as z:
            days = service_days(z, today, last)
            runs = collections.defaultdict(set)
            with z.open("trips.txt") as f:
                for r in csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")):
                    runs[r["service_id"]].add(r["route_id"])
    out["not_running"] = {}
    for d, ids in days.items():
        running = set().union(*(runs[s] for s in ids))
        off = [l for l in m["subway_lines"] if l not in running]
        if running and off:
            out["not_running"][d] = off
    return out


def timetable(m, today):
    """The saved timetable, downloaded again once a day or when the stop changes."""
    old = None
    if os.path.exists(TIMES_FILE):
        old = attempt("reading saved bus times", lambda: json.load(open(TIMES_FILE)))
    if old and (old.get("stop_id"), old.get("route")) != (m["bus_stop_id"], m["bus_route"]):
        old = None
    if old and old["checked"] == today.isoformat():
        return old
    new = attempt("timetable download", download_times, m, today)
    if new:
        with open(TIMES_FILE, "w") as f:
            json.dump(new, f, indent=0, sort_keys=True)
            f.write("\n")
    return new or old


def next_buses(tt, now):
    """(times, is_exact). If the MTA has not published today's timetable yet,
    use the most common recent one for this kind of day."""
    if not tt:
        return [], True
    today, days = now.date(), tt["days"]
    exact = today.isoformat() in days
    if exact:
        times = days[today.isoformat()]
    else:
        same = [tuple(t) for d, t in days.items()
                if (dt.date.fromisoformat(d).weekday() < 5) == (today.weekday() < 5)]
        if not same:
            return [], True
        times = collections.Counter(same).most_common(1)[0][0]
    return [t for t in times if t >= now.strftime("%H:%M")][:4], exact


# --------------------------------------------------------------------------
# Live bus arrivals (needs a free MTA Bus Time key in MTA_BUS_KEY)
# --------------------------------------------------------------------------

def fetch_live(m, now):
    """Predicted arrivals at the stop as datetimes, or None without a key.
    The key is never printed: the GitHub logs of a public repository are public."""
    key = os.environ.get("MTA_BUS_KEY", "").strip()
    if not key:
        return None
    q = {"key": key, "version": 2, "OperatorRef": "MTA", "MonitoringRef": m["bus_stop_id"],
         "LineRef": "MTA NYCT_" + m["bus_route"], "MaximumStopVisits": 6}
    out = live_times(http_json(BUS_LIVE + urllib.parse.urlencode(q)), now)
    print("live buses: %d found" % len(out))
    return out


def live_times(d, now):
    delivery = d["Siri"]["ServiceDelivery"]["StopMonitoringDelivery"]
    out = []
    for part in delivery if isinstance(delivery, list) else [delivery]:
        if part.get("ErrorCondition"):
            raise ValueError("the MTA answered with an error")
        for visit in part.get("MonitoredStopVisit") or []:
            trip = visit["MonitoredVehicleJourney"]
            call = trip.get("MonitoredCall") or {}
            if "cancel" in ("%s %s" % (trip.get("VehicleStatus"), call.get("ArrivalStatus"))).lower():
                continue
            t = call.get("ExpectedArrivalTime") or call.get("ExpectedDepartureTime")
            if t:                            # no prediction means no usable time
                t = dt.datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(now.tzinfo)
                if now - dt.timedelta(minutes=1) <= t <= now + dt.timedelta(minutes=90):
                    out.append(t)
    return sorted(out)


def merge_buses(live, tt, now):
    """([(time, is_live)], exact): live buses first, then scheduled ones that are
    clearly later than the last live bus, so the same bus isn't listed twice."""
    live = live or []
    after = live[-1] + dt.timedelta(minutes=6) if live else now
    if after.date() != now.date():
        return [(t.strftime("%H:%M"), True) for t in live[:4]], True
    planned, exact = next_buses(tt, after)
    rows = [(t.strftime("%H:%M"), True) for t in live] + [(t, False) for t in planned]
    return rows[:4], exact


# --------------------------------------------------------------------------
# Subway alerts
# --------------------------------------------------------------------------

UPTOWN = re.compile(r"\b(uptown|northbound|bronx-bound|(?:242|241|148|145) St-bound|Bedford Pk Blvd-bound)\b", re.I)
DOWNTOWN = re.compile(r"\b(downtown|southbound|brooklyn-bound|both directions)\b", re.I)
# MTA priority numbers at or below this are notices, not disruptions.
LAST_NOTICE = 11


# Stations above 96 St on these lines. A train that only skips stops up there
# makes no difference to someone boarding on the Upper West Side to go downtown.
NORTH = ({str(n) for r in (range(101, 120), range(201, 228), (301, 302)) for n in r}
         | {"D%02d" % n for n in range(1, 14)} | {"A%02d" % n for n in range(2, 19)})


def only_skips_north(kind, alert):
    stops = {s["stop_id"].rstrip("NS") for s in alert.get("informed_entity", []) if s.get("stop_id")}
    return "skipped" in kind.lower() and bool(stops) and stops <= NORTH


def english(text):
    items = (text or {}).get("translation", [])
    best = [t["text"] for t in items if t.get("language") == "en"] or [t["text"] for t in items]
    # the MTA writes line names in brackets, e.g. "Downtown [2][3] trains"
    text = re.sub(r"\[(\w+)\]\s*(?=\[)", r"\1/", best[0]) if best else ""
    return re.sub(r"\s+", " ", re.sub(r"\[(\w+)\]", r"\1", text)).strip()


CAUSE = re.compile(r"\b(?:because of|due to|while we (?:address|investigate|fix|respond to|remove)|"
                   r"after we (?:addressed|fixed|removed))\s+(?:an?\s+)?([^.]+)", re.I)


def short_reason(header):
    """Just the cause ('Signal problems at 96 St') when the MTA gives one."""
    m = CAUSE.search(header)
    return m[1][:1].upper() + m[1][1:].strip() if m else header


def subway_status(feed, lines, now):
    """{line: (status, detail)} for downtown trains, worst current problem first."""
    ts, found = now.timestamp(), {}
    for ent in feed["entity"]:
        a = ent.get("alert") or {}
        periods = a.get("active_period") or [{}]
        if not any(int(p.get("start") or 0) <= ts and
                   (not int(p.get("end") or 0) or ts < int(p["end"])) for p in periods):
            continue
        header = english(a.get("header_text"))
        if UPTOWN.search(header) and not DOWNTOWN.search(header):
            continue
        kind = (a.get("transit_realtime.mercury_alert") or {}).get("alert_type", "Service change")
        if only_skips_north(kind, a):
            continue
        for sel in a.get("informed_entity", []):
            line = sel.get("route_id")
            if line not in lines:
                continue
            order = (sel.get("transit_realtime.mercury_entity_selector") or {}).get("sort_order", "")
            tail = order.rsplit(":", 1)[-1]
            rank = int(tail) if tail.isdigit() else LAST_NOTICE + 1
            if rank == 1:
                found.setdefault(line, (1, NOT_RUNNING, ""))
            elif rank > LAST_NOTICE and rank > found.get(line, (0,))[0]:
                label = kind.split(" - ")[-1]
                found[line] = (rank, label[:1].upper() + label[1:].lower(), short_reason(header))
    return {l: found[l][1:] if l in found else (GOOD, "") for l in lines}


# --------------------------------------------------------------------------
# Advice
# --------------------------------------------------------------------------

def hour12(t):
    h, m = map(int, t.split(":"))
    return "%d:%02d" % ((h - 1) % 12 + 1, m)


def umbrella_advice(wx, now):
    """(icon, headline, detail) for the rest of the day, up to 9 PM."""
    hours = [h for h in next_hours(wx["hours"], now)
             if h["start"].date() == now.date() and h["start"].hour < 21]
    if not hours:
        return describe(wx["code"])[0], "Check the sky", "Rain forecast unavailable"
    peak = max(h["pop"] for h in hours)
    detail = rain_summary(hours).replace("all day and night", "all day")
    if peak < POSSIBLE:
        kind = describe(wx["code"])[0]
        return "cloud" if kind in ("rain", "snow", "storm") else kind, "No umbrella needed", detail
    if detail.startswith("Snow"):
        return "snow", "Expect snow" if peak >= LIKELY else "Snow possible", detail
    if peak >= LIKELY:
        return "umbrella", "Take an umbrella", detail
    return "umbrella", "Maybe an umbrella", detail


def coat_advice(wx, now):
    feels = [f for t, f in wx.get("feels_hours", [])
             if t.date() == now.date() and now.hour <= t.hour < 21] or [wx["feels"]]
    lo, hi = min(feels), max(feels)
    f = lo if wx.get("fahrenheit", True) else lo * 9 / 5 + 32
    word = next((w for limit, w in ((20, "Bundle up"), (38, "Wear a warm coat"), (52, "Wear a coat"),
                                    (64, "Bring a light jacket")) if f < limit), "No coat needed")
    a, b = round(lo), round(hi)
    return word, "Feels like %d° today" % a if a == b else "Feels like %d° to %d° today" % (a, b)


def air_words(aqi):
    for top, word, note in ((50, "Good", "Fine for a walk or run"),
                            (100, "Moderate", "Fine for most people"),
                            (150, "Caution", "Sensitive people should take it easy"),
                            (200, "Unhealthy", "Cut back on outdoor exercise"),
                            (300, "Very unhealthy", "Stay indoors if you can")):
        if aqi <= top:
            return word, note
    return "Hazardous", "Stay indoors"


def fetch_air(cfg):
    q = {"latitude": cfg["latitude"], "longitude": cfg["longitude"],
         "current": "us_aqi", "timezone": cfg["timezone"]}
    v = http_json(AIR + urllib.parse.urlencode(q))["current"]["us_aqi"]
    return None if v is None else round(v)


def gather(cfg, now):
    """Everything the screen needs besides the weather."""
    m = cfg["morning_view"]
    tt = timetable(m, now.date())
    feed = attempt("subway alerts", http_json, ALERTS)
    status = attempt("reading subway alerts", subway_status, feed, m["subway_lines"], now) if feed else None
    status = status or {l: (UNKNOWN, "") for l in m["subway_lines"]}
    for l in (tt or {}).get("not_running", {}).get(now.date().isoformat(), []):
        if l in status:
            status[l] = (NOT_RUNNING, "Holiday schedule" if now.weekday() < 5 else "Weekdays only")
    return {"timetable": tt, "live": attempt("live buses", fetch_live, m, now), "subway": status, "air": attempt("air quality", fetch_air, cfg)}


def sample_extras(cfg):
    lines = cfg["morning_view"]["subway_lines"]
    status = {l: (GOOD, "") for l in lines}
    for l in lines[1:3]:
        status[l] = ("Delays", "Signal problems at 96 St")
    every = ["%02d:%02d" % (h, m) for h in range(24) for m in (4, 17, 31, 46)]
    day = dt.date.today()
    days = {(day + dt.timedelta(days=i)).isoformat(): every for i in range(-7, 8)}
    return {"timetable": {"stop_name": "Amsterdam Av & W 89 St", "days": days},
            "subway": status, "air": 42}


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------

def draw_umbrella(size):
    n = size * 4
    im = Image.new("L", (n, n), 255)
    d = ImageDraw.Draw(im)
    c, w, r, top, base = n / 2, int(n * .035), n * .40, n * .14, n * .54
    canopy = Image.new("L", (n, n), 0)
    m = ImageDraw.Draw(canopy)
    m.pieslice([c - r, top, c + r, top + 2 * r], 180, 360, fill=255)
    for k in range(3):                       # scalloped lower edge
        x = c - r + k * 2 * r / 3
        m.ellipse([x, base - r * .16, x + 2 * r / 3, base + r * .16], fill=0)
    im.paste(0, mask=canopy)
    d.line([c, n * .07, c, n * .82], fill=0, width=w)
    d.arc([c - n * .14 + w / 2, n * .74, c + w / 2, n * .90], 0, 180, fill=0, width=w)
    return im.resize((size, size), Image.LANCZOS)


def render_morning(cfg, wx, alert, extras, now):
    pw, ph = cfg["screen_width"], cfg["screen_height"]
    u = min(ph / 1448, pw / 1072)            # designed on a 1448 x 1072 landscape canvas
    W, H = ph, pw
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    MX, R, GREY = 48, W / u - 48, 80
    width = lambda t, wt, sz: text_w(d, t, font(wt, sz * u)) / u

    def T(x, y, t, wt, sz, fill=0, a="ls", max_w=None):
        """Draw text, shrinking a little and then cutting it to fit max_w."""
        if max_w:
            floor = sz * .8
            while sz > floor and width(t, wt, sz) > max_w:
                sz -= 1
            if width(t, wt, sz) > max_w:
                while t and width(t + "…", wt, sz) > max_w:
                    t = t[:-1]
                t = t.rstrip(" ,.;") + "…"
        d.text((x * u, y * u), t, font=font(wt, sz * u), fill=fill, anchor=a)

    def rule(y):
        d.line([MX * u, y * u, R * u, y * u], fill=0, width=max(2, int(2 * u)))

    rule(28)
    T(MX, 118, "Before you leave", "Bold", 74)
    T(R, 118, now.strftime("%a, %b ") + str(now.day), "Bold", 74, a="rs")
    rule(152)

    # weather, and what to take
    unit = "F" if cfg["units"] == "fahrenheit" else "C"
    T(MX + 16, 346, "%d°%s" % (round(wx["temp"]), unit), "Bold", 190, max_w=510)
    T(MX + 22, 410, "Feels %d°  ·  %s" % (round(wx["feels"]), wind_text(
        wx["wind"], wx["wind_dir"], cfg["units"])), "Regular", 34, GREY, max_w=520)
    icon, head, detail = umbrella_advice(wx, now)
    if icon == "sun" and not wx["is_day"]:
        icon = "moon"
    size = int(190 * u)
    img.paste(draw_umbrella(size) if icon == "umbrella" else draw_icon(icon, size, 7 * u),
              (int(590 * u), int(200 * u)))
    x = 826
    T(x, 232, head, "Bold", 52, max_w=R - x)
    T(x, 278, detail, "Regular", 34, GREY, max_w=R - x)
    head, detail = coat_advice(wx, now)
    T(x, 358, head, "Bold", 52, max_w=R - x)
    if alert:                                # weather warnings matter more than the range
        T(x, 404, alert, "Bold", 34, max_w=R - x)
    else:
        T(x, 404, detail, "Regular", 34, GREY, max_w=R - x)
    rule(440)

    # subway, left column
    T(MX, 496, "Subway downtown", "SemiBold", 38)
    lines = cfg["morning_view"]["subway_lines"][:4]
    for i, line in enumerate(lines):
        status, detail = extras["subway"][line]
        cy, off = 556 + i * 80, status in (NOT_RUNNING, UNKNOWN)
        d.ellipse([MX * u, (cy - 32) * u, (MX + 64) * u, (cy + 32) * u],
                  fill=255 if off else 0, outline=0, width=max(2, int(3 * u)))
        T(MX + 32, cy, line, "Bold", 40, 0 if off else 255, "mm")
        tx, room = MX + 88, 776 - (MX + 88)
        weight = "Medium" if status in (GOOD, UNKNOWN) else "Bold"
        sw = width(status, weight, 38)
        if not detail or sw + 18 + width(detail, "Regular", 32) <= room:
            T(tx, cy, status, weight, 38, 0, "lm", room)
            if detail:
                T(tx + sw + 18, cy + 2, detail, "Regular", 32, GREY, "lm")
        else:                                # long explanation: put it underneath
            T(tx, cy - 16, status, weight, 36, 0, "lm", room)
            T(tx, cy + 20, detail, "Regular", 27, GREY, "lm", room)

    # bus, right column
    d.line([(x - 40) * u, 462 * u, (x - 40) * u, 836 * u], fill=170, width=max(1, int(2 * u)))
    T(x, 496, "%s bus uptown" % cfg["morning_view"]["bus_route"], "SemiBold", 38)
    tt = extras["timetable"]
    buses, exact = merge_buses(extras.get("live"), tt, now)
    if tt:
        T(x, 540, tt["stop_name"], "Regular", 32, GREY, max_w=R - x)
    if buses:
        is_live = buses[0][1]
        if is_live:
            label = "Live arrival" + ("" if all(b[1] for b in buses) else "  ·  grey is scheduled")
        else:
            label = "Next scheduled bus" if exact else "Usual time, today's not published"
        T(x, 660, hour12(buses[0][0]), "Bold", 116)
        T(x, 712, label, "Regular", 32, GREY, max_w=R - x)
        if buses[1:]:
            T(x, 800, "then", "Regular", 38, GREY)
            bx = x + 96
            for t, live in buses[1:]:
                grey = is_live and not live
                T(bx, 800, hour12(t), "Medium" if grey else "Bold", 52, 110 if grey else 0)
                bx += width(hour12(t), "Bold", 52) + 34
    else:
        T(x, 640, "No more buses today" if tt and exact and tt["days"] else "Times unavailable",
          "SemiBold", 44, max_w=R - x)
    rule(860)

    # air quality
    T(MX, 912, "Air quality", "SemiBold", 38)
    aqi = extras["air"]
    if aqi is None:
        T(MX, 990, "Unavailable right now", "SemiBold", 44)
    else:
        word, note = air_words(aqi)
        T(MX, 1000, str(aqi), "Bold", 84)
        T(MX + width(str(aqi), "Bold", 84) + 24, 1000, word, "Bold", 46)
        x0, y = 590, 912
        seg = (R - x0) / 4                   # four equal bands of 50 points
        for i, name in enumerate(("Good", "Moderate", "Caution", "Unhealthy")):
            a = x0 + i * seg
            d.rectangle([a * u, y * u, (a + seg - 6) * u, (y + 22) * u], fill=(215, 165, 105, 40)[i])
            T(a, y + 56, name, "Regular", 27, GREY)
        px = x0 + min(aqi, 200) / 50 * seg
        d.polygon([(px * u, (y - 4) * u), ((px - 15) * u, (y - 28) * u),
                   ((px + 15) * u, (y - 28) * u)], fill=0)
        T(x0, 1018, note, "Medium", 32)
    if cfg.get("show_updated_time"):
        T(R, 1052, "Updated " + now.strftime("%-I:%M %p"), "Regular", 22, 130, "rs")

    if cfg.get("rotate_degrees"):
        img = img.rotate(cfg["rotate_degrees"], expand=True)
    return img
