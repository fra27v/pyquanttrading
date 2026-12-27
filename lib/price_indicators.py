"""SMA, EMA and Wilder RSI with separate preview and commit operations."""
from collections import deque

KINDS = ("sma", "ema", "rsi")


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


def normalized(kind, value, price):
    """RSI fraction or softsign of the relative price gap in percentage points."""
    if value is None:
        return None
    if kind == "rsi":
        return min(1.0, max(0.0, value / 100))
    gap = price - value
    return 0.5 + 0.5 * gap / (0.01 * value + abs(gap))


class MovingScale:
    """RMS of the preceding valid finalized relative MA gaps."""
    def __init__(self, window):
        self.squares = deque(maxlen=window)
        self.rms = None

    def preview(self, price, average):
        if average is None or not self.rms:
            return None
        gap = (price-average)/average
        return 0.5 + 0.5*gap/(self.rms + abs(gap))

    def commit(self, price, average):
        if average is None:
            return
        self.squares.append(((price-average)/average)**2)
        if len(self.squares) == self.squares.maxlen:
            self.rms = (sum(self.squares)/len(self.squares))**0.5
