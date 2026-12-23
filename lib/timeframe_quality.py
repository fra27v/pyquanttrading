"""Audit each scheduled interval once, including completely missing intervals."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from lib.timeframes import FIELDS, SIDES, has_majority

SOURCES = (*SIDES, "volume")
INDEX = {s: FIELDS.index(s+"_n") for s in SOURCES}


def pct(n, total):
    return round(100*n/total, 4) if total else None


class Quality:
    def __init__(self, schedule, frames, report):
        self.schedule = schedule
        self.frames = frames
        self.lo = int(datetime.fromisoformat(report["from_utc"]).timestamp())
        self.hi = int(datetime.fromisoformat(report["until_exclusive_utc"]).timestamp())
        self.last = {name: {} for name in frames}
        self.usable = defaultdict(Counter)
        self.days = defaultdict(list)
        self.outside = Counter()
        self.crossed = Counter()
        self.bad_quotes = Counter()
        self.rows = 0

    def excluded(self, day):
        self.outside[day] += 1

    def observe(self, row, values, history=False):
        if not history:
            self.rows += 1
            ts = int(row["ts"])
            day = datetime.fromtimestamp(ts, self.schedule.zone).date()
            self.days[day].append(ts)
            for k in ("o", "c"):
                bid, ask = row["bid_"+k], row["ask_"+k]
                if bid and ask and float(bid) > float(ask):
                    self.crossed[k] += 1
                    self.bad_quotes[day] += 1
        for i, name in enumerate(self.frames):
            if history and name != "W1":
                continue
            j = i*len(FIELDS)
            start = values[j]
            if start is None:
                continue
            self.last[name][start] = values[j:j+len(FIELDS)]
            if not history:
                for source, idx in INDEX.items():
                    if values[j+idx+1] is not None:
                        self.usable[name][source] += 1

    def intervals(self, name, size, days):
        seen = set()
        for day in days:
            if name == "W1":
                week = self.schedule.week(day)
                if week and week[0] not in seen and week[1] > self.lo and week[0] < self.hi:
                    seen.add(week[0])
                    yield week[:3]
                continue
            origin = self.schedule.opening(day)
            length = self.schedule.length(day)
            for offset in range(0, length, size):
                start = origin + offset*60
                n = min(size, length-offset)
                if self.lo <= start < self.hi:
                    yield start, start+n*60, n

    def frame(self, name, size, days):
        stats = dict(candles=0, missing=0, shortened=0, missing_last_minute=0,
                     pending=0, zero_volume=0, crossed_open=0, crossed_close=0)
        counts = {s: Counter() for s in SOURCES}
        minimum = dict.fromkeys(SOURCES, 1.0)
        for start, end, expected in self.intervals(name, size, days):
            if end > self.hi:
                stats["pending"] += 1
                continue
            bar = self.last[name].get(start)
            stats["candles"] += 1
            stats["shortened"] += expected < size
            stats["missing"] += bar is None
            stats["missing_last_minute"] += int(bar is not None and not bar[5])
            valid = {}
            for s, idx in INDEX.items():
                n = bar[idx] if bar else 0
                valid[s] = has_majority(n, expected)
                c = counts[s]
                c["valid"] += valid[s]
                c["partial"] += 0 < n < expected
                c["sum"] += n/expected
                minimum[s] = min(minimum[s], n/expected)
            if valid["volume"] and bar[-1] == 0:
                stats["zero_volume"] += 1
            if valid["bid"] and valid["ask"]:
                for k, label in (("o","open"), ("c","close")):
                    stats["crossed_"+label] += bar[FIELDS.index("bid_"+k)] > bar[FIELDS.index("ask_"+k)]
        total = stats["candles"]
        stats["feeds"] = {
            s: dict(valid=c["valid"], invalid=total-c["valid"], partial=c["partial"],
                    mean_coverage_pct=pct(c["sum"], total),
                    min_coverage_pct=pct(minimum[s], 1) if total else None,
                    usable_rows_pct=pct(self.usable[name][s], self.rows))
            for s,c in counts.items()}
        return stats

    def report(self):
        cal = self.schedule
        first = datetime.fromtimestamp(self.lo, cal.zone).date()
        last = datetime.fromtimestamp(self.hi-1, cal.zone).date()
        days = [first + timedelta(days=i) for i in range((last-first).days+1)]
        issues = []
        durations = Counter()
        scheduled = Counter()
        for day in days:
            start = cal.opening(day)
            length = cal.length(day)
            if not cal.info["file"] and day.weekday() >= 5 and day not in self.days:
                continue
            if not self.lo <= start < self.hi:
                continue
            rows = self.days.get(day, [])
            if length:
                scheduled[length] += 1
                durations[len(rows)] += 1
            if (len(rows) != length or day in cal.closes or self.outside[day]
                    or self.bad_quotes[day]):
                issues.append(dict(date=day.isoformat(), expected=length, observed=len(rows),
                    scheduled_close=cal.clock(cal.start+length) if length else None,
                    early_close=day in cal.closes, excluded=self.outside[day],
                    missing=length-len(rows), crossed_endpoints=self.bad_quotes[day],
                    first=cal.clock(cal.start+(rows[0]-start)//60) if rows else None,
                    last=cal.clock(cal.start+(rows[-1]-start)//60) if rows else None))
        days = [d for d in days if d.weekday()<5 or d in self.days]
        return dict(sessions=dict(scheduled_minutes=dict(scheduled), observed_minutes=dict(durations),
                    exceptions=issues, excluded_rows=sum(self.outside.values()),
                    years_without_calendar=sorted({d.year for d in days} - set(cal.info["years"]))),
                    crossed_m1_open=self.crossed["o"], crossed_m1_close=self.crossed["c"],
                    frames={k:self.frame(k,v,days) for k,v in self.frames.items()})
