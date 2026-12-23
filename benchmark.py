"""Offline M1 market statistics and symmetric first-touch experiments."""
import argparse
from lib.instruments import CATALOG, datasets, load_catalog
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
DEFAULT_POLICY = "bridge-invalid"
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


def positive(value):
    try:
        x = float(value)
        return x if 0 < x < math.inf else None
    except (ValueError, TypeError):
        return None


def exit_bar(row, prefix):
    """Only O/H/L of the executable side matter. Keep known opening fills."""
    o, h, l = (positive(row.get(prefix+"_"+k)) for k in "ohl")
    if o is None and h is None and l is None:
        return None
    if h is None or l is None or h < l or (o is not None and not l <= o <= h):
        # Force inspection. An opening fill can still settle the position.
        return (o, math.inf, -math.inf, None)
    return (o, h, l, None)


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


def session_paths(times, quotes, dates, minutes, start, end, policy,
                  opposite=None, max_side_gap=5):
    """Classify transitions into each observed minute without filling prices."""
    n = len(times)
    keep = list(range(n))
    if policy == "bridge-invalid":
        skip = set()
        for i, bar in enumerate(quotes):
            if bar is not None or not i or quotes[i-1] is None:
                continue
            j = i+1
            while j < n and quotes[j] is None:
                j += 1
            if j == n or dates[i] != dates[j] or times[j]-times[i] != 60*(j-i):
                continue
            opening = dates[i-1] != dates[i] and minutes[i] == start
            inside = dates[i-1] == dates[i] and times[i]-times[i-1] == 60
            if inside and j-i == 1:
                skip.add(i)  # Original single-minute policy.
            elif (opposite is not None and (inside or opening) and j-i <= max_side_gap
                  and quotes[j][0] is not None and math.isfinite(quotes[j][1])
                  and all(opposite[t] and opposite[t][0] is not None
                          and math.isfinite(opposite[t][1]) for t in range(i,j))):
                skip.update(range(i,j))
        keep = [i for i in keep if i not in skip]
    breaks = [len(keep)+1]*len(keep)
    bridges, early = [0], [0]
    for k in range(1,len(keep)):
        a, b = keep[k-1], keep[k]
        overnight = dates[a] != dates[b]
        short_day = overnight and minutes[a] < end-1
        bridge = (not overnight and policy != "strict" and times[b]-times[a] == 120
                  and quotes[a] is not None and quotes[b] is not None)
        skipped = b-a-1
        bridges.append(bridges[-1]+(skipped or int(bridge)))
        early.append(early[-1]+int(short_day))
        if overnight:
            blocked = minutes[a+1] != start or (short_day and policy == "strict")
        else:
            blocked = times[b]-times[a] != 60 and not bridge and not skipped
        if blocked:
            breaks[k-1] = k
    for k in range(len(keep)-2,-1,-1):
        breaks[k] = min(breaks[k], breaks[k+1])
    return keep, breaks, bridges, early


def issue(row, prefix):
    raw = [row.get(prefix+"_"+k) for k in "ohlc"]
    o, h, l, _ = map(positive, raw)
    bad = [name for name, x in zip(("open","high","low"),(o,h,l)) if x is None]
    reason = "missing_or_nonpositive_" + "_".join(bad) if bad else (
        "inverted_range" if h < l else "open_outside_range")
    return dict(reason=reason, **dict(zip(("open","high","low","close"),raw)))


def isolated_ranges(times, dates, bars, issues):
    """Bound surviving observations only for isolated partial exit bars."""
    def complete(i):
        b = bars[i]
        return b and b[0] is not None and math.isfinite(b[1])
    bounds = {}
    for i in range(1,len(bars)-1):
        bar = bars[i]
        if (not bar or math.isfinite(bar[1]) or not complete(i-1) or not complete(i+1)
                or dates[i-1] != dates[i+1] or times[i]-times[i-1] != 60
                or times[i+1]-times[i] != 60):
            continue
        detail = issues[times[i]]
        prices = [positive(detail[k]) for k in ("open","high","low","close")]
        valid = [x for x in prices if x is not None]
        if valid:
            bounds[times[i]] = min(valid), max(valid)
    return bounds


