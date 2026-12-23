"""Incremental, session-aligned snapshots from completed M1 observations."""
import math
import re
from datetime import datetime, timedelta

from lib.sessions import Schedule

SIDES = ("trade", "bid", "ask")
META = ("start_ts", "end_ts", "elapsed", "expected", "observed", "closed")
FIELDS = (*META, *(f"{side}_{k}" for side in SIDES for k in "nohlc"), "volume_n", "volume")


def session_bounds(session):
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)", session)
    if not match:
        raise ValueError("Expected HH:MM-HH:MM")
    h, m, hh, mm = map(int, match.groups())
    start, end = h * 60 + m, hh * 60 + mm
    if end <= start:
        raise ValueError("Use a single same-day session")
    return start, end


def periods(names, length):
    result = {}
    for name in names:
        name = name.upper()
        if name == "W1":
            size = length * 5
        elif name == "D1":
            size = length
        elif re.fullmatch(r"[MH][1-9]\d{0,3}", name):
            size = int(name[1:]) * (60 if name[0] == "H" else 1)
        else:
            raise ValueError(f"Unknown timeframe {name}. Use M5, H1, D1 or W1.")
        if size in result.values() or (name != "W1" and not 1 < size <= length):
            raise ValueError(f"{name}: use distinct periods between 2 and {length} minutes")
        result[name] = size
    return result


def read_minute(row):
    bars = []
    for side in SIDES:
        fields = [row[f"{side}_{k}"] for k in "ohlc"]
        bar = None
        if all(v not in ("", None) for v in fields):
            o, h, l, c = map(float, fields)
            if 0 < l <= o <= h < math.inf and l <= c <= h:
                bar = (o, h, l, c)
        bars.append(bar)
    volume = float(row["volume"]) if row["volume"] not in ("", None) else None
    if volume is not None and not 0 <= volume < math.inf:
        raise ValueError(f"Invalid volume at {row['ts']}")
    return bars, volume


def has_majority(count, scheduled):
    """Use elapsed M1 slots for a forming bar and expected slots at close."""
    return 2 * count > scheduled


def closed_value(row, frame, field, decision_ts):
    """Read a field from the interval's last snapshot, even after a missing tail."""
    prefix = frame + "_"
    if not row.get(prefix + "end_ts") or decision_ts < int(row[prefix + "end_ts"]):
        return None
    source = field.split("_")[0]
    if not has_majority(int(row[prefix + source + "_n"]), int(row[prefix + "expected"])):
        return None
    return float(row[prefix + field])


class Candle:
    def __init__(self, start, end, expected):
        self.end = end
        self.start = start
        self.expected = expected
        self.observed = 0
        self.counts = [0] * len(SIDES)
        self.bars = [None] * len(SIDES)
        self.volume_n = 0
        self.volume = 0.0

    def update(self, elapsed, bars, volume):
        self.observed += 1
        values = [self.start, self.end, elapsed, self.expected, self.observed, int(elapsed == self.expected)]
        for idx, bar in enumerate(bars):
            if bar is not None:
                self.counts[idx] += 1
                old = self.bars[idx]
                self.bars[idx] = bar if old is None else (
                    old[0], max(old[1], bar[1]), min(old[2], bar[2]), bar[3])
            values.append(self.counts[idx])
            values.extend(self.bars[idx] if has_majority(self.counts[idx], elapsed) else (None,) * 4)
        if volume is not None:
            self.volume_n += 1
            self.volume += volume
        values.extend((self.volume_n, self.volume if has_majority(self.volume_n, elapsed) else None))
        return values


def week_start(local, start):
    """Monday at the configured local session open."""
    return (local - timedelta(days=local.weekday())).replace(
        hour=start // 60, minute=start % 60, second=0, microsecond=0)


def snapshots(rows, frames, zone, bounds, schedule=None, audit=None):
    """Emit the M1 source and shift zero as known at ts + 60 seconds."""
    start, end = bounds
    schedule = schedule or Schedule(bounds, zone)
    day = None
    current = {}
    previous = None
    for row in rows:
        ts = int(row["ts"])
        if ts % 60 or (previous is not None and ts <= previous):
            raise ValueError(f"Expected ordered unique M1 timestamps at {ts}")
        previous = ts
        local = datetime.fromtimestamp(ts, zone)
        offset = local.hour * 60 + local.minute - start
        if not 0 <= offset < end - start:
            continue
        if day != local.date():
            day = local.date()
            length = schedule.length(day)
            week = schedule.week(day) if "W1" in frames else None
        if offset >= length:
            if audit and audit.lo <= ts < audit.hi:
                audit.excluded(day)
            continue
        origin = ts - offset * 60
        if datetime.fromtimestamp(origin, zone).utcoffset() != local.utcoffset():
            raise ValueError("Session crosses a clock change. Use a fixed-offset zone.")
        bars, volume = read_minute(row)
        values = []
        for name, size in frames.items():
            if name == "W1":
                if local.weekday() >= 5:
                    values.extend([None] * len(FIELDS))
                    continue
                key, finish, expected, before = week
                elapsed = before + offset + 1
            else:
                first = offset // size * size
                key = origin + first * 60
                expected = min(size, length - first)
                finish = key + expected * 60
                elapsed = offset - first + 1
            if name not in current or current[name].start != key:
                current[name] = Candle(key, finish, expected)
            values.extend(current[name].update(elapsed, bars, volume))
        yield row, ts + 60, values
