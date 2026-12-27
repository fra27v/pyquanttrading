"""Higher-frame technical features. All mutable history contains closed bars only."""
from collections import deque
from math import copysign, exp, fsum, log, log1p, sqrt
from typing import NamedTuple

from lib.price_indicators import Indicator

# Each group emits one or more correlated outputs with common parameters.
GROUPS = {
    "levels": [(k,14) for k in ("open","high","low","close")],
    "sar": [("psar","02_20")],
    "sar_level": [("sar_"+k,15) for k in ("close","high","low")],
    "percent_b": [("percent_b_"+k,20) for k in ("close","high","low")],
    "demarker": [("demarker",13)], "cci": [("cci",12)],
    "stochastic": [("stoch_k","5_3_3"),("stoch_d","5_3_3")],
    "power": [("bears",13),("bulls",13)], "rvi": [("rvi",10)],
    "macd": [("macd","12_26_9"),("macd_signal","12_26_9")],
    "wpr": [("wpr",14)], "adx": [("adx",14),("di_plus",14),("di_minus",14)],
    "momentum": [("momentum",14)], "hurst": [("hurst",20)],
    "atr": [("atr",14)], "mfi": [("mfi",14)], "cmf": [("cmf",20)],
    "obv": [("obv",20)], "vwap": [("vwap",20)], "volume_osc": [("volume_osc","5_20")],
}


class Bar(NamedTuple):
    o: float
    h: float
    l: float
    c: float
    volume: float | None

    @property
    def typical(self):
        return (self.h+self.l+self.c)/3


def unit(x):
    return min(1., max(0., x))


def sigmoid(value):
    return 1/(1+exp(-max(-700.,value)))


def log_scale(x):
    return copysign(log1p(log1p(abs(x))), x)


def position(x, low, high):
    return unit((x-low)/(high-low)) if high > low else 0.5


def signed(x, scale):
    return 0.5 + 0.5*x/(scale+abs(x)) if scale or x else 0.5


def percent_b(series):
    mean = fsum(series)/len(series)
    sigma = sqrt(fsum((x-mean)**2 for x in series)/len(series))
    return unit(0.5 + (series[-1]-mean)/(4*sigma)) if sigma else 0.5


def hurst(prices):
    """Single-window rescaled range used in the original HurstExponent indicator."""
    mean = fsum(prices)/len(prices)
    level = high = low = squares = 0.
    for price in reversed(prices):
        delta = price-mean
        level += delta
        high = max(high,level)
        low = min(low,level)
        squares += delta*delta
    if not squares or high == low:
        return 0.
    ratio = (high-low)/(1.253314*sqrt(squares/len(prices)))
    return unit(log(ratio)/log(len(prices)))


def parabolic(state, last, bar):
    """Return direction, stop, extreme and acceleration without mutating state."""
    prev = last[-1]
    if state is None:
        if bar.c >= prev.c:
            return True, min(prev.l,bar.l), max(prev.h,bar.h), .02
        return False, max(prev.h,bar.h), min(prev.l,bar.l), .02
    up, stop, extreme, af = state
    stop += af*(extreme-stop)
    if up:
        stop = min(stop,prev.l,last[-2].l)
        if bar.l < stop:
            return False, max(extreme,bar.h), bar.l, .02
        if bar.h > extreme:
            extreme, af = bar.h, min(.2, af+.02)
    else:
        stop = max(stop,prev.h,last[-2].h)
        if bar.h > stop:
            return True, min(extreme,bar.l), bar.h, .02
        if bar.l < extreme:
            extreme, af = bar.l, min(.2, af+.02)
    return up, stop, extreme, af


def volume_features(bars, out):
    """Use BID bars and reported share volume. Require a valid volume for each contributing bar."""
    if len(bars) >= 15 and all(b.volume is not None for b in bars[-14:]):
        pos = neg = 0.
        for prev,b in zip(bars[-15:],bars[-14:]):
            flow = b.typical*b.volume
            if b.typical > prev.typical:
                pos += flow
            elif b.typical < prev.typical:
                neg += flow
        if pos+neg:
            out["mfi"] = pos/(pos+neg)
    window = bars[-20:]
    if len(window)<20 or any(b.volume is None for b in window):
        return
    total = sum(b.volume for b in window)
    if not total:
        return
    flow = sum(b.volume*(2*b.c-b.h-b.l)/(b.h-b.l) for b in window if b.h>b.l)
    out["cmf"] = unit(.5+.5*flow/total)
    if len(bars) >= 21:
        change = sum(b.volume*((b.c>a.c)-(b.c<a.c)) for a,b in zip(bars[-21:],window))
        out["obv"] = unit(.5+.5*change/total)
    fast = sum(b.volume for b in window[-5:])/5
    out["volume_osc"] = fast/(fast+total/20)
    vwap = sum(b.typical*b.volume for b in window)/total
    out["vwap"] = signed(window[-1].c-vwap, .01*vwap)


