"""Precompute normalized price and relative volume indicators in one chronological CSV per instrument."""
import argparse
import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import collector
import timeframes
from lib.indicators import Frame
from lib.indicator_stats import benchmark
from lib.technical_indicators import GROUPS
from lib.instruments import CATALOG, datasets, directory, load_catalog
from lib.settings import CONFIG, INDICATORS, load_settings
from lib.timeframes import periods, session_bounds


def inputs(paths, frames, zone, session, instrument, calendar):
    sources = []
    for path in paths:
        dest, expected, _, _, _, schedule = timeframes.prepare(
            path, frames, zone, session, instrument, calendar)
        info = dest.with_suffix(".json")
        if not dest.is_file() or not info.is_file():
            raise ValueError(f"Missing {dest.name}. Run timeframes.py with matching settings first.")
        report = json.loads(info.read_text(encoding="utf-8"))
        if (report["csv"] != dest.name or any(report[k] != v for k,v in expected.items())
                or collector.digest(dest) != report["sha256"]):
            raise ValueError(f"Timeframe metadata or checksum mismatch for {dest}")
        sources.append((dest,report))
    return sources, schedule


def build(folder, sources, schedule, frames, specs, groups=(), rms_window=30):
    outputs = list(specs) + [spec for g in groups for spec in GROUPS[g]]
    names = list(frames)
    report = dict(schema=5, algorithm_version=4, price="bid_o", snapshot="M1 open",
                  final_price="higher-frame BID close", final_at="first row of next candle",
                  volume="Completed M1 slots before ts only",
                  normalization=dict(method="rolling_rms" if rms_window else "fixed", window=rms_window,
                                     rvol="V / (V + prior mean)", rvol_tod="V / (V + prior matched mean)",
                                     rsi="RSI / 100", sma_ema="0.5 + 0.5*d/(scale+abs(d)), d=price/average-1"),
                  instrument=sources[0][1]["instrument"], calendar=schedule.info,
                  session=sources[0][1]["session"], zone=schedule.zone.key,
                  frames=names, indicators=outputs, technical_groups=groups,
                  sources=[dict(csv=p.name, sha256=m["sha256"]) for p,m in sources])
    key = hashlib.sha256(json.dumps(report).encode()).hexdigest()[:12]
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{report['instrument']['id']}_{key}.indicators.csv"
    manifest = dest.with_suffix(".json")
    if dest.exists() and manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if previous.get("sha256") == collector.digest(dest):
            return dest
    tmp = dest.with_suffix(".csv.part")
    states = [Frame(name, specs, schedule, groups, rms_window) for name in names]
    header = ["ts", "time_utc", "available_ts", "norm_time"]
    for name in names:
        header.append(name+"_prev_row")
        header.extend(f"{name}_{kind}_{n}" for kind,n in outputs)
        header.extend(f"{name}_{kind}_{n}_final" for kind,n in outputs)
    previous_ts = None
    count = 0
    try:
        with tmp.open("w", newline="", encoding="utf-8") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            for path, meta in sources:
                before = count
                with path.open(newline="", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        ts = int(row["ts"])
                        if previous_ts is not None and ts <= previous_ts:
                            raise ValueError(f"Overlapping or unordered archives at {path.name}, {ts}")
                        if int(row["available_ts"]) != ts+60:
                            raise ValueError(f"Invalid availability at {ts}")
                        previous_ts = ts
                        local = datetime.fromtimestamp(ts,schedule.zone)
                        norm_time = ((local.hour*60 + local.minute + 36)//72)/20
                        values = [ts, row["time_utc"], ts, norm_time]
                        for state in states:
                            values.extend(state.open_row(row))
                        writer.writerow(values)
                        # No end-of-minute observations enter the state until now.
                        for state in states:
                            state.finish_row(row, count)
                        count += 1
                if count-before != meta["rows"]:
                    raise ValueError(f"Incorrect row count in {path}")
        # No following open exists to carry a close on the last minute of the file.
        report["terminal_closes"] = {
            state.name: dict(available_ts=state.end, values={
                f"{kind}_{period}": value for (kind,period),value in
                zip(outputs, state.finalized())})
            for state in states if state.end is not None
            and state.end == previous_ts + 60}
        report.update(rows=count, csv=dest.name, sha256=collector.digest(tmp))
        tmp.replace(dest)
        collector.write_json(manifest, report)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", help="Catalog instrument ID")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--zone", default="Europe/Rome")
    parser.add_argument("--session", default="09:00-17:30")
    parser.add_argument("--calendar", help="Same calendar override as timeframes.py")
    parser.add_argument("--frames", nargs="+", help="Higher frames matching timeframes.py")
    parser.add_argument("--through-year", type=int, help="Include archives starting through this year")
    parser.add_argument("--normalization", choices=("rolling_rms", "fixed"),
                        help="Override the configured SMA and EMA scale for this run")
    parser.add_argument("--benchmark", action="store_true", help="Write annual indicator distributions")
    parser.add_argument("--correlate", nargs=2, action="append", default=[],
                        metavar=("LEFT", "RIGHT"), help="Add a pair of preview columns to the benchmark")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(CONFIG)
        options = settings.get("indicators", {})
        specs = [(kind,n) for kind in INDICATORS for n in options.get(kind, [])]
        groups = settings["technical"]["groups"]
        norm = settings["normalization"]
        window = norm["window"] if (args.normalization or norm["method"]) == "rolling_rms" else None
        if not specs and not groups:
            raise ValueError("Configure at least one period under [indicators]")
        start, end = session_bounds(args.session)
        frames = periods(args.frames or settings["timeframes"], end-start)
        items, folders = load_catalog(args.catalog)
        folder = directory(folders, args.id)
        paths = datasets(args.id, items, folders)
        if args.through_year is not None:
            paths = [p for p in paths if p.name != "m1.csv" and
                     int(p.name.split("_M1_")[-1][:4]) <= args.through_year]
        if not paths:
            raise ValueError("No matching archives")
        sources, schedule = inputs(paths, frames, ZoneInfo(args.zone), args.session,
                                   items[args.id], args.calendar)
        dest = build(folder/"indicators", sources, schedule, frames, specs, groups, window)
        print(dest, flush=True)
        if args.benchmark or args.correlate:
            stats = benchmark(dest, schedule.zone, args.correlate)
            result = dest.with_suffix(".stats.json")
            collector.write_json(result, stats)
            print(result, flush=True)
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
