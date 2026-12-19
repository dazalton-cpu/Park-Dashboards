#!/usr/bin/env python3
"""Build the static, day-stamped dashboard site into docs/ from the CSVs in data/.

  docs/index.html                 latest day + last-14-days summary per park
  docs/days/YYYY-MM-DD.html       one dashboard per day
  docs/data/daily_summary.csv     one row per park per day (handy for video scripts)
"""
import csv
import glob
import html
import json
import os
import statistics
from collections import defaultdict
from datetime import date

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(ROOT, "docs")
CHART_JS = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.js"


def load_config():
    with open(os.path.join(ROOT, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def park_info():
    try:
        with open(os.path.join(DATA, "cache", "parks_resolved.json"), encoding="utf-8") as f:
            return {p["slug"]: p for p in json.load(f).get("parks", [])}
    except (OSError, ValueError):
        return {}


def park_labels():
    return {slug: p["label"] for slug, p in park_info().items()}


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def analyse_day(day):
    """Return {park_slug: metrics} for one date."""
    queues = read_csv(os.path.join(DATA, "queues", f"{day}.csv"))
    weather = read_csv(os.path.join(DATA, "weather", f"{day}.csv"))
    by_park = defaultdict(list)
    for r in queues:
        by_park[r["park"]].append(r)
    wx_by_park = defaultdict(dict)
    for w in weather:
        wx_by_park[w["park"]][w["ts_utc"]] = w

    result = {}
    for park, rows in by_park.items():
        samples = defaultdict(list)          # ts -> rows
        for r in rows:
            samples[r["ts_utc"]].append(r)
        ts_sorted = sorted(samples)
        if not ts_sorted:
            continue

        # sample interval in minutes (median gap), used for downtime minutes
        from datetime import datetime
        times = [datetime.fromisoformat(t) for t in ts_sorted]
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:])]
        interval = statistics.median(gaps) if gaps else 15

        timeline = []
        for t in ts_sorted:
            srows = samples[t]
            waits = [int(r["wait_minutes"]) for r in srows if r["is_open"] == "1" and int(r["wait_minutes"]) > 0]
            open_count = sum(1 for r in srows if r["is_open"] == "1")
            wx = wx_by_park[park].get(t, {})
            timeline.append({
                "t": srows[0]["local_time"],
                "avg": round(statistics.mean(waits), 1) if waits else 0,
                "open": open_count,
                "temp": fnum(wx.get("temp_c")),
                "rain": fnum(wx.get("precip_mm_next_1h")),
                "wind": fnum(wx.get("wind_ms")),
                "symbol": wx.get("symbol", ""),
            })

        # per ride
        rides = defaultdict(list)
        for t in ts_sorted:
            for r in samples[t]:
                rides[(r["ride_id"], r["ride"], r["land"])].append((t, r["is_open"] == "1", int(r["wait_minutes"])))
        ride_stats = []
        for (rid, name, land), obs in rides.items():
            open_idx = [i for i, o in enumerate(obs) if o[1]]
            if not open_idx:
                continue  # never opened today (seasonal, refurbishment) - not a breakdown
            first, last = open_idx[0], open_idx[-1]
            down_samples = sum(1 for o in obs[first:last + 1] if not o[1])
            waits = [o[2] for o in obs if o[1] and o[2] > 0]
            ride_stats.append({
                "ride": name, "land": land,
                "avg": round(statistics.mean(waits), 1) if waits else 0,
                "max": max(waits) if waits else 0,
                "down_min": int(round(down_samples * interval)),
            })
        ride_stats.sort(key=lambda r: (-r["avg"], r["ride"]))

        avgs = [p["avg"] for p in timeline]
        peak = max(timeline, key=lambda p: p["avg"])
        hourly = defaultdict(list)
        for p in timeline:
            hourly[p["t"][:2]].append(p["avg"])
        hourly_avg = {h: statistics.mean(v) for h, v in hourly.items() if len(v) >= 2 and statistics.mean(v) > 0}
        quiet_hour = min(hourly_avg, key=hourly_avg.get) if hourly_avg else None
        busy_hour = max(hourly_avg, key=hourly_avg.get) if hourly_avg else None
        temps = [p["temp"] for p in timeline if p["temp"] is not None]
        # rain: sum each distinct hourly forecast once (samples within the same hour share it)
        rain_by_hour = {}
        for p in timeline:
            if p["rain"] is not None:
                rain_by_hour[p["t"][:2]] = p["rain"]
        winds = [p["wind"] for p in timeline if p["wind"] is not None]

        result[park] = {
            "timeline": timeline,
            "rides": ride_stats,
            "avg_wait": round(statistics.mean(avgs), 1) if avgs else 0,
            "peak_wait": peak["avg"], "peak_time": peak["t"],
            "quiet_hour": quiet_hour, "busy_hour": busy_hour,
            "busiest_ride": ride_stats[0]["ride"] if ride_stats and ride_stats[0]["avg"] > 0 else None,
            "rides_with_downtime": sum(1 for r in ride_stats if r["down_min"] > 0),
            "total_downtime_min": sum(r["down_min"] for r in ride_stats),
            "temp_min": min(temps) if temps else None, "temp_max": max(temps) if temps else None,
            "rain_mm": round(sum(rain_by_hour.values()), 1) if rain_by_hour else None,
            "wind_max": max(winds) if winds else None,
            "first": timeline[0]["t"], "last": timeline[-1]["t"],
        }
    return result


