"""Offline M1 market statistics and symmetric first-touch experiments."""
import argparse
import csv
import hashlib
import json
import math
import statistics as stats
from collections import defaultdict
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

US = "America/New_York"
LEVELS = (0.5, 1, 2, 3, 5)


def summary(values):
    x = sorted(values)
    result = {"n": len(x), "mean": stats.fmean(x) if x else None}
    for p in (5, 25, 50, 75, 95, 99):
        if not x:
            result[f"p{p}"] = None
            continue
        i = (len(x)-1)*p/100
        k = int(i)
        result[f"p{p}"] = x[k] + (i-k)*(x[math.ceil(i)]-x[k])
    return result


def minute(dt):
    return dt.hour*60 + dt.minute


def clock(text):
    return minute(datetime.strptime(text, "%H:%M"))


def quote(row):
    try:
        b, a = [[float(row[p+"_"+k]) for k in "ohlc"] for p in ("bid", "ask")]
    except ValueError:
        return None
    for o, h, l, c in (b, a):
        if not (0 < l <= min(o,c) <= max(o,c) <= h < math.inf):
            return None
    if any(x > y for x,y in zip(b,a)):
        return None
    return b, a


class TouchIndex:
    """Range extrema tree. Invalid minutes force a stop in the search."""
    def __init__(self, bars):
        self.bars = bars
        self.size = n = 1 << (len(bars)-1).bit_length()
        self.low = [math.inf]*(2*n)
        self.high = [-math.inf]*(2*n)
        for i, bar in enumerate(bars, n):
            self.low[i], self.high[i] = (bar[2], bar[1]) if bar else (-math.inf, math.inf)
        for i in range(n-1, 0, -1):
            self.low[i] = min(self.low[2*i], self.low[2*i+1])
            self.high[i] = max(self.high[2*i], self.high[2*i+1])

    def first(self, start, lo, hi):
        i = self.size + start
        while True:
            while i % 2 == 0:
                i //= 2
            if self.low[i] <= lo or self.high[i] >= hi:
                while i < self.size:
                    i *= 2
                    if self.low[i] > lo and self.high[i] < hi:
                        i += 1
                return i - self.size
            i += 1
            if i & (i-1) == 0:
                return None


def simulate(times, quotes, entries, side, level, quantity, fee, breaks):
    wins, losses, pnl = [], [], []
    ambiguous = invalid = pending = 0
    long = side == "LONG"
    for i, price in entries:
        delta = price * level / 100
        lo, hi = price-delta, price+delta
        j = quotes.first(i, lo, hi)
        if breaks[i] <= (len(times) if j is None else j):
            invalid += 1
            continue
        if j is None:
            pending += 1
            continue
        bar = quotes.bars[j]
        if bar is None:
            invalid += 1
            continue
        o, h, l, _ = bar
        if o <= lo or o >= hi:
            exit_price = o
        elif l <= lo and h >= hi:
            ambiguous += 1
            continue
        else:
            exit_price = hi if h >= hi else lo
        move = (exit_price-price) * (1 if long else -1)
        (wins if move > 0 else losses).append((times[j]-times[i])/60)
        pnl.append(move*quantity - 2*fee)
    return dict(side=side, target_pct=level, entries=len(entries), TP=len(wins), SL=len(losses),
                ambiguous=ambiguous, invalid=invalid, pending=pending,
                win_pct=100*len(wins)/len(pnl) if pnl else None,
                mean_net=stats.fmean(pnl) if pnl else None,
                TP_minutes=summary(wins), SL_minutes=summary(losses))


