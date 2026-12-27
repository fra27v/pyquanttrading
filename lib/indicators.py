"""Normalized BID-open previews and separate finalized indicator values."""
from bisect import bisect_right
from datetime import datetime, timedelta
from math import isfinite

from lib.price_indicators import KINDS as PRICES, Indicator, MovingScale, normalized
from lib.technical_indicators import Bar, Technical, GROUPS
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
    def __init__(self, name, specs, schedule, groups=(), rms_window=30):
        if name == "M1":
            raise ValueError("M1 is reserved for source observations")
        self.name, self.specs, self.schedule = name, specs, schedule
        self.groups, self.rms_window = groups, rms_window
        self.extra = sum(len(GROUPS[g]) for g in groups)
        self.price_specs = [spec for spec in specs if spec[0] in PRICES]
        volumes = [spec for spec in specs if spec[0] in VOLUMES]
        if list(specs) != self.price_specs + volumes:
            raise ValueError("Expected price indicators followed by volume indicators")
        self.volume = Volume(volumes, schedule.zone) if volumes else None
        self.previous_row = self.end = None
        self.reset()

    def reset(self):
        self.indicators = [Indicator(*spec) for spec in self.price_specs]
        self.scales = [MovingScale(self.rms_window) if self.rms_window and i.kind != "rsi"
                       else None for i in self.indicators]
        self.tech = Technical(self.groups) if self.groups else None

    def preview(self, price):
        if price is None:
            return [None] * len(self.price_specs)
        return [scale.preview(price,i.evaluate(price)) if scale else normalized(i.kind,i.evaluate(price),price)
                for i,scale in zip(self.indicators,self.scales)]

    def finalized(self):
        values = self.preview(self.price if self.eligible else None)
        if self.volume:
            values.extend(self.volume.preview(self.volume.expected))
        if self.tech:
            values.extend(self.tech.evaluate(self.bar if self.eligible else None))
        return values

    def step(self, row, number):
        values = self.open_row(row)
        self.finish_row(row, number)
        return values

    def open_row(self, row):
        """Read only the open quote, time and predetermined calendar fields."""
        prefix = self.name + "_"
        if row[prefix+"start_ts"] in ("", None):
            return [None] * (1+2*(len(self.specs)+self.extra))
        start, end = int(row[prefix+"start_ts"]), int(row[prefix+"end_ts"])
        ts = int(row["ts"])
        if not start <= ts < end:
            raise ValueError(f"{self.name} outside interval at {ts}")

        final = [None] * (len(self.specs)+self.extra)
        if self.end is not None and end != self.end:
            if self.end > ts:
                raise ValueError("Cannot commit a candle before its scheduled end")
            adjacent = consecutive(self.end, start, self.schedule)
            if self.eligible and adjacent:
                final = self.preview(self.price)
                for indicator,scale in zip(self.indicators,self.scales):
                    if scale:
                        scale.commit(self.price,indicator.evaluate(self.price))
                    indicator.evaluate(self.price, commit=True)
            else:
                self.reset()
                final = [None] * len(self.price_specs)
            if self.volume:
                closed = self.volume.commit()
                final.extend(closed if adjacent else [None] * len(closed))
            if self.tech:
                final.extend(self.tech.evaluate(self.bar, commit=True)
                             if self.eligible and adjacent else [None]*self.extra)
            self.previous_row = self.number if adjacent and (self.eligible or self.volume) else None

        if self.tech and self.end != end:
            self.bar = None
            self.volume_count = 0
            self.running_volume = None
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

        if self.tech:
            bar = None
            if usable:
                v = 0. if elapsed == 1 else (
                    self.running_volume if has_majority(self.volume_count,elapsed-1) else None)
                b = self.bar
                bar = (Bar(b.o,max(b.h,opening),min(b.l,opening),opening,v)
                       if b else Bar(opening,opening,opening,opening,v))
            current.extend(self.tech.evaluate(bar))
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
        if self.tech:
            self.volume_count = int(row[prefix+"volume_n"])
            raw = row[prefix+"volume"]
            self.running_volume = float(raw) if raw not in ("",None) else None
            # Preserve known extrema even during a temporary coverage failure.
            if self.price is not None:
                v = self.running_volume if has_majority(
                    self.volume_count,int(row[prefix+"expected"])) else None
                self.bar = Bar(*(float(row[prefix+"bid_"+k]) for k in "ohlc"),v)
            else:
                o,h,l,c = (float(row["bid_"+k] or 0) for k in "ohlc")
                if 0 < l <= min(o,c) <= max(o,c) <= h and isfinite(h):
                    b = self.bar
                    self.bar = (Bar(b.o,max(h,b.h),min(l,b.l),c,None)
                                if b else Bar(o,h,l,c,None))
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
