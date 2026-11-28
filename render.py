#!/usr/bin/env python3
"""Kindle solar dashboard: renders e-ink friendly PNGs from Growatt inverter data
that Grott stores in InfluxDB 2.x.

    render.py --config /etc/kindle-dash/config.ini --loop 10   run as a service
    render.py --config ...                                     render once
    render.py --config ... --preview                           write preview-*.png here

Settings live in config.ini (see config.example.ini); anything not set there
keeps the default below. The only dependency is Pillow (apt install python3-pil).
"""
import configparser, csv, io, math, os, sys, time, urllib.request, urllib.parse
from datetime import datetime, timedelta, time as dtime, timezone
from zoneinfo import ZoneInfo
from PIL import Image, ImageDraw, ImageFont

# ---------------- defaults (override in config.ini) ----------------
INFLUX_URL  = "http://localhost:8086"
ORG         = "home"
BUCKET      = "solar"
MEAS        = ""           # Grott uses the inverter serial as the measurement; empty = don't filter
TOKEN_FILE  = "/etc/kindle-dash/token"
TZ          = ZoneInfo("Europe/London")
NIGHT_START = "00:00"      # cheap rate window, local time (can cross midnight)
NIGHT_END   = "07:00"
NIGHT_CLOCK = "local"      # "local" = clock time all year, "GMT" = meter stays on GMT in summer
OUT_DIR     = "/var/www/kindle"   # kindle.png (today), kindle-week.png, kindle-month.png
WEEK_GRAPH  = "bars"       # "line" = power over the week, "bars" = one bar per day
MONTH_GRAPH = "bars"       # same choice for the month view
PERIOD_EVERY_MIN = 5       # how often the week and month images are redrawn
ROTATE      = 90           # 90 or 270 depending on which way up the Kindle sits
STALE_MIN   = 5            # warn if newest reading is older than this
# greys on the graph (0 black, 255 white; the Kindle shows 16 levels, steps of 17)
SOLAR_GREY        = 102    # solar, drawn up to its full level (above the house line = spare/exported)
BATTERY_GREY      = 187    # battery covering the house, stacked on the solar
BATTERY_STYLE     = "grey"   # "grey" = solid BATTERY_GREY, "hatch" = diagonal lines
# whatever is left under the house line, not covered by solar or battery, is grid and stays white
NIGHT_GREY        = 238    # cheap rate band
MAX_KW      = 15           # readings above this are Grott glitches and get dropped
GAP_MIN     = 15           # break the graph where readings are missing for longer than this
AXIS_HEADROOM = 0.92       # tallest peak reaches this share of the graph height, just under the legend
# Grott stores power in 0.1 W and energy in 0.1 kWh for Growatt inverters.
P = 0.1                    # raw -> W
E = 0.1                    # raw -> kWh

# Grott field names, as written by a Growatt SPA (AC coupled battery) inverter.
# Other inverter types may name these differently: override them in [fields].
FIELDS = {
    "load":             "plocaloadtot",        # house load, 0.1 W
    "charge":           "pcharge1",            # battery charging, 0.1 W
    "discharge":        "pdischarge1",         # battery discharging, 0.1 W
    "solar":            "extraacpowertogrid",  # solar inverter output, 0.1 W
    "grid_import":      "pactousertot",        # from grid, 0.1 W
    "grid_export":      "pactogridtot",        # to grid, 0.1 W
    "soc":              "SOC",                 # battery state of charge, %
    "used_today":       "elocalload_tod",      # daily counters, 0.1 kWh, reset at midnight
    "charged_today":    "eharge1_tod",
    "discharged_today": "edischarge1_tod",
    "solar_today":      "eextratoday",
    "imported_today":   "etouser_tod",
    "exported_today":   "etogrid_tod",
}

# config.ini section/key -> setting above
SETTINGS = {
    ("influxdb", "url"): "INFLUX_URL", ("influxdb", "org"): "ORG",
    ("influxdb", "bucket"): "BUCKET", ("influxdb", "measurement"): "MEAS",
    ("influxdb", "token_file"): "TOKEN_FILE",
    ("tariff", "night_start"): "NIGHT_START", ("tariff", "night_end"): "NIGHT_END",
    ("tariff", "night_clock"): "NIGHT_CLOCK",
    ("output", "out_dir"): "OUT_DIR", ("output", "rotate"): "ROTATE",
    ("output", "period_every_min"): "PERIOD_EVERY_MIN",
    ("display", "week_graph"): "WEEK_GRAPH", ("display", "month_graph"): "MONTH_GRAPH",
    ("display", "axis_headroom"): "AXIS_HEADROOM", ("display", "solar_grey"): "SOLAR_GREY",
    ("display", "battery_grey"): "BATTERY_GREY", ("display", "battery_style"): "BATTERY_STYLE",
    ("display", "night_grey"): "NIGHT_GREY",
    ("data", "stale_min"): "STALE_MIN", ("data", "max_kw"): "MAX_KW", ("data", "gap_min"): "GAP_MIN",
    ("data", "power_scale"): "P", ("data", "energy_scale"): "E",
}

