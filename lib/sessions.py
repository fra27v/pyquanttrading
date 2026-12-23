"""Local session schedules, independent of price availability."""
import hashlib
import tomllib
from datetime import date, datetime, time, timedelta
from pathlib import Path

CALENDARS = Path(__file__).resolve().parents[1] / "config" / "calendars"


class Schedule:
    def __init__(self, bounds, zone, path=None):
        self.start, self.end = bounds
        self.zone = zone
        self.holidays = set()
        self.closes = {}
        self.info = {"file": None, "years": []}
        if path is None:
            return
        raw = path.read_bytes()
        config = tomllib.loads(raw.decode("utf-8-sig"))
        if config.keys() - {"zone", "session", "years", "holidays", "early_closes"}:
            raise ValueError(f"{path}: unknown calendar keys")
        if config["zone"] != zone.key or config["session"] != self.clock(self.start)+"-"+self.clock(self.end):
            raise ValueError(f"{path}: session or zone differs from calendar")
        self.info = dict(file=path.name, sha256=hashlib.sha256(raw).hexdigest(),
                         years=config.get("years", []))
        self.holidays = set(config.get("holidays", []))
        if not all(type(day) is date for day in self.holidays):
            raise ValueError("Use unquoted TOML dates for holidays")
        for key, value in config.get("early_closes", {}).items():
            day = date.fromisoformat(key)
            clock = time.fromisoformat(value)
            close = clock.hour*60 + clock.minute
            if (value != self.clock(close) or not self.start < close < self.end
                    or day in self.holidays or day.weekday() >= 5):
                raise ValueError(f"Invalid early close for {key}")
            self.closes[day] = close

    @staticmethod
    def clock(minutes):
        return f"{minutes//60:02}:{minutes%60:02}"

    def length(self, day):
        if day in self.holidays or (self.info["file"] and day.weekday() >= 5):
            return 0
        return self.closes.get(day, self.end) - self.start

    def opening(self, day):
        return int(datetime.combine(day, time(self.start//60, self.start%60), self.zone).timestamp())

    def week(self, day):
        monday = day - timedelta(days=day.weekday())
        sessions = [(d, self.length(d)) for d in (monday + timedelta(days=i) for i in range(5))]
        active = [(d, n) for d, n in sessions if n]
        if not active:
            return None
        last, length = active[-1]
        return (self.opening(active[0][0]), self.opening(last) + length*60,
                sum(n for d, n in active), sum(n for d, n in active if d < day))


def schedule_for(instrument_id, bounds, zone, calendar=None):
    if calendar == "none":
        return Schedule(bounds, zone)
    if calendar is not None:
        return Schedule(bounds, zone, Path(calendar))
    path = CALENDARS / f"{instrument_id}.toml"
    if (path.parent == CALENDARS and path.is_file() and bounds == (540,1050)
            and zone.key == "Europe/Rome"):
        return Schedule(bounds, zone, path)
    return Schedule(bounds, zone)
