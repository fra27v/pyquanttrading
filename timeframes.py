"""Build shift-zero snapshot CSVs from verified collector archives."""
import argparse
import csv
import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import collector
from lib.sessions import schedule_for
from lib.timeframe_quality import Quality
from lib.instruments import CATALOG, datasets, load_catalog
from lib.settings import CONFIG, load_settings
from lib.timeframes import FIELDS, periods, session_bounds, snapshots, week_start

def week_history(path, report, zone, start, first):
    """Read only earlier timestamps in the same local week from sibling archives."""
    monday = week_start(datetime.fromtimestamp(first, zone), start)
    lower = int(monday.timestamp())
    history = {}
    sources = []
    if first <= lower:
        return [], sources
    first_date = monday.astimezone(timezone.utc).date().isoformat()
    last_date = datetime.fromtimestamp(first - 1, timezone.utc).date().isoformat()
    prefix = report["instrument"]["id"] + "_M1_"
    for other in sorted(path.parent.glob("*_M1_*.csv")):
        if other == path or not other.name.startswith(prefix):
            continue
        dates = other.stem[len(prefix):].split("_")
        if len(dates) != 2 or dates[1] < first_date or dates[0] > last_date:
            continue
        prior = collector.check(other)
        if (prior["instrument"] != report["instrument"]
                or set(prior["requested"]) != set(report["requested"])
                or prior["source"] != report["source"]):
            raise ValueError(f"{other}: incompatible weekly history")
        used = False
        with other.open(encoding="utf-8", newline="") as src:
            for row in csv.DictReader(src):
                ts = int(row["ts"])
                if ts >= first:
                    break
                if ts < lower:
                    continue
                values = {k: row[k] for k in collector.FIELDS}
                if ts in history and history[ts] != values:
                    raise ValueError(f"Conflicting weekly history at {ts}")
                history[ts] = values
                used = True
        if used:
            sources.append(dict(csv=other.name, sha256=prior["sha256"]))
    return [history[t] for t in sorted(history)], sources


def prepare(path, frames, zone, session, instrument=None, calendar=None):
    report = collector.check(path)
    if instrument and report["instrument"] != asdict(instrument):
        raise ValueError(f"{path}: contract differs from catalog")
    bounds = session_bounds(session)
    with path.open(encoding="utf-8", newline="") as src:
        first = int(next(csv.DictReader(src))["ts"])
    history, sources = (week_history(path, report, zone, bounds[0], first)
                        if "W1" in frames else ([], []))
    schedule = schedule_for(report["instrument"]["id"], bounds, zone, calendar)
    meta = dict(schema=4, calendar=schedule.info, history=sources, source=path.name, source_sha256=report["sha256"],
                instrument=report["instrument"], zone=zone.key, session=session,
                frames_minutes=frames, snapshot="M1 close", coverage="strictly more than 50% of elapsed M1 slots per feed")
    key = hashlib.sha256(json.dumps(meta).encode()).hexdigest()[:12]
    folder = path.parent / "timeframes"
    dest = folder / f"{path.stem}_{key}.timeframes.csv"
    return dest, meta, report, history, first, schedule


def build(path, frames, zone, session, instrument=None, calendar=None):
    dest, meta, report, history, first, schedule = prepare(path, frames, zone, session, instrument, calendar)
    bounds = session_bounds(session)
    audit = Quality(schedule, frames, report)
    dest.parent.mkdir(exist_ok=True)
    tmp = dest.with_suffix(".csv.part")
    header = [*collector.FIELDS, "available_ts"]
    header.extend(f"{name}_{field}" for name in frames for field in FIELDS)
    count = 0
    try:
        with path.open(encoding="utf-8", newline="") as src, tmp.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            rows = chain(history, csv.DictReader(src))
            for row, available, values in snapshots(rows, frames, zone, bounds, schedule, audit):
                audit.observe(row, values, history=available <= first)
                if available <= first:
                    continue
                writer.writerow([*(row[k] for k in collector.FIELDS), available, *values])
                count += 1
        if not count:
            raise ValueError(f"{path}: no minutes in selected session")
        meta.update(quality=audit.report(), rows=count, csv=dest.name, sha256=collector.digest(tmp))
        tmp.replace(dest)
        collector.write_json(dest.with_suffix(".json"), meta)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="Catalog ID, collector CSV or directory")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--year", type=int, help="Select by start year in the filename")
    parser.add_argument("--frames", nargs="+", help="Override configured timeframes, e.g. M5 H1 D1 W1")
    parser.add_argument("--zone", default="Europe/Rome")
    parser.add_argument("--session", default="09:00-17:30", help="Same-day local HH:MM-HH:MM")
    parser.add_argument("--calendar", help="Session calendar TOML path or none for fixed hours")
    args = parser.parse_args(argv)
    try:
        zone = ZoneInfo(args.zone)
        start, end = session_bounds(args.session)
        frames = periods(args.frames or load_settings(CONFIG)["timeframes"], end - start)
        instruments, folders = load_catalog(args.catalog)
        for path in datasets(args.input, instruments, folders, args.year):
            print(build(path, frames, zone, args.session, instruments.get(args.input), args.calendar), flush=True)
    except (OSError, ValueError, TypeError, KeyError, csv.Error, ZoneInfoNotFoundError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