# ---------- HTML ----------

CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mute:#6b6b70;--line:#e4e4e0;--accent:#2f6fde;--rain:#5aa9e6;--warm:#e8833a}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#1e1e21;--ink:#ececee;--mute:#9a9aa2;--line:#2e2e33;--accent:#6b9bff;--rain:#4b8fc4;--warm:#f0a05e}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}
header,main,footer{max-width:1100px;margin:0 auto;padding:16px 20px}
header h1{font-size:22px;margin:8px 0 2px}header p{margin:0;color:var(--mute)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
nav.days{display:flex;gap:12px;flex-wrap:wrap;margin-top:10px;font-size:14px}
.park{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin:18px 0}
.park h2{margin:0 0 4px;font-size:19px}.park .sub{color:var(--mute);font-size:13px;margin-bottom:12px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.tile{border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.tile .k{font-size:12px;color:var(--mute);text-transform:uppercase;letter-spacing:.04em}
.tile .v{font-size:22px;font-weight:650;margin-top:2px}.tile .s{font-size:12px;color:var(--mute)}
.chart{position:relative;height:280px}
table{width:100%;border-collapse:collapse;font-size:14px;margin-top:12px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}th{color:var(--mute);font-weight:600;font-size:12px;text-transform:uppercase}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
details summary{cursor:pointer;color:var(--accent);margin-top:10px}
.closed{color:var(--mute)}
footer{color:var(--mute);font-size:13px;border-top:1px solid var(--line);margin-top:30px}
"""

ATTRIBUTION = (
    '<p><a href="https://queue-times.com/" rel="noopener"><strong>Powered by Queue-Times.com</strong></a> '
    '· Weather: <a href="https://www.met.no/en/free-meteorological-data/Licensing-and-crediting" rel="noopener">'
    'data from MET Norway (The Norwegian Meteorological Institute), CC BY 4.0</a>.</p>'
    '<p>Wait times are the posted times reported by each park, sampled every few minutes. '
    'Posted times are often padded, so treat them as a guide to how busy the park was, not exact waits.</p>'
)


def esc(s):
    return html.escape(str(s)) if s is not None else ""


def fmt(v, unit="", dp=0, dash="–"):
    if v is None:
        return dash
    return f"{v:.{dp}f}{unit}"


def page(title, body, cfg, extra_head=""):
    return f"""<!DOCTYPE html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><style>{CSS}</style>{extra_head}</head>
<body>{body}<footer>{ATTRIBUTION}<p>{esc(cfg.get('site_title',''))} · built {date.today().isoformat()}</p></footer></body></html>"""


def day_page(day, metrics, labels, cfg, prev_day, next_day):
    d = date.fromisoformat(day)
    nice = d.strftime("%A %-d %B %Y")
    nav = ['<a href="../index.html">All days</a>']
    if prev_day:
        nav.append(f'<a href="{prev_day}.html">← {date.fromisoformat(prev_day).strftime("%a %-d %b")}</a>')
    if next_day:
        nav.append(f'<a href="{next_day}.html">{date.fromisoformat(next_day).strftime("%a %-d %b")} →</a>')
    body = [f'<header><h1>Queue dashboard — {esc(nice)}</h1>'
            f'<p>{len(metrics)} park(s) open · {esc(cfg.get("site_title",""))}</p>'
            f'<nav class="days">{" · ".join(nav)}</nav></header><main>']

    order = sorted(metrics, key=lambda p: -metrics[p]["avg_wait"])
    charts = {}
    for i, park in enumerate(order):
        m = metrics[park]
        label = labels.get(park, park)
        cid = f"c{i}"
        charts[cid] = m["timeline"]
        temp = (f'{fmt(m["temp_min"],"°",0)} to {fmt(m["temp_max"],"°C",0)}'
                if m["temp_min"] is not None else "–")
        tiles = [
            ("Average posted wait", fmt(m["avg_wait"], " min", 0), "across open rides"),
            ("Peak", fmt(m["peak_wait"], " min", 0), f"at {m['peak_time']}"),
            ("Quietest hour", f"{m['quiet_hour']}:00" if m["quiet_hour"] else "–",
             f"busiest {m['busy_hour']}:00" if m["busy_hour"] else ""),
            ("Busiest ride", esc(m["busiest_ride"] or "–"), ""),
            ("Breakdowns", str(m["rides_with_downtime"]), f"{m['total_downtime_min']} ride-minutes down"),
            ("Weather", temp, f"rain {fmt(m['rain_mm'],' mm',1)} · wind max {fmt(m['wind_max'],' m/s',0)}"),
        ]
        tiles_html = "".join(
            f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div><div class="s">{s}</div></div>'
            for k, v, s in tiles)
        rows = "".join(
            f'<tr><td>{esc(r["ride"])}</td><td>{esc(r["land"])}</td><td class="n">{fmt(r["avg"],"",0)}</td>'
            f'<td class="n">{r["max"]}</td><td class="n">{r["down_min"] or ""}</td></tr>'
            for r in m["rides"])
        body.append(f"""<section class="park" id="{esc(park)}"><h2>{esc(label)}</h2>
<div class="sub">Data from {m['first']} to {m['last']} local time</div>
<div class="tiles">{tiles_html}</div>
<div class="chart"><canvas id="{cid}"></canvas></div>
<details><summary>Ride by ride ({len(m['rides'])} rides)</summary>
<table><thead><tr><th>Ride</th><th>Area</th><th class="n">Avg wait</th><th class="n">Max</th><th class="n">Down (min)</th></tr></thead>
<tbody>{rows}</tbody></table></details></section>""")

    if not metrics:
        body.append('<p class="closed">No parks were open on this day.</p>')
    body.append("</main>")
    script = f"""<script src="{CHART_JS}"></script><script>
const DATA={json.dumps(charts)};
const css=getComputedStyle(document.documentElement);
const c=n=>css.getPropertyValue(n).trim();
for(const [id,tl] of Object.entries(DATA)){{
  new Chart(document.getElementById(id),{{
    data:{{labels:tl.map(p=>p.t),datasets:[
      {{type:'line',label:'Average posted wait (min)',data:tl.map(p=>p.avg),borderColor:c('--accent'),backgroundColor:c('--accent'),pointRadius:0,tension:.3,yAxisID:'y',order:1}},
      {{type:'line',label:'Temperature (°C)',data:tl.map(p=>p.temp),borderColor:c('--warm'),backgroundColor:c('--warm'),borderDash:[4,4],pointRadius:0,tension:.3,yAxisID:'y2',order:2}},
      {{type:'bar',label:'Rain next hour (mm)',data:tl.map(p=>p.rain),backgroundColor:c('--rain'),yAxisID:'y3',order:3}}
    ]}},
    options:{{maintainAspectRatio:false,interaction:{{mode:'index',intersect:false}},
      plugins:{{legend:{{labels:{{color:c('--mute'),boxWidth:12}}}}}},
      scales:{{x:{{ticks:{{color:c('--mute'),maxTicksLimit:12}},grid:{{color:c('--line')}}}},
        y:{{beginAtZero:true,title:{{display:true,text:'minutes',color:c('--mute')}},ticks:{{color:c('--mute')}},grid:{{color:c('--line')}}}},
        y2:{{position:'right',title:{{display:true,text:'°C',color:c('--mute')}},ticks:{{color:c('--mute')}},grid:{{display:false}}}},
        y3:{{display:false,beginAtZero:true,suggestedMax:4}}}}}}
  }});
}}
</script>"""
    return page(f"Queue dashboard {day}", "".join(body) + script, cfg)


def index_page(days, all_metrics, labels, cfg):
    latest = days[-1] if days else None
    body = [f'<header><h1>{esc(cfg.get("site_title","Queue dashboards"))}</h1>'
            '<p>Daily, date-stamped queue and weather dashboards.</p></header><main>']
    if latest:
        body.append(f'<p><strong>Latest:</strong> <a href="days/{latest}.html">'
                    f'{date.fromisoformat(latest).strftime("%A %-d %B %Y")}</a></p>')

    # "Near me": every known park with its most recent day of data; sorted by distance in the browser
    near = []
    for slug, p in park_info().items():
        last_day = next((d for d in reversed(days) if slug in all_metrics[d]), None)
        m = all_metrics[last_day][slug] if last_day else None
        near.append({
            "slug": slug, "label": p["label"], "lat": p["lat"], "lon": p["lon"],
            "day": last_day, "avg": m["avg_wait"] if m else None, "peak": m["peak_wait"] if m else None,
            "quiet": m["quiet_hour"] if m else None,
        })
    body.append(f"""<section class="park" id="near"><h2>Parks near you</h2>
<p class="sub">Your location is used only in your browser to sort this list. It is never sent or stored.</p>
<button id="locate" style="font:inherit;padding:8px 14px;border-radius:8px;border:1px solid var(--line);background:var(--accent);color:#fff;cursor:pointer">Show parks near me</button>
<span id="locmsg" class="sub" style="margin-left:8px"></span>
<table><thead><tr><th>Park</th><th class="n">Distance</th><th>Latest data</th><th class="n">Avg wait</th><th class="n">Quietest hour</th></tr></thead>
<tbody id="neartbody"></tbody></table></section>
<script>
const PARKS={json.dumps(near)};
const TODAY=new Date().toLocaleDateString('en-CA');
function row(p,km){{
  const when=p.day?(p.day===TODAY?'<strong>Today</strong>':new Date(p.day).toLocaleDateString('en-GB',{{weekday:'short',day:'numeric',month:'short'}})):'no data yet';
  const link=p.day?`<a href="days/${{p.day}}.html#${{p.slug}}">${{p.label}}</a>`:p.label;
  return `<tr><td>${{link}}</td><td class="n">${{km==null?'':Math.round(km*0.621371)+' mi'}}</td><td>${{when}}</td>`+
    `<td class="n">${{p.avg==null?'–':Math.round(p.avg)+' min'}}</td><td class="n">${{p.quiet?p.quiet+':00':'–'}}</td></tr>`;
}}
function render(list){{document.getElementById('neartbody').innerHTML=list.map(([p,km])=>row(p,km)).join('');}}
function dist(a,b,c,d){{const R=6371,r=x=>x*Math.PI/180,dl=r(c-a),dn=r(d-b);
  const h=Math.sin(dl/2)**2+Math.cos(r(a))*Math.cos(r(c))*Math.sin(dn/2)**2;return 2*R*Math.asin(Math.sqrt(h));}}
render(PARKS.slice().sort((a,b)=>a.label.localeCompare(b.label)).map(p=>[p,null]));
document.getElementById('locate').onclick=()=>{{
  const msg=document.getElementById('locmsg');
  if(!navigator.geolocation){{msg.textContent='Location is not available in this browser.';return;}}
  msg.textContent='Finding you…';
  navigator.geolocation.getCurrentPosition(pos=>{{
    const {{latitude:la,longitude:lo}}=pos.coords;
    render(PARKS.map(p=>[p,dist(la,lo,p.lat,p.lon)]).sort((a,b)=>a[1]-b[1]));
    msg.textContent='Sorted by distance from you.';
  }},()=>{{msg.textContent='Location was not shared, so the list stays A to Z.';}},{{maximumAge:600000,timeout:10000}});
}};
</script>""")
    recent = days[-14:]
    parks = sorted({p for d in recent for p in all_metrics[d]},
                   key=lambda p: labels.get(p, p).lower())
    for park in parks:
        rows = []
        for d in reversed(recent):
            m = all_metrics[d].get(park)
            dl = date.fromisoformat(d).strftime("%a %-d %b")
            if not m:
                rows.append(f'<tr class="closed"><td>{dl}</td><td colspan="5">closed / no data</td></tr>')
                continue
            rows.append(
                f'<tr><td><a href="days/{d}.html#{esc(park)}">{dl}</a></td>'
                f'<td class="n">{fmt(m["avg_wait"],"",0)}</td><td class="n">{fmt(m["peak_wait"],"",0)}</td>'
                f'<td class="n">{m["rides_with_downtime"]}</td>'
                f'<td class="n">{fmt(m["temp_max"],"°",0)}</td><td class="n">{fmt(m["rain_mm"],"",1)}</td></tr>')
        body.append(f"""<section class="park"><h2>{esc(labels.get(park, park))}</h2>
<table><thead><tr><th>Day</th><th class="n">Avg wait</th><th class="n">Peak</th><th class="n">Breakdowns</th>
<th class="n">Max temp</th><th class="n">Rain mm</th></tr></thead><tbody>{''.join(rows)}</tbody></table></section>""")
    if days:
        links = " · ".join(f'<a href="days/{d}.html">{d}</a>' for d in reversed(days))
        body.append(f'<section class="park"><h2>All days</h2><nav class="days">{links}</nav></section>')
    else:
        body.append('<p class="closed">No data yet — the collector will fill this in once parks open.</p>')
    body.append("</main>")
    return page(cfg.get("site_title", "Queue dashboards"), "".join(body), cfg)


def main():
    cfg = load_config()
    labels = park_labels()
    days = sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(DATA, "queues", "*.csv")))
    os.makedirs(os.path.join(OUT, "days"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)

    all_metrics = {d: analyse_day(d) for d in days}
    for i, d in enumerate(days):
        prev_day = days[i - 1] if i > 0 else None
        next_day = days[i + 1] if i + 1 < len(days) else None
        with open(os.path.join(OUT, "days", f"{d}.html"), "w", encoding="utf-8") as f:
            f.write(day_page(d, all_metrics[d], labels, cfg, prev_day, next_day))
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page(days, all_metrics, labels, cfg))

    with open(os.path.join(OUT, "data", "daily_summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "weekday", "park", "avg_wait", "peak_wait", "peak_time", "quiet_hour", "busy_hour",
                    "busiest_ride", "rides_with_downtime", "downtime_minutes", "temp_min", "temp_max",
                    "rain_mm", "wind_max_ms"])
        for d in days:
            for park, m in sorted(all_metrics[d].items()):
                w.writerow([d, date.fromisoformat(d).strftime("%A"), labels.get(park, park), m["avg_wait"],
                            m["peak_wait"], m["peak_time"], m["quiet_hour"], m["busy_hour"], m["busiest_ride"],
                            m["rides_with_downtime"], m["total_downtime_min"], m["temp_min"], m["temp_max"],
                            m["rain_mm"], m["wind_max"]])
    open(os.path.join(OUT, ".nojekyll"), "w").close()
    print(f"Built {len(days)} day page(s) into docs/")


if __name__ == "__main__":
    main()
