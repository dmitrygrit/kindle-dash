"""
Morning "before you leave" screen: umbrella and coat advice, subway status,
live or scheduled bus times, a rain chart and a 5-day forecast. render.py shows it
during the hours set under "morning_view" in config.json (all day unless changed).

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

from render import (HOURS_SHOWN, LIKELY, POSSIBLE, SNOW_CODES, UA, describe, draw_icon, font,
                    hour_text, http_json, next_hours, rain_summary, text_w, wind_text)

HERE = os.path.dirname(os.path.abspath(__file__))
TIMES_FILE = os.path.join(HERE, "bus_times.json")

BUS_GTFS = "https://rrgtfsfeeds.s3.amazonaws.com/gtfs_m.zip"           # Manhattan buses
SUBWAY_GTFS = "https://rrgtfsfeeds.s3.amazonaws.com/gtfs_subway.zip"
ALERTS = "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fsubway-alerts.json"
BUS_LIVE = "https://bustime-classic.mta.info/api/siri/stop-monitoring.json?"

GOOD, NOT_RUNNING, UNKNOWN = "Good service", "Not running", "Status unavailable"


def is_morning(cfg, now):
    m = cfg["morning_view"]
    if not m["enabled"] or (m["weekdays_only"] and now.weekday() >= 5):
        return False
    return m["start_hour"] <= now.hour < m["end_hour"]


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


def times_on(tt, day):
    """(bus times as datetimes, is_exact) for one service day. The MTA writes
    buses after midnight as 24:06 and so on. If that day's timetable is not
    published yet, use the most common recent one for this kind of day."""
    days = tt["days"]
    exact = day.isoformat() in days
    times = days.get(day.isoformat())
    if not exact:
        same = [tuple(t) for d, t in days.items()
                if (dt.date.fromisoformat(d).weekday() < 5) == (day.weekday() < 5)]
        times = collections.Counter(same).most_common(1)[0][0] if same else []
    midnight = dt.datetime.combine(day, dt.time())
    return [midnight + dt.timedelta(hours=int(t[:2]), minutes=int(t[3:])) for t in times], exact


def next_buses(tt, now):
    """(next four times, is_exact), including late buses that belong to
    yesterday's timetable and, late at night, tomorrow's first ones."""
    if not tt:
        return [], True
    now = now.replace(second=0, microsecond=0, tzinfo=None)
    found = set()
    for shift in (-1, 0, 1):
        times, exact = times_on(tt, now.date() + dt.timedelta(days=shift))
        found |= {(t, exact) for t in times if t >= now}
    first = sorted(found)[:4]
    return [t.strftime("%H:%M") for t, _ in first], all(e for _, e in first)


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


CAUSE = re.compile(r"\b(?:because of|due to|(?:while|after) (?:we(?: we)?(?:'re|\u2019re)?|crews|the NYPD|NYPD|EMS|FDNY)"
                   r"(?: are| were)? \w+(?: (?:to|for|on|with))?)\s+(?:an?\s+|the\s+)?([^.]+)", re.I)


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


def advice_period(now):
    """(start, end, day name) the advice covers: from now, or 6 AM if that is later,
    up to 9 PM. After 9 PM it is about tomorrow."""
    hour = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    day, name = hour.replace(hour=0), "today"
    if hour.hour >= 21:
        day, name = day + dt.timedelta(days=1), "tomorrow"
    return max(hour, day + dt.timedelta(hours=6)), day + dt.timedelta(hours=21), name


def umbrella_advice(wx, now):
    """(icon, headline, detail) for the period above."""
    start, end, day = advice_period(now)
    hours = [h for h in next_hours(wx["hours"], now) if start <= h["start"] < end]
    if not hours:
        return describe(wx["code"])[0], "Check the sky", "Rain forecast unavailable"
    peak = max(h["pop"] for h in hours)
    detail = rain_summary(hours).replace("all day and night", "all day")
    if start > now.replace(tzinfo=None):     # these hours haven't begun yet
        detail = detail.replace("now until", "until")
    if day == "tomorrow" and ", then" not in detail:    # a long line has no room
        detail += " tomorrow"
    if peak < POSSIBLE:
        kind = describe(wx["code"])[0]
        return "cloud" if kind in ("rain", "snow", "storm") else kind, "No umbrella needed", detail
    if detail.startswith("Snow"):
        return "snow", "Expect snow" if peak >= LIKELY else "Snow possible", detail
    if peak >= LIKELY:
        return "umbrella", "Take an umbrella", detail
    return "umbrella", "Maybe an umbrella", detail


def coat_advice(wx, now):
    start, end, day = advice_period(now)
    feels = [f for t, f in wx.get("feels_hours", []) if start <= t < end]
    if not feels:                            # no hourly forecast: go by right now
        feels, day = [wx["feels"]], "now"
    lo, hi = min(feels), max(feels)
    f = lo if wx.get("fahrenheit", True) else lo * 9 / 5 + 32
    word = next((w for limit, w in ((20, "Bundle up"), (38, "Wear a warm coat"), (52, "Wear a coat"),
                                    (64, "Bring a light jacket")) if f < limit), "No coat needed")
    a, b = round(lo), round(hi)
    return word, "Feels like %d° %s" % (a, day) if a == b else "Feels like %d° to %d° %s" % (a, b, day)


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
    return {"timetable": tt, "live": attempt("live buses", fetch_live, m, now), "subway": status}


def sample_extras(cfg):
    lines = cfg["morning_view"]["subway_lines"]
    status = {l: (GOOD, "") for l in lines}
    for l in lines[1:3]:
        status[l] = ("Delays", "Signal problems at 96 St")
    every = ["%02d:%02d" % (h, m) for h in range(24) for m in (4, 17, 31, 46)]
    day = dt.date.today()
    days = {(day + dt.timedelta(days=i)).isoformat(): every for i in range(-7, 8)}
    return {"timetable": {"stop_name": "Amsterdam Av & W 89 St", "days": days},
            "subway": status}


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

    rule(20)
    T(MX, 79, "Before you leave", "Bold", 56)
    T(R, 79, now.strftime("%a, %b ") + str(now.day), "Bold", 56, a="rs")
    rule(98)

    # weather, and what to take
    unit = "F" if cfg["units"] == "fahrenheit" else "C"
    T(MX + 8, 258, "%d°%s" % (round(wx["temp"]), unit), "Bold", 170, max_w=510)
    T(MX + 14, 307, "Feels %d°  ·  %s" % (round(wx["feels"]), wind_text(
        wx["wind"], wx["wind_dir"], cfg["units"])), "Regular", 32, GREY, max_w=520)
    icon, head, detail = umbrella_advice(wx, now)
    if icon == "sun" and not wx["is_day"]:
        icon = "moon"
    size = int(170 * u)
    img.paste(draw_umbrella(size) if icon == "umbrella" else draw_icon(icon, size, 7 * u),
              (int(600 * u), int(124 * u)))
    x = 826
    T(x, 153, head, "Bold", 48, max_w=R - x)
    T(x, 195, detail, "Regular", 32, GREY, max_w=R - x)
    head, detail = coat_advice(wx, now)
    T(x, 263, head, "Bold", 48, max_w=R - x)
    if alert:                                # weather warnings matter more than the range
        T(x, 306, alert, "Bold", 32, max_w=R - x)
    else:
        T(x, 306, detail, "Regular", 32, GREY, max_w=R - x)
    rule(328)

    # chance of rain, hour by hour: black bars mean more likely than not
    hours = next_hours(wx["hours"], now)
    wet = [h["code"] in SNOW_CODES for h in hours if h["pop"] >= POSSIBLE]
    kind = "snow" if wet and all(wet) else "rain or snow" if any(wet) else "rain"
    T(MX, 364, "Chance of %s" % kind, "SemiBold", 30)
    total = sum(h["amount"] for h in hours)
    imperial = cfg["units"] == "fahrenheit"
    if kind == "rain" and total >= (0.05 if imperial else 1):   # snow totals are melted water
        T(R, 364, ("%.1f in" if imperial else "%.1f mm") % total + " total", "Regular", 26, GREY, "rs")
    left, base, full = MX + 80, 488, 100
    for pct in (50, 100):
        gy = base - full * pct / 100
        d.line([left * u, gy * u, R * u, gy * u], fill=200, width=max(1, int(2 * u)))
        T(left - 12, gy, "%d%%" % pct, "Medium", 24, GREY, "rm")
    slot = (R - left) / HOURS_SHOWN
    for i, h in enumerate(hours):
        bx, bh = left + slot * i, full * h["pop"] / 100
        if bh >= 1:
            d.rectangle([(bx + 5) * u, (base - bh) * u, (bx + slot - 5) * u, base * u],
                        fill=0 if h["pop"] >= LIKELY else 150)
        if i % 3 == 0:                       # the label sits under the start of its hour
            d.line([bx * u, base * u, bx * u, (base + 7) * u], fill=0, width=max(1, int(2 * u)))
            T(bx, base + 30, "Now" if i == 0 else hour_text(h["start"]), "Medium", 25, 0,
              "ls" if i == 0 else "ms")
    d.line([left * u, base * u, R * u, base * u], fill=0, width=max(2, int(2 * u)))
    rule(532)

    # subway, left column
    T(MX, 576, "Subway downtown", "SemiBold", 38)
    lines = cfg["morning_view"]["subway_lines"][:4]
    for i, line in enumerate(lines):
        status, detail = extras["subway"][line]
        cy, off = 624 + i * 65, status in (NOT_RUNNING, UNKNOWN)
        d.ellipse([(MX + 2) * u, (cy - 28) * u, (MX + 58) * u, (cy + 28) * u],
                  fill=255 if off else 0, outline=0, width=max(2, int(3 * u)))
        T(MX + 30, cy, line, "Bold", 36, 0 if off else 255, "mm")
        tx, room = MX + 78, 776 - (MX + 78)
        weight = "Medium" if status in (GOOD, UNKNOWN) else "Bold"
        sw = width(status, weight, 36)
        if not detail or sw + 18 + width(detail, "Regular", 30) <= room:
            T(tx, cy, status, weight, 36, 0, "lm", room)
            if detail:
                T(tx + sw + 18, cy + 2, detail, "Regular", 30, GREY, "lm")
        else:                                # long explanation: put it underneath
            T(tx, cy - 14, status, weight, 33, 0, "lm", room)
            T(tx, cy + 17, detail, "Regular", 26, GREY, "lm", room)

    # bus, right column
    d.line([(x - 40) * u, 552 * u, (x - 40) * u, 848 * u], fill=170, width=max(1, int(2 * u)))
    T(x, 576, "%s bus uptown" % cfg["morning_view"]["bus_route"], "SemiBold", 38)
    tt = extras["timetable"]
    buses, exact = merge_buses(extras.get("live"), tt, now)
    if tt:
        T(x, 616, tt["stop_name"], "Regular", 30, GREY, max_w=R - x)
    if buses:
        is_live = buses[0][1]
        if is_live:
            label = "Live arrival" + ("" if all(b[1] for b in buses) else "  ·  grey is scheduled")
        else:
            label = "Next scheduled bus" if exact else "Usual time, today's not published"
        T(x, 718, hour12(buses[0][0]), "Bold", 104)
        T(x, 764, label, "Regular", 30, GREY, max_w=R - x)
        if buses[1:]:
            T(x, 834, "then", "Regular", 36, GREY)
            bx, gap = x + 96, 34
            total = sum(width(hour12(t), "Bold", 52) for t, _ in buses[1:])
            if len(buses) > 2:
                gap = min(gap, (R - bx - total) / (len(buses) - 2))
            for t, live in buses[1:]:
                grey = is_live and not live
                T(bx, 834, hour12(t), "Medium" if grey else "Bold", 52, 110 if grey else 0)
                bx += width(hour12(t), "Bold", 52) + gap
    else:
        T(x, 720, "Times unavailable",
          "SemiBold", 44, max_w=R - x)
    rule(868)

    # today and the next 4 days
    days = wx["days"][:5]
    col, isz = (R - MX) / 5, 88
    for k, day in enumerate(days):
        hi, lo = "%d°" % round(day["hi"]), "%d°" % round(day["lo"])
        f = min(1, (col - isz - 40) / (width(hi, "Bold", 46) + 10 + width(lo, "Medium", 35)))
        big, small = 46 * f, 35 * f          # three-digit temperatures need a little less
        wh = width(hi, "Bold", big)
        cx = MX + col * k + (col - isz - 14 - wh - 10 - width(lo, "Medium", small)) / 2
        img.paste(draw_icon(describe(day["code"])[0], int(isz * u), 5 * u),
                  (int(cx * u), int(900 * u)))
        tx = cx + isz + 14
        name = "Today" if k == 0 else dt.date.fromisoformat(day["date"]).strftime("%a")
        T(tx, 912, name, "SemiBold", 36)
        T(tx, 961, hi, "Bold", big)
        T(tx + wh + 10, 961, lo, "Medium", small, GREY)
        if day["pop"] >= 20:
            T(tx, 1000, "%d%% %s" % (day["pop"], "snow" if day["code"] in SNOW_CODES else "rain"),
              "Regular", 28, GREY)
    if cfg.get("show_updated_time"):
        T(R, 1052, "Updated " + now.strftime("%-I:%M %p"), "Regular", 22, 130, "rs")

    if cfg.get("rotate_degrees"):
        img = img.rotate(cfg["rotate_degrees"], expand=True)
    return img
