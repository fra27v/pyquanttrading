"""Normalized BID-open previews and separate finalized indicator values."""
from bisect import bisect_right
from collections import deque
from datetime import datetime, timedelta
from math import isfinite

from lib.timeframes import has_majority


class Indicator:
    def __init__(self, kind, period):
        self.kind, self.n = kind, period
        self.window = deque()
        self.previous = None
        self.count = 0
        self.total = self.loss = 0.0

    def evaluate(self, price, commit=False):
        """Preview a forming close or commit one final observation."""
        n = self.n
        if self.kind == "sma":
            total = self.total + price
            if commit:
                self.window.append(price)
                self.total = total - self.window.popleft() if len(self.window) == n else total
                return
            return total / n if len(self.window) == n-1 else None
        if self.kind == "ema":
            if self.count < n:
                value = self.total + price
                if self.count == n-1:
                    value /= n
            else:
                value = self.total + (price-self.total) * (2/(n+1))
            ready = self.count >= n-1
            if commit:
                self.total = value
                self.count += 1
            return value if ready else None
        if self.kind != "rsi":
            raise ValueError(f"Unknown indicator {self.kind}")
        if self.previous is None:
            if commit:
                self.previous = price
            return None
        change = price - self.previous
        # Wilder sums of gains and losses. The common divisor cancels in RSI.
        factor = 1 if self.count < n else (n-1)/n
        gain = self.total*factor + max(change, 0)
        loss = self.loss*factor + max(-change, 0)
        ready = self.count >= n-1
        if commit:
            self.total, self.loss = gain, loss
            self.count += 1
            self.previous = price
        if not ready:
            return None
        return 100*gain/(gain+loss) if gain+loss else 50.0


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


def normalized(kind, value, price):
    """RSI fraction or softsign of the relative price gap in percentage points."""
    if value is None:
        return None
    if kind == "rsi":
        return min(1.0, max(0.0, value / 100))
    gap = price - value
    return 0.5 + 0.5 * gap / (0.01 * value + abs(gap))


class Frame:
    def __init__(self, name, specs, schedule):
        if name == "M1":
            raise ValueError("M1 is reserved for source observations")
        self.name, self.specs, self.schedule = name, specs, schedule
        self.previous_row = self.end = None
        self.reset()

    def reset(self):
        self.indicators = [Indicator(*spec) for spec in self.specs]

    def preview(self, price):
        if price is None:
            return [None] * len(self.specs)
        return [normalized(i.kind, i.evaluate(price), price) for i in self.indicators]

    def step(self, row, number):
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
            if self.eligible and consecutive(self.end, start, self.schedule):
                final = self.preview(self.price)
                for indicator in self.indicators:
                    indicator.evaluate(self.price, commit=True)
                self.previous_row = self.number
            else:
                self.reset()
                self.previous_row = None

        # Only the current open and prior minutes are observable at decision time.
        prior = self.count if end == self.end else 0
        opening = float(row["bid_o"] or 0)
        usable = (isfinite(opening) and opening > 0
                  and has_majority(prior + 1, int(row[prefix+"elapsed"])))
        current = self.preview(opening if usable else None)

        # Stage the completed M1 snapshot for a later call. Never return it now.
        self.end, self.number = end, number
        self.count = int(row[prefix+"bid_n"])
        close = row[prefix+"bid_c"]
        self.price = float(close) if close else None
        self.eligible = self.price is not None and has_majority(
            self.count, int(row[prefix+"expected"]))
        return [self.previous_row, *current, *final]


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
