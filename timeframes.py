"""Build shift-zero snapshot CSVs from verified collector archives."""
import argparse
import csv
import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import collector
from lib.instruments import CATALOG, datasets, load_catalog
from lib.timeframes import FIELDS, periods, session_bounds, snapshots

DEFAULTS = ("M5", "M15", "M30", "H1", "H4", "D1")


def build(path, frames, zone, session, instrument=None):
    report = collector.check(path)
    if instrument and report["instrument"] != asdict(instrument):
        raise ValueError(f"{path}: contract differs from catalog")
    bounds = session_bounds(session)
    meta = dict(schema=1, source=path.name, source_sha256=report["sha256"],
                instrument=report["instrument"], zone=zone.key, session=session,
                frames_minutes=frames, snapshot="M1 close", coverage="strict per feed")
    key = hashlib.sha256(json.dumps(meta).encode()).hexdigest()[:12]
    folder = path.parent / "timeframes"
    folder.mkdir(exist_ok=True)
    dest = folder / f"{path.stem}_{key}.timeframes.csv"
    tmp = dest.with_suffix(".csv.part")
    header = [*collector.FIELDS, "available_ts"]
    header.extend(f"{name}_{field}" for name in frames for field in FIELDS)
    count = 0
    try:
        with path.open(encoding="utf-8", newline="") as src, tmp.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            for row, available, values in snapshots(csv.DictReader(src), frames, zone, bounds):
                writer.writerow([*(row[k] for k in collector.FIELDS), available, *values])
                count += 1
        if not count:
            raise ValueError(f"{path}: no minutes in selected session")
        meta.update(rows=count, csv=dest.name, sha256=collector.digest(tmp))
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
    parser.add_argument("--frames", nargs="+", default=DEFAULTS, help="Examples: M5 M15 H1 D1")
    parser.add_argument("--zone", default="Europe/Rome")
    parser.add_argument("--session", default="09:00-17:30", help="Same-day local HH:MM-HH:MM")
    args = parser.parse_args(argv)
    try:
        zone = ZoneInfo(args.zone)
        start, end = session_bounds(args.session)
        frames = periods(args.frames, end - start)
        instruments, folders = load_catalog(args.catalog)
        for path in datasets(args.input, instruments, folders, args.year):
            print(build(path, frames, zone, args.session, instruments.get(args.input)), flush=True)
    except (OSError, ValueError, TypeError, KeyError, csv.Error, ZoneInfoNotFoundError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