def simulate(times, quotes, entries, side, level, quantity, fee, breaks,
             bridges=None, early=None, anomalies=None, bounds=None, issues=None, dates=None, fee_rate=0):
    wins, losses, pnl = [], [], []
    ambiguous = invalid = pending = 0
    post_gap_exits = bridged = carried = 0
    blocked = affected = resolved_affected = 0
    partial = resolved_partial = same_day = 0
    def audit(index, key):
        if issues is not None:
            detail = issues[times[index]]
            detail[key] = detail.get(key, 0) + 1

    long = side == "LONG"
    for i, price in entries:
        delta = price * level / 100
        lo, hi = price-delta, price+delta
        j = quotes.first(i, lo, hi)
        used_partial = False
        while j is not None and j < breaks[i] and bounds and times[j] in bounds:
            low, high = bounds[times[j]]
            if low <= lo or high >= hi:
                break
            audit(j, "assumed_continuations")
            used_partial = True
            j = quotes.first(j+1, lo, hi)
        partial += int(used_partial)
        last = len(times)-1 if j is None else j
        encountered = anomalies is not None and anomalies[min(last+1, breaks[i])] > anomalies[i]
        affected += int(encountered)
        if breaks[i] <= last:
            blocked += 1
            invalid += 1
            continue
        if bridges is not None and bridges[last] > bridges[i]:
            bridged += 1
        if early is not None and early[last] > early[i]:
            carried += 1
        if j is None:
            pending += 1
            continue
        bar = quotes.bars[j]
        if bar is None:
            audit(j, "invalidations")
            invalid += 1
            continue
        o, h, l, _ = bar
        if o is not None and (o <= lo or o >= hi):
            exit_price = o
        elif o is None or not math.isfinite(h):
            audit(j, "invalidations")
            invalid += 1
            continue
        elif l <= lo and h >= hi:
            ambiguous += 1
            continue
        else:
            exit_price = hi if h >= hi else lo
        if bridges is not None and j > i and bridges[j] > bridges[j-1]:
            post_gap_exits += 1
        resolved_partial += int(used_partial)
        if dates is not None:
            same_day += int(dates[i] == dates[j])
        resolved_affected += int(encountered)
        move = (exit_price-price) * (1 if long else -1)
        (wins if move > 0 else losses).append((times[j]-times[i])/60)
        costs = sum(max(fee, x*quantity*fee_rate) for x in (price, exit_price))
        pnl.append(move*quantity - costs)
    return dict(side=side, target_pct=level, entries=len(entries), TP=len(wins), SL=len(losses),
                ambiguous=ambiguous, invalid=invalid, pending=pending,
                bridged=bridged, early_carry=carried, post_gap_exits=post_gap_exits,
                invalid_gap=blocked, invalid_exit=invalid-blocked,
                with_anomaly=affected, resolved_with_anomaly=resolved_affected,
                partial_trials=partial, resolved_partial=resolved_partial,
                median_minutes=stats.median(wins+losses) if pnl else None,
                same_day_pct=100*same_day/len(pnl) if pnl and dates is not None else None,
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
    sides = ([], [])
    details = ({}, {})
    openings = {}
    anomalies = [0]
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
            bid = exit_bar(row, "bid")
            ask = exit_bar(row, "ask")
            for index, bar in enumerate((bid,ask)):
                if not bar or bar[0] is None or not math.isfinite(bar[1]):
                    details[index][ts] = issue(row, ("bid","ask")[index])
            sides[0].append(bid)
            sides[1].append(ask)
            anomalies.append(anomalies[-1] + int(q is None))
            if (m-start) % args.step == 0:
                bo, ao = bid and bid[0], ask and ask[0]
                if bo is not None and ao is not None and bo <= ao:
                    openings[i] = (bo, ao)
                else:
                    skipped += 1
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
    if not times:
        raise ValueError("No minutes in selected session")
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
    policy = getattr(args, "policy", DEFAULT_POLICY)
    keep, breaks, bridges, early = session_paths(times,quotes,dates,minutes,start,end,policy)
    results = []
    side_quality = {}
    diagnostics = []
    levels = getattr(args,"levels",LEVELS)
    rate = getattr(args,"fee_rate",0)
    limit = getattr(args,"max_side_gap",5)
    for side, index in (("LONG",0), ("SHORT",1)):
        bars = sides[index]
        # Only an entirely absent O/H/L can be skipped. Never discard a known open.
        indices, stops, holes, carries = session_paths(times,bars,dates,minutes,start,end,policy,
                                                      sides[1-index],limit)
        timeline = [times[i] for i in indices]
        counts = [0] + [anomalies[i+1] for i in indices]
        tree = TouchIndex([bars[i] for i in indices])
        entries = [(k,openings[i][1-index]) for k,i in enumerate(indices) if i in openings]
        side_quality[side] = dict(skipped_exit_bars=len(times)-len(indices),
                                  bridged_minutes=holes[-1])
        issues = details[index]
        bounds = isolated_ranges(times,dates,bars,issues) if policy == "bridge-invalid" else {}
        sim_dates = [dates[i] for i in indices]
        for level in levels:
            results.append(simulate(timeline,tree,entries,side,level,args.quantity,args.fee,
                                    stops,holes,carries,counts,bounds,issues,sim_dates,rate))
        for ts, info in issues.items():
            diagnostics.append(dict(side=side, time=datetime.fromtimestamp(ts,zone).isoformat(),
                                    invalidations=info.get("invalidations",0),
                                    assumed_continuations=info.get("assumed_continuations",0),
                                    **{k:info[k] for k in ("reason","open","high","low","close")}))
    diagnostics.sort(key=lambda d: (-d["invalidations"],-d["assumed_continuations"]))
    with path.open("rb") as f:
        digest = hashlib.file_digest(f,"sha256").hexdigest()
    return dict(exit_issues=diagnostics, exit_quality=side_quality, file=path.name, sha256=digest, settings=dict(max_side_gap=limit,levels=list(levels),policy=policy, zone=args.zone, session=args.session,
                step=args.step, quantity=args.quantity, fee=args.fee, fee_rate=rate),
                quality=dict(bridged_minutes=bridges[-1], masked_quotes=len(times)-len(keep),
                             early_transitions=early[-1], days=len(days), minutes=len(times), invalid_quotes=excluded,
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
    outcomes in quote currency after the larger of the minimum and proportional fee per order. Both zero means gross.
    No slippage or financing. Ambiguous, invalid and pending outcomes are excluded.</p>"""
    sims = report["simulations"]
    audit = ("partial_trials","resolved_partial","bridged","early_carry","post_gap_exits","invalid_gap","invalid_exit",
             "with_anomaly","resolved_with_anomaly")
    html += table([{k:v for k,v in s.items() if k not in audit and not isinstance(v,dict)} for s in sims])
    html += """<h2>Continuity checks</h2><p>Bridged and early carry count trials passing
    quote holes or short sessions. They can overlap. Post-gap exits count resolved TP or SL
    on the first valid bar after a quote hole. A prior touch may have gone unseen. Missing prices are never interpolated.</p>"""
    html += table([dict(side=k,**v) for k,v in report["exit_quality"].items()])
    html += "<p>Invalid gap counts blocked transitions. Invalid exit counts insufficient exit-side data. With anomaly counts trials encountering a flagged quote, including resolved trials.</p>"
    html += table([{k:s[k] for k in ("side","target_pct",*audit)} for s in sims])
    if report["exit_issues"]:
        html += "<h2>Exit quote diagnostics</h2><p>Top 20 bars by invalidations across all levels. Full list in JSON. Partial trials assume no hidden touch on isolated damaged bars.</p>"
        html += table(report["exit_issues"][:20])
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
    parser.add_argument("inputs", nargs="+", help="Catalog IDs, CSV files or directories")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--year", type=int, help="Filter by start year in the filename")
    parser.add_argument("--policy", choices=("resume", "strict", "bridge-invalid"),
                        default=DEFAULT_POLICY, help="Session and isolated missing-minute handling (default: %(default)s)")
    parser.add_argument("--max-side-gap", type=int, default=5,
                        help="Maximum consecutive one-sided missing minutes to bridge (default 5)")
    parser.add_argument("--zone", default="Europe/Rome")
    parser.add_argument("--session", default="09:00-17:30")
    parser.add_argument("--step", type=int, default=5)
    parser.add_argument("--levels", nargs="+", type=float, default=LEVELS,
                        help="Symmetric distances in percent, e.g. --levels 0.5 0.75 1 1.5 2")
    parser.add_argument("--quantity", type=int, default=1)
    parser.add_argument("--fee", type=float, default=0, help="Flat fee or minimum per order")
    parser.add_argument("--fee-rate", type=float, default=0, help="Decimal rate on each order value")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.max_side_gap < 1:
        parser.error("Use a positive --max-side-gap")
    if any(not 0 < x < 100 for x in args.levels) or len(set(args.levels)) != len(args.levels):
        parser.error("Use distinct levels between 0 and 100 percent")
    if not 0 <= args.fee_rate < 1:
        parser.error("Use a decimal fee rate from 0 to less than 1")
    if args.step < 1 or args.quantity < 1 or args.fee < 0 or not math.isfinite(args.fee):
        parser.error("Use positive step and quantity and a finite nonnegative fee")
    try:
        instruments, folders = load_catalog(args.catalog)
        paths = sorted({p for item in args.inputs
                        for p in datasets(item, instruments, folders, args.year)})
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(str(exc))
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