def analyze(path, args):
    zone, ny = ZoneInfo(args.zone), ZoneInfo(US)
    start, end = map(clock, args.session.split("-"))
    if end <= start:
        raise ValueError("Session must start and finish on the same local day")
    groups = defaultdict(lambda: defaultdict(list))
    days = defaultdict(list)
    times, quotes, dates, minutes = [], [], [], []
    previous = None
    excluded = missing_volume = skipped = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            ts = int(row["ts"])
            if ts % 60 or (previous is not None and ts <= previous):
                raise ValueError(f"Unordered or misaligned timestamp {ts}")
            previous = ts
            dt = datetime.fromtimestamp(ts, zone)
            m = minute(dt)
            if not start <= m < end:
                continue
            q = quote(row)
            i = len(times)
            minutes.append(m)
            times.append(ts)
            quotes.append(q)
            dates.append(dt.date())
            days[dt.date()].append(i)
            labels = ("All", dt.strftime("%H:00"),
                      "US overlap" if 570 <= minute(dt.astimezone(ny)) < 960 else "Outside US")
            volume = float(row["volume"]) if row["volume"] else None
            if volume is None:
                missing_volume += 1
            elif not math.isfinite(volume) or volume < 0:
                raise ValueError(f"Invalid volume at {ts}")
            if not q:
                excluded += 1
                skipped += int((m-start) % args.step == 0)
            for label in labels:
                group = groups[label]
                group["minutes"].append(1)
                if volume is not None:
                    group["volume"].append(volume)
                if q:
                    bid, ask = q[0][3], q[1][3]
                    mid = (bid+ask)/2
                    group["spread"].append(ask-bid)
                    group["spread_bps"].append(10000*(ask-bid)/mid)
                    if i and quotes[i-1] and dates[i-1] == dates[i] and ts-times[i-1] == 60:
                        old = sum(x[3] for x in quotes[i-1])/2
                        group["returns"].append(100*math.log(mid/old))
    if not times or excluded == len(times):
        raise ValueError("No valid bid/ask bars in selected session")
    market = {}
    for key, g in sorted(groups.items()):
        market[key] = dict(minutes=len(g["minutes"]), spread=summary(g["spread"]),
                           spread_bps=summary(g["spread_bps"]), volume=summary(g["volume"]),
                           total_volume=sum(g["volume"]) if g["volume"] else None,
                           sd_1m_pct=stats.stdev(g["returns"]) if len(g["returns"])>1 else None)
    daily, gaps, intraday = [], [], []
    last = None
    incomplete = 0
    for day, indices in days.items():
        a, b = indices[0], indices[-1]
        complete = (len(indices) == end-start and quotes[a] and quotes[b])
        if not complete:
            incomplete += 1
            last = None
            continue
        opening = sum(x[0] for x in quotes[a])/2
        close = sum(x[3] for x in quotes[b])/2
        if last:
            gaps.append(100*(opening/last-1))
            daily.append(100*math.log(close/last))
        last = close
        intraday.append(100*(close/opening-1))
    breaks = [len(times)+1]*len(times)
    for i in range(len(times)-2,-1,-1):
        if dates[i] == dates[i+1]:
            gap = times[i+1]-times[i] > 60
        else:
            gap = minutes[i] != end-1 or minutes[i+1] != start
        breaks[i] = i+1 if gap else breaks[i+1]
    results = []
    for side, index in (("LONG",0), ("SHORT",1)):
        tree = TouchIndex([q[index] if q else None for q in quotes])
        entries = [(i,q[1-index][0]) for i,q in enumerate(quotes)
                   if q and (minutes[i]-start)%args.step == 0]
        for level in LEVELS:
            results.append(simulate(times,tree,entries,side,level,args.quantity,args.fee,breaks))
    with path.open("rb") as f:
        digest = hashlib.file_digest(f,"sha256").hexdigest()
    return dict(file=path.name, sha256=digest, settings=dict(zone=args.zone, session=args.session,
                step=args.step, quantity=args.quantity, fee=args.fee),
                quality=dict(days=len(days), minutes=len(times), invalid_quotes=excluded,
                             missing_volume=missing_volume, incomplete_days=incomplete,
                             missing_minutes=len(days)*(end-start)-len(times), skipped_entries_per_side=skipped),
                market=market, daily=dict(close_log_return_pct=summary(daily),
                    daily_sd_pct=stats.stdev(daily) if len(daily)>1 else None,
                    open_close_pct=summary(intraday), signed_gap_pct=summary(gaps),
                    absolute_gap_pct=summary(map(abs,gaps)),
                    nonzero_gap_pct=100*sum(abs(x)>1e-10 for x in gaps)/len(gaps) if gaps else None,
                    gaps_ge_0_5_pct=sum(abs(x)>=0.5 for x in gaps)),
                simulations=results)


