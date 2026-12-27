"""Offline distribution diagnostics, independent of the indicator calculations."""
import csv
from array import array
from collections import defaultdict
from datetime import datetime
from math import fsum, sqrt
from statistics import correlation, StatisticsError


def distribution(values):
    samples = sorted(x for x in values if x == x)
    n = len(samples)
    result = dict(rows=len(values), valid=n,
                  missing_pct=100*(len(values)-n)/len(values) if values else None)
    if not n:
        return result
    for p in (0,5,25,50,75,95,100):
        index, fraction = divmod((n-1)*p,100)
        result[f"p{p}"] = samples[index] + (samples[min(index+1,n-1)]-samples[index])*fraction/100
    mean = fsum(samples)/n
    result.update(mean=mean, sd=sqrt(fsum((x-mean)**2 for x in samples)/n),
                  center_pct=100*sum(.45 <= x <= .55 for x in samples)/n,
                  extreme_pct=100*sum(x < .05 or x > .95 for x in samples)/n)
    return result


def summarize(columns, pairs):
    result = dict(features={name:distribution(values) for name,values in columns.items()},
                  correlations=[])
    for a,b in pairs:
        x,y = array("d"),array("d")
        for u,v in zip(columns[a],columns[b]):
            if u == u and v == v:
                x.append(u)
                y.append(v)
        try:
            r = correlation(x,y)
        except StatisticsError:
            r = None
        result["correlations"].append(dict(left=a,right=b,n=len(x),pearson=r))
    return result


def benchmark(path, zone, pairs):
    """Keep one local year in memory. Finals are bucketed by publication year."""
    result = {}
    nan = float("nan")
    with path.open(newline="", encoding="utf-8") as src:
        reader = csv.reader(src)
        header = next(reader)
        links = {k.split("_")[0]:i for i,k in enumerate(header) if k.endswith("_prev_row")}
        current = [(i,k) for i,k in enumerate(header) if i>=3 and
                   not k.endswith(("_prev_row","_final"))]
        finals = {frame: [(i,k) for i,k in enumerate(header)
                  if k.startswith(frame+"_") and k.endswith("_final")] for frame in links}
        allowed = {k for i,k in current}
        if any(a not in allowed or b not in allowed for a,b in pairs):
            raise ValueError("Use exact preview column names for --correlate")
        previous = {}
        year = None
        for row in reader:
            bucket = datetime.fromtimestamp(int(row[0]),zone).year
            if bucket != year:
                if year is not None:
                    result[year] = summarize(columns,pairs)
                columns = defaultdict(lambda:array("d"))
                year = bucket
            for i,k in current:
                columns[k].append(float(row[i]) if row[i] else nan)
            for frame,i in links.items():
                if row[i] and row[i] != previous.get(frame):
                    for j,k in finals[frame]:
                        columns[k].append(float(row[j]) if row[j] else nan)
                previous[frame] = row[i]
        if year is not None:
            result[year] = summarize(columns,pairs)
    return dict(csv=path.name, years=result)
