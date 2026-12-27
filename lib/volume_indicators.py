"""Relative volume from completed M1 observations only."""
from collections import defaultdict, deque
from datetime import datetime
from math import fsum

from lib.timeframes import has_majority

KINDS = ("rvol", "rvol_tod")


def relative_volume(volume, history, period):
    """Return RVOL / (1 + RVOL) using prior valid observations."""
    if volume is None or len(history) < period:
        return None
    mean = fsum(list(history)[-period:]) / period
    return volume / (volume + mean) if mean > 0 else None


class Volume:
    """Track one candle and bounded histories shared by the configured periods."""
    def __init__(self, specs, zone):
        self.specs = specs
        self.zone = zone
        limit = max(period for _, period in specs)
        self.totals = deque(maxlen=limit)
        self.profiles = defaultdict(lambda: deque(maxlen=limit))
        self.points = {}

    def begin(self, start, expected):
        local = datetime.fromtimestamp(start, self.zone)
        self.slot = local.hour * 60 + local.minute
        self.expected = expected
        self.points.clear()
        self.value = None
        self.count = 0

    def stage(self, elapsed, count, value):
        """Stage a cumulative end-of-minute snapshot for the NEXT decision."""
        self.count = count
        self.value = float(value) if value not in ("", None) else None
        if self.value is not None and has_majority(count, elapsed):
            self.points[elapsed] = self.value

    def preview(self, elapsed):
        if elapsed == 0:
            volume = 0.0
        elif has_majority(self.count, elapsed):
            volume = self.value
        else:
            volume = None
        peers = self.profiles.get((self.slot, elapsed), ())
        return [relative_volume(volume, self.totals if kind == "rvol" else peers, period)
                for kind, period in self.specs]

    def commit(self):
        # Compare before adding this candle to either baseline. Partial paths
        # can supply valid earlier cutoffs even when the final total is missing.
        result = self.preview(self.expected)
        if self.value is not None and has_majority(self.count, self.expected):
            self.totals.append(self.value)
            self.points[self.expected] = self.value
        for elapsed, value in self.points.items():
            self.profiles[self.slot, elapsed].append(value)
        return result