def render(report):
    def fmt(x):
        if x is None:
            return "—"
        return escape(f"{x:,.6g}" if isinstance(x,float) else str(x))

    def table(rows):
        header = "".join(f"<th>{fmt(k)}</th>" for k in rows[0])
        body = "".join("<tr>"+"".join(f"<td>{fmt(x)}</td>" for x in row.values())+"</tr>" for row in rows)
        return f"<div><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>"

    title = fmt(report["file"])
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{title}</title><style>
    body{{font:15px system-ui;color:#172f46;margin:4%;background:#f4f7fa}}
    h1{{overflow-wrap:anywhere}} h2{{margin:32px 0 8px;color:#106966}}
    div{{overflow:auto}} table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
    th,td{{padding:8px;text-align:right;white-space:nowrap}}th{{background:#16334b;color:white}}
    tr:nth-child(odd){{background:white}}td:first-child,th:first-child{{text-align:left}}
    small{{overflow-wrap:anywhere}}@media print{{body{{font-size:9px}}th,td{{padding:3px}}}}
    </style><body><b>PYQUANTTRADING / M1</b><h1>{title}</h1>
    <p>{' · '.join(f'{k} {fmt(v)}' for k,v in report['settings'].items())}</p>
    <small>SHA-256 {report['sha256']}</small><h2>Session coverage</h2>"""
    html += table([report["quality"]])
    html += """<h2>Symmetric first touch</h2>
    <p>Independent overlapping entries. Win % counts TP and SL only. Mean net uses resolved
    outcomes in quote currency after the configured fee per order. Zero fee means gross.
    No slippage or financing. Ambiguous, invalid and pending outcomes are excluded.</p>"""
    sims = report["simulations"]
    html += table([{k:v for k,v in s.items() if not isinstance(v,dict)} for s in sims])
    html += "<h2>Elapsed minutes to TP or SL</h2><p>Includes closed hours. Zero means the entry bar.</p>"
    html += table([dict(side=s["side"],target_pct=s["target_pct"],hit=k,**s[k+"_minutes"])
                   for s in sims for k in ("TP","SL")])
    daily = report["daily"]
    html += "<h2>Daily volatility and overnight gaps</h2>"
    html += table([{k:v for k,v in daily.items() if not isinstance(v,dict)}])
    html += table([dict(metric=k,**v) for k,v in daily.items() if isinstance(v,dict)])
    html += """<p>Close-to-close log returns and close-to-next-open gaps use adjacent full
    observed sessions. Gap frequency includes weekends. Missing dates and holidays are not distinguished.
    gaps_ge_0_5_pct counts absolute gaps of at least 0.5%.</p>"""
    market = report["market"]
    keys = sorted(market,key=lambda k: (k!="All", k[0].isdigit(), k))
    html += "<h2>Intraday volatility and activity</h2><p>US overlap uses 09:30–16:00 New York time, without an exchange calendar. SD is the sample standard deviation of consecutive one-minute midpoint log returns in percent.</p>"
    html += table([dict(window=k,**{a:b for a,b in market[k].items() if not isinstance(b,dict)}) for k in keys])
    for key,label in (("spread_bps","Closing spread · basis points"),("spread","Closing spread · price units"),("volume","Reported volume per minute")):
        html += f"<h2>{label}</h2>" + table([dict(window=k,**market[k][key]) for k in keys])
    return html+"</body></html>"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--zone", default="Europe/Rome")
    parser.add_argument("--session", default="09:00-17:30")
    parser.add_argument("--step", type=int, default=5)
    parser.add_argument("--quantity", type=int, default=1)
    parser.add_argument("--fee", type=float, default=0, help="Flat cost per order in quote currency")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.step < 1 or args.quantity < 1 or args.fee < 0 or not math.isfinite(args.fee):
        parser.error("Use positive step and quantity and a finite nonnegative fee")
    paths = sorted({p for item in args.inputs for p in
                    (item.glob("*_M1_*.csv") if item.is_dir() else [item])})
    if not paths:
        parser.error("No M1 CSV files found")
    failed = False
    for path in paths:
        try:
            print(f"Reading {path}", flush=True)
            result = analyze(path,args)
            folder = args.out or path.parent/"benchmarks"
            folder.mkdir(parents=True,exist_ok=True)
            key = hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()[:12]
            base = folder/f"{path.stem}_{key}.benchmark"
            for ext, text in [(".json",json.dumps(result,indent=2,allow_nan=False)),(".html",render(result))]:
                dest = Path(str(base)+ext)
                dest.write_text(text,encoding="utf-8")
                print(dest)
        except ZoneInfoNotFoundError as exc:
            parser.error(f"{exc}. Check --zone and run python -m pip install tzdata")
        except (ValueError, KeyError, OSError, TypeError, csv.Error) as exc:
            print(f"Error | {path} | {exc}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