class Technical:
    def __init__(self, groups):
        self.groups = set(groups)
        self.outputs = [name for group in groups for name,_ in GROUPS[group]]
        self.bars = []
        self.ema = {n: Indicator("ema",n) for n in (12,13,26)}
        self.dm = [Indicator("ema",14) for _ in range(3)]
        self.psar = None
        self.tr = deque(maxlen=13)
        self.atr = deque(maxlen=200)
        self.macd = deque(maxlen=8)
        self.stoch = deque(maxlen=2)
        self.k = deque(maxlen=2)

    def evaluate(self, bar, commit=False):
        if bar is None:
            return [None]*len(self.outputs)
        g, out = self.groups, {}
        hist = self.bars
        bars = hist+[bar]
        n = len(bars)
        o,h,l,c,_ = bar
        ema = {p:i.evaluate(c) for p,i in self.ema.items()}
        if n >= 14 and ("levels" in g or "wpr" in g):
            lo = min(b.l for b in bars[-14:])
            hi = max(b.h for b in bars[-14:])
            for name, value in zip(("open","high","low","close"),(o,h,l,c)):
                out[name] = position(value,lo,hi)
            out["wpr"] = 1-out["close"]
        if n >= 16 and "sar_level" in g:
            lo = min(b.l for b in hist[-15:])
            hi = max(b.h for b in hist[-15:])
            for name,value in (("close",c),("high",h),("low",l)):
                out["sar_"+name] = sigmoid(2*((value-lo)/(hi-lo)-.5)) if hi>lo else .5
        if n >= 20 and "percent_b" in g:
            for j,name in ((3,"close"),(1,"high"),(2,"low")):
                out["percent_b_"+name] = percent_b([b[j] for b in bars[-20:]])
        if n >= 20 and "hurst" in g:
            out["hurst"] = hurst([b.c for b in bars[-20:]])
        if n >= 15 and "momentum" in g:
            out["momentum"] = 1/(1+exp(-10*(c/hist[-14].c-1)))
        if n >= 14 and "demarker" in g:
            up = down = 0.
            for prev,b in zip(bars[-14:],bars[-13:]):
                up += max(0.,b.h-prev.h)
                down += max(0.,prev.l-b.l)
            out["demarker"] = up/(up+down) if up+down else .5
        if n >= 12 and "cci" in g:
            prices = [b.typical for b in bars[-12:]]
            mean = fsum(prices)/12
            mad = fsum(abs(p-mean) for p in prices)/12
            out["cci"] = 1/(1+exp(-(prices[-1]-mean)/(1.5*mad))) if mad else .5
        if n >= 13 and "rvi" in g:
            # Convolution of a 10-bar sum with [1,2,2,1].
            weights = (1,3,5,6,6,6,6,6,6,6,5,3,1)
            num = sum(w*(b.c-b.o) for w,b in zip(weights,bars[-13:]))
            den = sum(w*(b.h-b.l) for w,b in zip(weights,bars[-13:]))
            out["rvi"] = unit(.5+.5*num/den) if den else .5
        if n >= 5 and "stochastic" in g:
            lo = min(b.l for b in bars[-5:])
            hi = max(b.h for b in bars[-5:])
            point = (c-lo, hi-lo)
            if len(self.stoch)==2:
                num = point[0]+sum(a for a,b in self.stoch)
                den = point[1]+sum(b for a,b in self.stoch)
                k = num/den if den else .5
                out["stoch_k"] = k
                if len(self.k)==2:
                    out["stoch_d"] = (sum(self.k)+k)/3
                if commit:
                    self.k.append(k)
            if commit:
                self.stoch.append(point)
        if n >= 2:
            prev = hist[-1]
            tr = max(h,prev.c)-min(l,prev.c)
            if len(self.tr)==13:
                atr = (sum(self.tr)+tr)/14
                if len(self.atr)==200 and "atr" in g:
                    base = sum(self.atr)/200
                    out["atr"] = 1/(1+exp(-2*(atr/base-1))) if base else None
                if commit:
                    self.atr.append(atr)
            if commit:
                self.tr.append(tr)
            if "sar" in g:
                psar = parabolic(self.psar,hist,bar)
                out["psar"] = sigmoid(2*log_scale(100*(psar[1]-c)/c)-1)
                if commit:
                    self.psar = psar
            if "adx" in g:
                up,down = h-prev.h,prev.l-l
                plus = up/tr if up>max(0,down) and tr else 0.
                minus = down/tr if down>max(0,up) and tr else 0.
                a,b,signal = self.dm
                p,m = a.evaluate(plus,commit),b.evaluate(minus,commit)
                if p is not None:
                    out["di_plus"],out["di_minus"] = p,m
                    dx = abs(p-m)/(p+m) if p+m else 0.
                    out["adx"] = signal.evaluate(dx,commit)
        if ema[13] is not None and "power" in g:
            out["bears"] = sigmoid(log_scale(10000*(l-ema[13])/c))
            out["bulls"] = sigmoid(log_scale(10000*(h-ema[13])/c))
        if ema[26] is not None and "macd" in g:
            main = ema[12]-ema[26]
            out["macd"] = sigmoid(log_scale(1000*main/c)/2)
            if len(self.macd)==8:
                out["macd_signal"] = sigmoid(log_scale(1000*(sum(self.macd)+main)/(9*c))/2)
            if commit:
                self.macd.append(main)
        if g.intersection(("mfi","cmf","obv","vwap","volume_osc")):
            volume_features(bars,out)
        if commit:
            for indicator in self.ema.values():
                indicator.evaluate(c,commit=True)
            self.bars = bars[-20:]
        return [unit(out[k]) if out.get(k) is not None else None for k in self.outputs]
