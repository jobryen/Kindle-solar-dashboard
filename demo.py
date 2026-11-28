#!/usr/bin/env python3
"""Render the dashboard from made-up data, so you can see it (or tweak the look)
without an inverter, Grott or InfluxDB.

    python3 tools/demo.py [output folder]       default: current folder

Writes demo-day.png, demo-week.png and demo-month.png (not rotated).
"""
import math, os, random, sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
import render as R                                        # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else "."
NOW = datetime.now(R.TZ).replace(hour=19, minute=30, second=0, microsecond=0)


def day_profile(d):
    r = random.Random(d.toordinal())
    return dict(sun=r.uniform(0.25, 1.1), ev=r.random() < 0.15, busy=r.uniform(0.8, 1.3))


def model(t):
    """Made-up kW for house load, battery charge, battery discharge and solar at time t."""
    loc = t.astimezone(R.TZ)
    h = loc.hour + loc.minute / 60
    p = day_profile(loc.date())
    r = random.Random(int(t.timestamp()) // 150)
    load = (0.35 + 0.15 * r.random()) * p["busy"]
    for a, b, kw in [(7.5, 7.6, 2.9), (12.2, 13.4, 2.4), (17.8, 18.6, 1.4), (18.7, 18.8, 2.8), (19.2, 20.1, 0.9)]:
        if a < h < b:
            load += kw
    if p["ev"] and 9 < h < 12:
        load += 6.5                                       # the odd daytime EV charge
    charge = 3.0 if 1.0 < h < 5.0 else 0.0                # overnight grid charging
    solar = (max(0, 2.6 * p["sun"] * math.sin(math.pi * (h - 7.3) / 9.4)) * (0.75 + 0.25 * r.random())
             if 7.3 < h < 16.7 else 0.0)
    disch = min(max(load - solar, 0), 3.0) if (h > 16.3 or 7.0 < h < 8.2) else 0.0
    return {"load": load, "charge": charge, "discharge": disch, "solar": solar}


def fake_series(keys, start, every="150s"):
    t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    step = timedelta(seconds=int(every.rstrip("s")))
    out = {k: [] for k in keys}
    while t < NOW:
        m = model(t)
        for k in keys:
            out[k].append((t, m[k] * 1000 / R.P))
        t += step
    return out


def fake_steps(keys, start, every="30m"):
    t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    out = {k: [] for k in keys}
    while t < NOW:
        e = dict.fromkeys(keys, 0.0)
        for i in range(12):                               # twelve 150 s samples per half hour
            m = model(t + timedelta(seconds=150 * i))
            dt = 150 / 3600
            net = m["load"] + m["charge"] - m["solar"] - m["discharge"]
            vals = {"used_today": m["load"], "charged_today": m["charge"], "solar_today": m["solar"],
                    "discharged_today": m["discharge"], "imported_today": max(net, 0),
                    "exported_today": max(-net, 0)}
            for k in keys:
                e[k] += vals[k] * dt
        for k in keys:
            out[k].append((t, t + timedelta(minutes=30), e[k]))
        t += timedelta(minutes=30)
    return out


def main():
    R.series, R.counter_steps = fake_series, fake_steps
    midnight = R.local_midnight(NOW.date())
    ser = fake_series(["load", "charge", "discharge", "solar"], R.utc_str(midnight))
    steps = fake_steps(R.ENERGY_KEYS, R.utc_str(midnight))
    today = {k: sum(x[2] for x in v) / R.E for k, v in steps.items()}
    m = model(NOW)
    vals = {"soc": 48, "load": m["load"] * 1000 / R.P, "charge": 0, "discharge": m["discharge"] * 1000 / R.P,
            "grid_import": 30 / R.P, "grid_export": 0, "solar": 0, **today}
    night = sum(k for t0, _, k in steps["imported_today"] if R.in_night(t0))
    peak = sum(k for t0, _, k in steps["imported_today"] if not R.in_night(t0))
    os.makedirs(OUT, exist_ok=True)
    R.render(NOW, vals, NOW, ser, night, peak).save(os.path.join(OUT, "demo-day.png"))
    for view in ("week", "month"):
        pser, psteps = R.period_data(NOW, view)
        style = R.WEEK_GRAPH if view == "week" else R.MONTH_GRAPH
        R.render_period(NOW, view, style, NOW, pser, psteps).save(os.path.join(OUT, f"demo-{view}.png"))
    print(f"wrote demo-day.png, demo-week.png, demo-month.png to {os.path.abspath(OUT)}")


if __name__ == "__main__":
    main()