def load_config(path):
    """Apply config.ini on top of the defaults. Missing file = defaults only."""
    global TZ
    cp = configparser.ConfigParser()
    if not cp.read(path):
        print(f"note: no config at {path}, using defaults", file=sys.stderr)
        return
    g = globals()
    for (sect, key), name in SETTINGS.items():
        if cp.has_option(sect, key):
            raw = cp.get(sect, key).strip()
            g[name] = type(g[name])(raw) if not isinstance(g[name], str) else raw
    if cp.has_option("general", "timezone"):
        TZ = ZoneInfo(cp.get("general", "timezone").strip())
    if cp.has_section("fields"):
        for key, val in cp.items("fields"):
            if key in FIELDS:
                FIELDS[key] = val.strip()
# --------------------------------------------------------------------

FONT  = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONTB = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
def f(size, bold=False): return ImageFont.truetype(FONTB if bold else FONT, size)


# ---------------- data ----------------
def token():
    with open(TOKEN_FILE) as fh:
        return fh.read().strip()

def query(flux):
    """Run a Flux query, return list of dicts (one per row)."""
    url = f"{INFLUX_URL}/api/v2/query?" + urllib.parse.urlencode({"org": ORG})
    req = urllib.request.Request(url, data=flux.encode(), method="POST", headers={
        "Authorization": f"Token {token()}",
        "Content-Type": "application/vnd.flux",
        "Accept": "application/csv",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        text = r.read().decode()
    rows, header = [], None
    for rec in csv.reader(io.StringIO(text)):
        if not rec or all(c == "" for c in rec):
            header = None
            continue
        if header is None or ("_value" in rec and "_time" in rec):
            header = rec
            continue
        rows.append(dict(zip(header, rec)))
    return rows

def signed32(v):
    """Grott stores some signed registers as unsigned 32-bit, so -5 arrives as 4294967291."""
    return v - 2**32 if v >= 2**31 else v

def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def base(start):
    q = f'from(bucket: "{BUCKET}") |> range(start: {start}) '
    if MEAS:
        q += f'|> filter(fn: (r) => r._measurement == "{MEAS}") '
    return q

def field_filter(keys):
    return " or ".join(f'r._field == "{FIELDS[k]}"' for k in keys)

def by_key(keys):
    """Map Grott field names back to our own keys."""
    return {FIELDS[k]: k for k in keys}

LATEST_KEYS = ["soc", "charge", "discharge", "grid_import", "grid_export", "load", "solar",
               "used_today", "imported_today", "solar_today"]

def latest():
    """Newest value of each live reading, as {key: value}, plus the newest timestamp."""
    flux = (base("-30m") + f"|> filter(fn: (r) => {field_filter(LATEST_KEYS)}) "
            '|> last() |> keep(columns: ["_time", "_field", "_value"])')
    names = by_key(LATEST_KEYS)
    vals, newest = {}, None
    for r in query(flux):
        if r["_field"] not in names:
            continue
        vals[names[r["_field"]]] = signed32(float(r["_value"]))
        t = ts(r["_time"])
        newest = t if newest is None or t > newest else newest
    return vals, newest

def series(keys, start, every="2m"):
    """Averaged power readings, as {key: [(utc time, raw value)]}."""
    flux = (base(start) + f"|> filter(fn: (r) => {field_filter(keys)}) "
            f"|> filter(fn: (r) => r._value >= 0 and r._value <= {MAX_KW * 1000 / P}) "
            f'|> aggregateWindow(every: {every}, fn: mean, createEmpty: false, timeSrc: "_start") '
            '|> keep(columns: ["_time", "_field", "_value"])')
    names = by_key(keys)
    out = {k: [] for k in keys}
    for r in query(flux):
        if r["_field"] in names:
            out[names[r["_field"]]].append((ts(r["_time"]), float(r["_value"])))   # UTC, never ambiguous
    for v in out.values(): v.sort()
    return out

def raw(key, start):
    flux = (base(start) + f'|> filter(fn: (r) => r._field == "{FIELDS[key]}") '
            '|> keep(columns: ["_time", "_value"])')
    pts = [(ts(r["_time"]), float(r["_value"])) for r in query(flux)]
    pts.sort()
    return pts

ENERGY_KEYS = ["used_today", "charged_today", "solar_today", "discharged_today",
               "imported_today", "exported_today"]

def counter_steps(keys, start, every="30m"):
    """Energy per interval from the inverter's daily counters, as {key: [(t0, t1, kWh)]}.
    Uses the last reading of each 30 min window; a drop means the midnight reset."""
    flux = (base(start) + f"|> filter(fn: (r) => {field_filter(keys)}) "
            f"|> aggregateWindow(every: {every}, fn: last, createEmpty: false) "
            '|> keep(columns: ["_time", "_field", "_value"])')
    names = by_key(keys)
    pts = {k: [] for k in keys}
    for r in query(flux):
        if r["_field"] in names:
            pts[names[r["_field"]]].append((ts(r["_time"]), float(r["_value"])))
    out = {}
    for fld, p in pts.items():
        p.sort(); steps = []
        for (t0, v0), (t1, v1) in zip(p, p[1:]):
            d = v1 - v0 if v1 >= v0 else v1          # after a reset, everything since midnight
            hrs = max((t1 - t0).total_seconds() / 3600, 0.25)
            if 0 < d * E <= MAX_KW * hrs:             # skip glitch jumps
                steps.append((t0, t1, d * E))
        out[fld] = steps
    return out

def energy(steps, fld, t_from, t_to):
    return sum(k for t0, _, k in steps.get(fld, []) if t_from <= t0 < t_to)

def local_midnight(d):
    return datetime.combine(d, dtime(0), TZ)

def period_bounds(now, view):
    """(start, end, prev_start, prev_cut) as local datetimes."""
    today = now.date()
    if view == "week":
        start = local_midnight(today - timedelta(days=today.weekday()))
        end = local_midnight(start.date() + timedelta(days=7))
        prev_start = local_midnight(start.date() - timedelta(days=7))
    else:
        first = today.replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        prv = (first - timedelta(days=1)).replace(day=1)
        start, end, prev_start = local_midnight(first), local_midnight(nxt), local_midnight(prv)
    prev_cut = min(prev_start + (now - start), start, key=lambda x: x.timestamp())
    return start, end, prev_start, prev_cut

def hm(s):
    h, m = s.split(":"); return dtime(int(h), int(m))

def night_tz():
    return timezone.utc if NIGHT_CLOCK.upper() == "GMT" else TZ

def in_night(t):
    x = t.astimezone(night_tz()).time()
    a, b = hm(NIGHT_START), hm(NIGHT_END)
    return a <= x < b if a < b else (x >= a or x < b)

def night_bands(midnight):
    """Night windows overlapping the local day starting at `midnight`, as local datetimes."""
    ntz, a, b = night_tz(), hm(NIGHT_START), hm(NIGHT_END)
    day_end = datetime.combine(midnight.date() + timedelta(days=1), dtime(0), TZ)
    out = []
    base = midnight.astimezone(ntz).date()
    for k in (-1, 0, 1):
        dd = base + timedelta(days=k)
        s = datetime.combine(dd, a, ntz)
        e = datetime.combine(dd + timedelta(days=0 if a < b else 1), b, ntz)
        s, e = max(s, midnight, key=lambda x: x.timestamp()), min(e, day_end, key=lambda x: x.timestamp())
        if s.timestamp() < e.timestamp(): out.append((s.astimezone(TZ), e.astimezone(TZ)))
    return out

def night_split(counter):
    """Split today's grid import counter into night vs peak kWh."""
    night = peak = 0.0
    for (t0, v0), (t1, v1) in zip(counter, counter[1:]):
        d = v1 - v0
        mins = max((t1 - t0).total_seconds() / 60, 1)
        if d <= 0 or d * E > MAX_KW * mins / 60:   # reset, or a glitch jump
            continue
        if in_night(t1): night += d * E
        else:            peak  += d * E
    return night, peak


# ---------------- drawing ----------------
def fmt_w(w):
    w = abs(w)
    return f"{w:.0f} W" if w < 1000 else f"{w/1000:.1f} kW"

def nice_step(ymax):
    for s_ in (1, 2, 4, 5, 10, 20, 25, 50, 100, 200):
        if ymax / s_ <= 5.5:
            return s_
    return 500

def rect(d, box, **kw):
    """Rectangle that tolerates corners given in either order (tiny values can flip them)."""
    x0, y0, x1, y1 = box
    d.rectangle((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), **kw)

GX0, GY0, GX1, GY1 = 12, 12, 588, 398     # plot area inside the graph box; 576 px wide

def graph_frame(d):
    d.rectangle((10, 10, 590, 400), outline=0, width=2)

def y_axis(d, ymax, gy1, unit):
    """Gridlines (returned as ticks) and a py() mapping for the given scale."""
    def py(v): return gy1 - (gy1 - GY0) * min(v, ymax) / ymax
    step = nice_step(ymax)
    ticks = [v for v in range(step, int(ymax) + 1, step) if py(v) > GY0 + 1]
    return py, ticks

def grid_lines(d, py, ticks):
    for v in ticks:
        d.line((GX0, py(v), GX1, py(v)), fill=190, width=1)

def y_labels(d, py, ticks, unit):
    """Labels inside the plot, each on a white patch cut out of whatever is behind it."""
    for i, v in enumerate(ticks):
        lab = f"{v} {unit}" if i == len(ticks) - 1 else str(v)
        w_ = d.textlength(lab, font=f(15))
        ly = max(py(v), GY0 + 10)
        d.rectangle((GX0 + 2, ly - 9, GX0 + 8 + w_, ly + 9), fill=255)
        d.text((GX0 + 5, ly), lab, font=f(15), fill=0, anchor="lm")

def legend(d, house_kind="line"):
    items = [(house_kind, "house"), (SOLAR_GREY, "solar"),
             ("hatch" if BATTERY_STYLE == "hatch" else BATTERY_GREY, "battery"), (255, "grid")]
    widths = [16 + 5 + d.textlength(lab, font=f(16)) for _, lab in items]
    lx = int(GX1 - 8 - sum(widths) - 11 * (len(items) - 1))
    d.rectangle((lx - 6, GY0, GX1, GY0 + 22), fill=255)
    for (kind, lab), w in zip(items, widths):
        yc = GY0 + 11
        if kind == "line":
            d.line((lx, yc, lx + 16, yc), fill=0, width=2)
        elif kind == "outline":
            d.rectangle((lx, yc - 7, lx + 16, yc + 7), fill=255, outline=0, width=2)
        elif kind == "hatch":
            d.rectangle((lx, yc - 7, lx + 16, yc + 7), fill=255, outline=0, width=1)
            for xx in range(lx + 1, lx + 16):
                for yy in range(yc - 6, yc + 7):
                    if (xx + yy) % 5 == 0: d.point((xx, yy), fill=0)
        else:
            d.rectangle((lx, yc - 7, lx + 16, yc + 7), fill=kind, outline=0, width=1)
        d.text((lx + 21, yc), lab, font=f(16), fill=0, anchor="lm")
        lx += int(w + 11)

def battery_column(d, col, y0, y1):
    if BATTERY_STYLE == "hatch":
        for y in range(int(y0), int(y1) + 1):
            if (col + y) % 5 == 0: d.point((col, y), fill=0)
    else:
        d.line((col, y0, col, y1), fill=BATTERY_GREY)

def power_points(ser):
    """(t, house kW, solar kW, battery discharge kW); house = load + battery charging."""
    load, charge = dict(ser["load"]), dict(ser["charge"])
    solar, disch = dict(ser["solar"]), dict(ser["discharge"])
    return [(t, (load[t] + charge.get(t, 0)) * P / 1000, solar.get(t, 0) * P / 1000,
             disch.get(t, 0) * P / 1000) for t in sorted(load)]

def power_graph(d, pts, t_start, t_end, gy1, bands, gap_s, night_label):
    """House line with solar, battery and grid shading, from t_start to t_end across the plot."""
    peak = max([max(c, s_) for _, c, s_, _ in pts] + [1.5])
    ymax = peak / AXIS_HEADROOM
    py, ticks = y_axis(d, ymax, gy1, "kW")
    a_utc, b_utc = t_start.astimezone(timezone.utc), t_end.astimezone(timezone.utc)
    span = (b_utc - a_utc).total_seconds()
    def px(t): return GX0 + (GX1 - GX0) * ((t.astimezone(timezone.utc) - a_utc).total_seconds() / span)

    for s, e in bands:
        rect(d, (px(s), GY0, px(e), gy1), fill=NIGHT_GREY)
    grid_lines(d, py, ticks)

    segs, cur = [], []
    for p_ in pts:
        if cur and (p_[0] - cur[-1][0]).total_seconds() > gap_s:
            segs.append(cur); cur = []
        cur.append(p_)
    if cur: segs.append(cur)
    segs = [sg for sg in segs if len(sg) > 1]

    for sg in segs:          # fills, one pixel column at a time
        xs = [px(t) for t, _, _, _ in sg]
        j = 0
        for col in range(math.ceil(xs[0]), min(math.floor(xs[-1]), GX1 - 1) + 1):
            while j < len(xs) - 2 and xs[j + 1] <= col:
                j += 1
            x0, x1 = xs[j], xs[j + 1]
            a = 0 if x1 == x0 else min(max((col - x0) / (x1 - x0), 0), 1)
            c  = sg[j][1] + a * (sg[j + 1][1] - sg[j][1])
            s_ = sg[j][2] + a * (sg[j + 1][2] - sg[j][2])
            b_ = sg[j][3] + a * (sg[j + 1][3] - sg[j][3])
            su = min(s_, c)
            bu = max(min(b_, c - su), 0)
            if s_ > 0.005:
                d.line((col, gy1, col, py(s_)), fill=SOLAR_GREY)      # all solar, even above the line
            if bu > 0.005:
                battery_column(d, col, py(su + bu), py(su))         # battery stacked on the solar
    for sg in segs:
        d.line([(px(t), py(c)) for t, c, _, _ in sg], fill=0, width=2, joint="curve")

    y_labels(d, py, ticks, "kW")
    if night_label and bands:
        bs, be = max(bands, key=lambda b: px(b[1]) - px(b[0]))
        lw_ = d.textlength("night rate", font=f(14))
        lbx = px(be) - lw_ - 6
        d.rectangle((lbx - 3, GY0 + 3, lbx + lw_ + 3, GY0 + 21), fill=NIGHT_GREY)
        d.text((lbx, GY0 + 4), "night rate", font=f(14), fill=60)
    return px

def daily_totals(steps, start, n_days):
    out = []
    for i in range(n_days):
        a = local_midnight(start.date() + timedelta(days=i)); b = local_midnight(a.date() + timedelta(days=1))
        house = energy(steps, "used_today", a, b) + energy(steps, "charged_today", a, b)
        gen, exp = energy(steps, "solar_today", a, b), energy(steps, "exported_today", a, b)
        selfuse = min(max(gen - exp, 0), house)
        batt = min(energy(steps, "discharged_today", a, b), house - selfuse)
        out.append({"date": a.date(), "house": house, "solar": selfuse, "batt": batt,
                    "export": max(gen - selfuse, 0)})
    return out

def bar_graph(d, days, gy1):
    """One bar per day: solar, then battery, then grid (white) up to house use; solar to spare on top."""
    peak = max([x["house"] + x["export"] for x in days] + [2])
    ymax = peak / AXIS_HEADROOM
    py, ticks = y_axis(d, ymax, gy1, "kWh")
    grid_lines(d, py, ticks)
    slot = (GX1 - GX0) / len(days)
    bw = max(int(slot * 0.72), 3)
    for i, x in enumerate(days):
        if x["house"] <= 0 and x["export"] <= 0:
            continue
        xa = int(GX0 + i * slot + (slot - bw) / 2); xb = xa + bw - 1
        rect(d, (xa, py(x["solar"]), xb, gy1), fill=SOLAR_GREY)
        if x["batt"] > 0:
            for col in range(xa, xb + 1):
                battery_column(d, col, py(x["solar"] + x["batt"]), py(x["solar"]))
        if x["house"] > x["solar"] + x["batt"]:
            rect(d, (xa, py(x["house"]), xb, py(x["solar"] + x["batt"])), fill=255)
        rect(d, (xa, py(x["house"]), xb, gy1), outline=0, width=2)
        if py(x["house"]) - py(x["house"] + x["export"]) >= 2:      # spare solar cap, if visible
            rect(d, (xa + 2, py(x["house"] + x["export"]), xb - 2, py(x["house"]) - 1), fill=SOLAR_GREY)
    y_labels(d, py, ticks, "kWh")

def day_strip(d, start, n_days, view, today, gy1):
    """Weekday names (week) or the date of each Monday (month) under the graph."""
    d.line((GX0, gy1, GX1, gy1), fill=0, width=1)
    slot = (GX1 - GX0) / n_days
    for i in range(n_days):
        day = start.date() + timedelta(days=i)
        if view == "week":
            lab = day.strftime("%a")
        elif day.weekday() == 0 or (i == 0 and day.weekday() <= 4):   # Mondays, plus the 1st unless a Monday is close
            lab = str(day.day)
        else:
            continue
        x = GX0 + i * slot + (slot / 2 if view == "week" else 2)
        d.text((x, gy1 + 3), lab, font=f(14, day == today), fill=0, anchor="ma" if view == "week" else "la")

def separators(d, px, start, n_days, view, gy1):
    for i in range(1, n_days):
        day = start.date() + timedelta(days=i)
        if view == "week" or day.weekday() == 0:
            x = px(local_midnight(day))
            d.line((x, GY0, x, gy1), fill=170, width=1)

def stale_box(d, now, newest):
    if newest is None or now - newest > timedelta(minutes=STALE_MIN):
        msg = "NO DATA" if newest is None else f"no data since {newest.astimezone(TZ):%H:%M}"
        d.rectangle((GX0 + 120, GY0 + 120, GX1 - 120, GY0 + 170), fill=255, outline=0, width=2)
        d.text(((GX0 + GX1) / 2, GY0 + 145), msg, font=f(20, True), fill=0, anchor="mm")

def tiles(d, items):
    th = 400 / 3
    for i, (lab, kwh) in enumerate(items):
        y0 = 10 + i * th; y1 = y0 + th - 10
        d.rectangle((600, y0, 790, y1), outline=0, width=2)
        d.text((610, y0 + 8), lab, font=f(18), fill=0)
        d.text((610, y1 - 10), f"{kwh:.0f}" if kwh >= 100 else f"{kwh:.1f}", font=f(40, True), fill=0, anchor="ld")
        d.text((780, y1 - 14), "kWh", font=f(16), fill=0, anchor="rd")

def finish(im):
    return im.point(lambda v: (v // 17) * 17)       # the Kindle's 16 grey levels

# ---------- today ----------
def render(now, vals, newest, ser, night, peak):
    im = Image.new("L", (800, 600), 255); d = ImageDraw.Draw(im)
    midnight = local_midnight(now.date())
    graph_frame(d)
    power_graph(d, power_points(ser), midnight, local_midnight(now.date() + timedelta(days=1)),
                GY1, night_bands(midnight), GAP_MIN * 60, night_label=True)
    legend(d)
    graph_frame(d)
    stale_box(d, now, newest)
    tiles(d, [("Used today",  vals.get("used_today", 0) * E),
              ("Grid today",  vals.get("imported_today", 0) * E),
              ("Solar today", vals.get("solar_today", 0) * E)])

    by0, by1 = 410, 590
    # --- battery ---
    soc = vals.get("soc", 0)
    chg = vals.get("charge", 0) * P; dis = vals.get("discharge", 0) * P
    d.rectangle((10, by0, 200, by1), outline=0, width=2)
    d.text((20, by0 + 8), "Battery", font=f(18), fill=0)
    d.text((20, by0 + 70), f"{soc:.0f}%", font=f(44, True), fill=0, anchor="lm")
    d.rectangle((20, by0 + 108, 180, by0 + 132), outline=0, width=2)
    if soc > 0:
        rect(d, (23, by0 + 111, 23 + 154 * min(soc, 100) / 100, by0 + 129), fill=0)
    d.rectangle((180, by0 + 114, 186, by0 + 126), fill=0)
    state = (f"charging {fmt_w(chg)}" if chg > 20 else
             f"discharging {fmt_w(dis)}" if dis > 20 else "idle")
    d.text((20, by1 - 10), state, font=f(16), fill=0, anchor="ld")

    # --- right now ---
    load  = vals.get("load", 0) * P
    imp   = vals.get("grid_import", 0) * P
    exp   = vals.get("grid_export", 0) * P
    solar = max(vals.get("solar", 0) * P, 0)   # a few negative watts at night = standby, show 0
    d.rectangle((210, by0, 590, by1), outline=0, width=2)
    d.text((220, by0 + 8), "Right now", font=f(18), fill=0)
    d.text((220, by0 + 62), fmt_w(load), font=f(44, True), fill=0, anchor="lm")
    lw = d.textlength(fmt_w(load), font=f(44, True))
    d.text((220 + lw + 16, by0 + 62), "house\nload", font=f(16), fill=0, anchor="lm")
    grid_txt = f"{fmt_w(exp)} export" if exp > imp else f"{fmt_w(imp)} import"
    bat_txt  = (f"{fmt_w(chg)} charging" if chg > 20 else
                f"{fmt_w(dis)} discharging" if dis > 20 else "idle")
    for i, (a_, b_) in enumerate([("Solar", fmt_w(solar)), ("Grid", grid_txt), ("Battery", bat_txt)]):
        y = by0 + 100 + i * 23
        d.text((220, y), a_, font=f(18), fill=0)
        d.text((360, y), b_, font=f(18, True), fill=0)

    # --- day vs night ---
    d.rectangle((600, by0, 790, by1), outline=0, width=2)
    d.text((610, by0 + 8), "Import tariff", font=f(18), fill=0)
    d.text((610, by0 + 32), "day vs night", font=f(16), fill=60)
    tot = night + peak
    yb0, yb1 = by0 + 76, by0 + 120
    if tot > 0:
        share = night / tot; bw = 170
        if share > 0: rect(d, (610, yb0, 610 + bw * share, yb1), fill=0)
        d.rectangle((610, yb0, 780, yb1), outline=0, width=2)
        d.text((610, yb1 + 12), f"{share*100:.0f}% night", font=f(22, True), fill=0)
    else:
        d.text((610, yb0 + 10), "no import yet", font=f(20), fill=0)
    return finish(im)

# ---------- this week / this month ----------
def pct_change(cur, prev):
    if prev <= 0.05:
        return "n/a"
    p_ = (cur - prev) / prev * 100
    return f"{'+' if p_ >= 0 else '-'}{abs(p_):.0f}%"

def render_period(now, view, style, newest, ser, steps):
    im = Image.new("L", (800, 600), 255); d = ImageDraw.Draw(im)
    start, end, prev_start, prev_cut = period_bounds(now, view)
    n_days = (end.date() - start.date()).days
    gy1 = GY1 - 18                              # room for the day labels
    graph_frame(d)
    if style == "bars":
        bar_graph(d, daily_totals(steps, start, n_days), gy1)
        legend(d, house_kind="outline")
    else:
        bands = [b for i in range(n_days) for b in night_bands(local_midnight(start.date() + timedelta(days=i)))]
        window = (end - start).total_seconds() / 576
        px = power_graph(d, power_points(ser), start, end, gy1, bands, max(GAP_MIN * 60, 2.5 * window), False)
        separators(d, px, start, n_days, view, gy1)
        legend(d)
    day_strip(d, start, n_days, view, now.date(), gy1)
    graph_frame(d)
    stale_box(d, now, newest)

    word = "week" if view == "week" else "month"
    cur = {k: energy(steps, k, start, now + timedelta(hours=1)) for k in ENERGY_KEYS}
    prv = {k: energy(steps, k, prev_start, prev_cut) for k in ENERGY_KEYS}
    tiles(d, [(f"Used this {word}",  cur["used_today"]),
              (f"Grid this {word}",  cur["imported_today"]),
              (f"Solar this {word}", cur["solar_today"])])

    by0, by1 = 410, 590
    rows = [("Used", "used_today"), ("Grid", "imported_today"), ("Solar", "solar_today")]
    # --- daily average ---
    days_so_far = max((now - start).total_seconds() / 86400, 1 / 24)
    d.rectangle((10, by0, 230, by1), outline=0, width=2)
    d.text((20, by0 + 8), "Daily average", font=f(18), fill=0)
    for i, (lab, k) in enumerate(rows):
        y = by0 + 62 + i * 40
        d.text((20, y), lab, font=f(18), fill=0, anchor="lm")
        d.text((220, y), f"{cur[k] / days_so_far:.1f} kWh", font=f(22, True), fill=0, anchor="rm")

    # --- vs last period ---
    d.rectangle((240, by0, 460, by1), outline=0, width=2)
    d.text((250, by0 + 8), f"vs last {word}", font=f(18), fill=0)
    d.text((250, by0 + 32), f"same point last {word}", font=f(14), fill=60)
    for i, (lab, k) in enumerate(rows):
        y = by0 + 72 + i * 36
        d.text((250, y), lab, font=f(18), fill=0, anchor="lm")
        d.text((450, y), pct_change(cur[k], prv[k]), font=f(22, True), fill=0, anchor="rm")

    # --- power source: solar, grid at day rate, grid at night rate ---
    gen, exp = cur["solar_today"], cur["exported_today"]
    solar_used = max(gen - exp, 0)
    night = sum(k for t0, _, k in steps.get("imported_today", []) if start <= t0 < now + timedelta(hours=1) and in_night(t0))
    day = max(cur["imported_today"] - night, 0)
    parts = [("Solar", solar_used, SOLAR_GREY), ("Night", night, 0), ("Day", day, 255)]
    tot = sum(v for _, v, _ in parts)
    d.rectangle((470, by0, 790, by1), outline=0, width=2)
    d.text((480, by0 + 8), "Power source", font=f(18), fill=0)
    d.text((480, by0 + 32), f"where this {word}'s energy came from", font=f(14), fill=60)
    xb0, xb1, yb0, yb1 = 480, 780, by0 + 56, by0 + 88
    if tot > 0:
        x = xb0
        for _, v, g in parts:
            w_ = (xb1 - xb0) * v / tot
            if w_ >= 1: rect(d, (x, yb0, x + w_, yb1), fill=g)
            x += w_
        d.rectangle((xb0, yb0, xb1, yb1), outline=0, width=2)
        for i, (lab, v, g) in enumerate(parts):
            y = by0 + 108 + i * 24
            d.rectangle((480, y - 7, 494, y + 7), fill=g, outline=0, width=1)
            d.text((502, y), lab, font=f(18), fill=0, anchor="lm")
            d.text((680, y), f"{v:.0f} kWh", font=f(16), fill=60, anchor="rm")
            d.text((780, y), f"{v / tot * 100:.0f}%", font=f(20, True), fill=0, anchor="rm")
    else:
        d.text((480, yb0 + 6), "no data yet", font=f(20), fill=0)
    return finish(im)


# ---------- main ----------
STATE = {"period_at": None}

def utc_str(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def save(im, name):
    im = im.rotate(ROTATE, expand=True)
    path = os.path.join(OUT_DIR, name); tmp = path + ".tmp"
    im.save(tmp, format="PNG")
    os.replace(tmp, path)               # atomic, the Kindle never gets half a file

def period_data(now, view):
    start, end, prev_start, _ = period_bounds(now, view)
    window = int((end - start).total_seconds() / 576)
    ser = series(["load", "charge", "discharge", "solar"], utc_str(start), every=f"{window}s")
    steps = counter_steps(ENERGY_KEYS, utc_str(prev_start - timedelta(hours=1)))
    return ser, steps

def render_once(last_sig=None, preview=False):
    """Render if anything changed since last_sig. Returns the new signature."""
    now = datetime.now(TZ)
    vals, newest = latest()
    stale = newest is None or now - newest > timedelta(minutes=STALE_MIN)
    sig = (newest, stale, now.date())
    day_file = os.path.join(OUT_DIR, "kindle.png")
    if not preview and sig == last_sig and os.path.exists(day_file):
        return sig                      # no new reading, nothing to redraw
    start = utc_str(local_midnight(now.date()))
    ser = series(["load", "charge", "discharge", "solar"], start, every="150s")  # 576 px / day
    night, peak = night_split(raw("imported_today", start))
    im = render(now, vals, newest, ser, night, peak)
    if preview:
        im.save("preview-day.png")
        for view in ("week", "month"):
            pser, steps = period_data(now, view)
            for style in ("line", "bars"):
                render_period(now, view, style, newest, pser, steps).save(f"preview-{view}-{style}.png")
        return sig
    save(im, "kindle.png")
    due = STATE["period_at"] is None or now - STATE["period_at"] >= timedelta(minutes=PERIOD_EVERY_MIN)
    if due or not os.path.exists(os.path.join(OUT_DIR, "kindle-month.png")):
        STATE["period_at"] = now            # set first, so a failure retries in 5 min, not every 10 s
        for view, style in (("week", WEEK_GRAPH), ("month", MONTH_GRAPH)):
            try:
                pser, steps = period_data(now, view)
                save(render_period(now, view, style, newest, pser, steps), f"kindle-{view}.png")
            except Exception as e:
                print(f"{view} view failed: {e!r}", file=sys.stderr, flush=True)
    return sig

def main():
    args = sys.argv
    cfg = (args[args.index("--config") + 1] if "--config" in args
           else os.environ.get("KINDLE_DASH_CONFIG", "/etc/kindle-dash/config.ini"))
    load_config(cfg)
    if "--preview" in sys.argv:
        render_once(preview=True); return
    if "--loop" in sys.argv:
        # long-running mode: check InfluxDB every few seconds, redraw only on a new reading
        i = sys.argv.index("--loop")
        every = float(sys.argv[i + 1]) if len(sys.argv) > i + 1 else 10
        sig = None
        while True:
            t0 = time.monotonic()
            try:
                sig = render_once(sig)
            except Exception as e:          # keep going, InfluxDB may just be restarting
                print(f"render failed: {e!r}", file=sys.stderr, flush=True)
            time.sleep(max(1, every - (time.monotonic() - t0)))
    render_once()

if __name__ == "__main__":
    main()
