"""BID-close indicators. Only completed candles advance recursive state."""
from bisect import bisect_right
from collections import deque
from datetime import datetime, timedelta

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


class Frame:
    def __init__(self, name, specs, schedule):
        if name == "M1":
            raise ValueError("M1 is reserved for source observations")
        self.name, self.specs, self.schedule = name, specs, schedule
        self.previous_row = self.end = None
        self.reset()

    def reset(self):
        self.indicators = [Indicator(*spec) for spec in self.specs]

    def step(self, row, number):
        prefix = self.name + "_"
        if row[prefix+"start_ts"] in ("", None):
            return [None] * (1+len(self.specs))
        start, end = int(row[prefix+"start_ts"]), int(row[prefix+"end_ts"])
        raw = row[prefix+"bid_c"]
        price = float(raw) if raw else None
        eligible = price is not None and has_majority(
            int(row[prefix+"bid_n"]), int(row[prefix+"expected"]))
        if self.end is not None and end != self.end:
            if self.eligible and consecutive(self.end, start, self.schedule):
                for indicator in self.indicators:
                    indicator.evaluate(self.price, commit=True)
                self.previous_row = self.number
            else:
                self.reset()
                self.previous_row = None
        self.end, self.price, self.eligible, self.number = end, price, eligible, number
        return [self.previous_row, *(i.evaluate(price) if price is not None else None
                                     for i in self.indicators)]


def lookup(rows, index, frame, indicator, shift=0):
    """Read from an ordered list of CSV dictionaries using zero-based data rows."""
    if shift < 0 or index < 0:
        raise ValueError("Expected nonnegative shift and row")
    for _ in range(shift):
        link = rows[index][frame+"_prev_row"]
        if link in ("", None):
            return None
        if not 0 <= int(link) < index:
            raise ValueError("Invalid previous row link")
        index = int(link)
    value = rows[index][frame+"_"+indicator]
    return None if value in ("", None) else float(value)


def lookup_at(rows, decision_ts, frame, indicator, shift=0):
    """Select the latest snapshot available at a UTC decision time in seconds."""
    index = bisect_right(rows, decision_ts, key=lambda row: int(row["available_ts"])) - 1
    if index < 0:
        return None
    return lookup(rows, index, frame, indicator, shift)
