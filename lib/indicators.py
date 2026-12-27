"""Normalized BID-open previews and separate finalized indicator values."""
from bisect import bisect_right
from datetime import datetime, timedelta
from math import isfinite

from lib.price_indicators import KINDS as PRICES, Indicator, normalized
from lib.timeframes import has_majority
from lib.volume_indicators import KINDS as VOLUMES, Volume


def consecutive(end, start, schedule):
    """Check scheduled continuity across nights, weekends and holidays."""
    if start == end:
        return True
    if start < end:
        raise ValueError("Overlapping candle intervals")
    day = datetime.fromtimestamp(end-1, schedule.zone).date()
    if end != schedule.opening(day) + schedule.length(day)*60:
        return False
    while True:
        day += timedelta(days=1)
        if day.weekday() < 5 and schedule.length(day):
            return schedule.opening(day) == start


class Frame:
    def __init__(self, name, specs, schedule):
        if name == "M1":
            raise ValueError("M1 is reserved for source observations")
        self.name, self.specs, self.schedule = name, specs, schedule
        self.price_specs = [spec for spec in specs if spec[0] in PRICES]
        volumes = [spec for spec in specs if spec[0] in VOLUMES]
        if list(specs) != self.price_specs + volumes:
            raise ValueError("Expected price indicators followed by volume indicators")
        self.volume = Volume(volumes, schedule.zone) if volumes else None
        self.previous_row = self.end = None
        self.reset()

    def reset(self):
        self.indicators = [Indicator(*spec) for spec in self.price_specs]

    def preview(self, price):
        if price is None:
            return [None] * len(self.price_specs)
        return [normalized(i.kind, i.evaluate(price), price) for i in self.indicators]

    def finalized(self):
        values = self.preview(self.price if self.eligible else None)
        if self.volume:
            values.extend(self.volume.preview(self.volume.expected))
        return values

    def step(self, row, number):
        values = self.open_row(row)
        self.finish_row(row, number)
        return values

    def open_row(self, row):
        """Read only the open quote, time and predetermined calendar fields."""
        prefix = self.name + "_"
        if row[prefix+"start_ts"] in ("", None):
            return [None] * (1+2*len(self.specs))
        start, end = int(row[prefix+"start_ts"]), int(row[prefix+"end_ts"])
        ts = int(row["ts"])
        if not start <= ts < end:
            raise ValueError(f"{self.name} outside interval at {ts}")

        final = [None] * len(self.specs)
        if self.end is not None and end != self.end:
            if self.end > ts:
                raise ValueError("Cannot commit a candle before its scheduled end")
            adjacent = consecutive(self.end, start, self.schedule)
            if self.eligible and adjacent:
                final = self.preview(self.price)
                for indicator in self.indicators:
                    indicator.evaluate(self.price, commit=True)
            else:
                self.reset()
                final = [None] * len(self.price_specs)
            if self.volume:
                closed = self.volume.commit()
                final.extend(closed if adjacent else [None] * len(closed))
            self.previous_row = self.number if adjacent and (self.eligible or self.volume) else None

        if self.volume and self.end != end:
            self.volume.begin(start, int(row[prefix+"expected"]))
        elapsed = int(row[prefix+"elapsed"])
        # Only the current open and prior minutes are observable at decision time.
        prior = self.count if end == self.end else 0
        opening = float(row["bid_o"] or 0)
        usable = (isfinite(opening) and opening > 0
                  and has_majority(prior + 1, elapsed))
        current = self.preview(opening if usable else None)

        if self.volume:
            current.extend(self.volume.preview(elapsed - 1))

        return [self.previous_row, *current, *final]

    def finish_row(self, row, number):
        """Called only after all decision values have been written."""
        prefix = self.name + "_"
        if row[prefix+"start_ts"] in ("", None):
            return
        self.end, self.number = int(row[prefix+"end_ts"]), number
        self.count = int(row[prefix+"bid_n"])
        close = row[prefix+"bid_c"]
        self.price = float(close) if close else None
        self.eligible = self.price is not None and has_majority(
            self.count, int(row[prefix+"expected"]))
        if self.volume:
            self.volume.stage(int(row[prefix+"elapsed"]), int(row[prefix+"volume_n"]),
                              row[prefix+"volume"])


def lookup(rows, index, frame, indicator, shift=0):
    """Read an open preview or the finalized value emitted after a boundary."""
    if shift < 0 or index < 0:
        raise ValueError("Expected nonnegative shift and row")
    key = frame+"_"+indicator
    if not shift:
        value = rows[index][key]
    else:
        for _ in range(shift):
            link = rows[index][frame+"_prev_row"]
            if link in ("", None):
                return None
            if not 0 <= int(link) < index:
                raise ValueError("Invalid previous row link")
            boundary = index
            index = int(link)
        # Weekend rows in a custom session can have no W1 snapshot.
        first = index + 1
        while first < boundary and rows[first][frame+"_prev_row"] in ("", None):
            first += 1
        value = rows[first][key+"_final"]
    return None if value in ("", None) else float(value)


def lookup_at(rows, decision_ts, frame, indicator, shift=0):
    """Select the latest snapshot available at a UTC decision time in seconds."""
    index = bisect_right(rows, decision_ts, key=lambda row: int(row["available_ts"])) - 1
    if index < 0:
        return None
    return lookup(rows, index, frame, indicator, shift)
