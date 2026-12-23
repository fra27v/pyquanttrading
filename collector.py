"""Read-only M1 historical data collector for one IBKR contract via IB Gateway or TWS."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import tomllib
import threading
import time
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lib.instruments import CATALOG, Instrument, catalog, datasets, directory, load_catalog
UTC=timezone.utc
DAY=timedelta(days=1)
FEEDS=("TRADES","BID","ASK")
LEGACY_FIELDS=["root","month","exchange","sec_type","currency","conid","ts","time_utc",
        "trade_o","trade_h","trade_l","trade_c","volume","bid_o","bid_h","bid_l","bid_c",
        "ask_o","ask_h","ask_l","ask_c","flags"]
FIELDS = LEGACY_FIELDS[6:-1]


def epoch(day):
    return int(datetime(day.year,day.month,day.day,tzinfo=UTC).timestamp())


def iso(ts):
    return datetime.fromtimestamp(ts,UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def windows(first,final):
    """Inclusive input dates, exclusive upper bound internally."""
    end=final+DAY
    while first<end:
        right=min(first+7*DAY,end)
        if (end-right).days in (1,2):
            right=end
        yield first,right
        first=right


def insert(target,ts,values,lo,hi,kind):
    if ts%60:
        raise ValueError(f"Timestamp off minute boundary {ts}")
    if not lo<=ts<hi:
        return
    if len(values)!=(5 if kind=="TRADES" else 4):
        raise ValueError("Invalid field count")
    v=tuple(float(x) for x in values[:4])
    if not all(math.isfinite(x) and abs(x)<1e15 for x in v):
        raise ValueError(f"Invalid prices {ts}")
    if kind=="TRADES":
        vol=float(values[4]) if values[4] is not None else -1
        v+=(vol if math.isfinite(vol) and 0<=vol<1e18 else None,)
    if ts in target and target[ts]!=v:
        raise ValueError(f"Conflicting duplicate {iso(ts)} {kind}")
    target[ts]=v


def last(data,lo,hi):
    """Read IBKR arrays without inferring bid or ask from Last."""
    if data.get("source")!="Last" or data.get("chart_step")!=60:
        raise ValueError("Expected source=Last, chart_step=60")
    arrays=[data[k] for k in ("time","open","high","low","close","volume")]
    rows={}
    for stamp,*values in zip(*arrays,strict=True):
        dt=datetime.fromisoformat(stamp.replace("Z","+00:00"))
        if dt.tzinfo is None or dt.microsecond:
            raise ValueError(f"Invalid timestamp {stamp}")
        insert(rows,int(dt.timestamp()),values,lo,hi,"TRADES")
    return rows


def combine(i,feeds):
    for ts in sorted(set().union(*(s.keys() for s in feeds.values()))):
        r=dict(root=i.root,month=i.month,exchange=i.exchange,sec_type=i.sec_type,
               currency=i.currency,conid=i.conid,ts=ts,time_utc=iso(ts))
        flags=[]
        for kind,prefix in zip(FEEDS,("trade","bid","ask")):
            values=feeds.get(kind,{}).get(ts)
            if values is None:
                flags.append("missing_"+kind)
            else:
                o,h,l,c=values[:4]
                if not l<=min(o,c)<=max(o,c)<=h:
                    flags.append("ohlc_"+kind)
            for k,v in zip("ohlc",values[:4] if values else [None]*4):
                r[prefix+"_"+k]=v
            if kind=="TRADES":
                r["volume"]=values[4] if values else None
                if values and values[4] is None:
                    flags.append("missing_volume")
        for k,name in (("o","open"),("c","close")):
            b,a=r["bid_"+k],r["ask_"+k]
            if b is not None and a is not None and b>a:
                flags.append("cross_"+name)
        r["flags"]="|".join(flags)
        yield r


def write_json(path,d):
    tmp=path.with_suffix(".part")
    tmp.write_text(json.dumps(d,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    tmp.replace(path)


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def csv_file(folder, instrument, first, final):
    name = f"{instrument.id}_M1_{first}_{final}.csv"
    if "/" in name or "\\" in name or ":" in name:
        raise ValueError("Invalid instrument ID for filename")
    return folder / name


def export(out,i,first,final,source,kinds,blocks):
    target=csv_file(out, i, first, final)
    tmp=target.with_suffix(".csv.part")
    prev=None
    totals={k:0 for k in FEEDS}
    n=full=0
    gaps=[]
    flags={}
    lo,hi=epoch(first),epoch(final+DAY)
    with tmp.open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader()
        for block in blocks:
            for r in combine(i,block):
                ts=r["ts"]
                if not lo<=ts<hi or (prev is not None and ts<=prev):
                    raise ValueError("Duplicate, unordered or out-of-range minutes")
                if prev is None:
                    start=ts
                elif ts>prev+60:
                    gaps.append([iso(prev+60),iso(ts),(ts-prev)//60-1])
                prev=ts
                n+=1
                for kind in FEEDS:
                    totals[kind]+=int(ts in block.get(kind,{}))
                full+=int(not r["flags"])
                for flag in r["flags"].split("|"):
                    if flag:
                        flags[flag]=flags.get(flag,0)+1
                writer.writerow({key: r[key] for key in FIELDS})
    if not n:
        raise ValueError("No bars in range. Check calendar, contract and permissions")
    report=dict(schema=2,instrument=asdict(i),source=source,requested=list(kinds),
                from_utc=iso(lo),until_exclusive_utc=iso(hi),first=iso(start),last=iso(prev),
                rows=n,full_rows=full,counts=totals,flags=flags,
                leading_minutes=(start-lo)//60,trailing_minutes=(hi-prev)//60-1,
                internal_gap_minutes=sum(g[2] for g in gaps),gaps_start_end_exclusive_minutes=gaps,
                sha256=digest(tmp))
    tmp.replace(target)
    report["csv"] = target.name
    write_json(target.with_suffix(".report.json"),report)
    return report


def unpack(row, streams):
    ts = int(row["ts"])
    for kind, prefix in zip(FEEDS, ("trade", "bid", "ask")):
        values = [row[prefix + "_" + suffix] for suffix in "ohlc"]
        if not any(values):
            continue
        if kind == "TRADES":
            values.append(row["volume"] or None)
        insert(streams[kind], ts, values, ts, ts + 60, kind)


def check(path):
    if path.is_dir():
        candidates = list(path.glob("*_M1_*.report.json"))
        if (path/"report.json").exists():
            candidates.append(path/"report.json")
        if len(candidates) != 1:
            raise ValueError("Expected one completed dataset. Pass a specific CSV to verify.")
        report_path = candidates[0]
        csvpath = path/("m1.csv" if report_path.name == "report.json" else
                        report_path.name.removesuffix(".report.json") + ".csv")
    else:
        csvpath = path
        report_path = path.with_suffix(".report.json") if path.name != "m1.csv" else path.with_name("report.json")
    report=json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("csv", "m1.csv") != csvpath.name:
        raise ValueError("CSV name differs from report")
    if digest(csvpath)!=report["sha256"]:
        raise ValueError("CSV checksum differs from report")
    n=full=0
    prev=None
    with csvpath.open(encoding="utf-8",newline="") as f:
        reader=csv.DictReader(f)
        legacy = report["schema"] == 1
        if report["schema"] not in (1, 2) or reader.fieldnames != (LEGACY_FIELDS if legacy else FIELDS):
            raise ValueError("Invalid CSV schema")
        for row in reader:
            ts=int(row["ts"])
            if (ts%60 or (prev is not None and ts<=prev) or iso(ts)!=row["time_utc"]
                or (legacy and int(row["conid"])!=report["instrument"]["conid"])):
                raise ValueError(f"Inconsistent contract or timestamp {ts}")
            n+=1
            prev=ts
            if legacy:
                full += int(not row["flags"])
            else:
                full += int(all(row[k] for k in FIELDS)
                            and all(float(row[p+"_l"]) <= float(row[p+"_"+v]) <= float(row[p+"_h"])
                                    for p in ("trade","bid","ask") for v in ("o","c"))
                            and all(float(row["bid_"+v]) <= float(row["ask_"+v]) for v in ("o","c")))
    if n!=report["rows"] or full!=report["full_rows"]:
        raise ValueError("Row count mismatch")
    return report


def tws_factory():
    try:
        from ibapi.client import EClient
        from ibapi.wrapper import EWrapper
        from ibapi.contract import Contract
    except ImportError as exc:
        raise RuntimeError("Cannot load the official TWS API client. "
                           f"See README.md. {exc}") from exc

    class Historical(EWrapper, EClient):
        def __init__(self):
            EWrapper.__init__(self)
            EClient.__init__(self, self)
            self.api_ready = threading.Event()
            self.request_done = threading.Event()
            self.req = 100
            self.active = None
            self.fatal = None
            self.last_request = 0.0

        def nextValidId(self, orderId):
            self.api_ready.set()

        def halt(self, msg):
            self.fatal = msg
            self.api_ready.set()
            self.request_done.set()

        def connectionClosed(self):
            self.halt("IB Gateway/TWS connection closed")

        def error(self, reqId, *args, **kwargs):
            # Recent IBKR clients add errorTime before errorCode.
            if len(args) >= 3 and isinstance(args[1], int):
                code, msg = args[1:3]
            elif len(args) >= 2:
                code, msg = args[:2]
            else:
                code = kwargs.get("errorCode", -1)
                msg = kwargs.get("errorString", str(args))
            if code in (2104, 2106, 2107, 2108, 2158):
                return
            notice = f"IB {code} | {msg}"
            # IBKR may still deliver historical bars after a real-time entitlement notice.
            if code == 2188:
                print(f"Warning | {notice}", file=sys.stderr)
                return
            if code in (326, 502, 504, 1100, 1300) or (not self.api_ready.is_set() and code == 503):
                self.halt(notice)
            elif reqId == self.active and code not in (2174, 2176):
                self.issue = notice
                self.request_done.set()
            else:
                print(notice, file=sys.stderr)

        def historicalData(self, reqId, bar):
            if reqId != self.active or self.request_done.is_set():
                return
            try:
                v=(bar.open,bar.high,bar.low,bar.close)
                if self.feed=="TRADES":
                    v+=(bar.volume,)
                insert(self.received,int(bar.date),v,self.lo,self.hi,self.feed)
            except Exception as exc:
                self.issue = f"Invalid bar {exc}"
                self.request_done.set()

        def historicalDataEnd(self, reqId, start, end):
            if reqId == self.active:
                self.request_done.set()

        def start_local(self, port, client):
            self.connect("127.0.0.1", port, client)
            if self.fatal or not self.isConnected():
                raise RuntimeError(self.fatal or "IB Gateway/TWS unreachable")
            threading.Thread(target=self.run, name="tws-data", daemon=True).start()
            if not self.api_ready.wait(20) or self.fatal:
                raise RuntimeError(self.fatal or "IB Gateway/TWS handshake timed out")

        def fetch(self, f, start, end, feed):
            contract = Contract()
            contract.conId = f.conid
            contract.exchange = f.exchange
            contract.secType = f.sec_type
            contract.currency = f.currency
            contract.includeExpired = f.sec_type=="FUT"
            wait = 2.5 - (time.monotonic() - self.last_request)
            if wait > 0:
                time.sleep(wait)
            if self.fatal or not self.isConnected():
                raise RuntimeError(self.fatal or "IB Gateway/TWS disconnected")
            self.req += 1
            self.received = {}
            self.issue = None
            self.feed = feed
            self.lo, self.hi = epoch(start), epoch(end)
            self.request_done.clear()
            self.active = self.req
            self.last_request = time.monotonic()
            # Allow an extra day for session boundaries, then trim in UTC.
            duration = f"{(end - start).days + 1} D"
            until = end.strftime("%Y%m%d 00:00:00 UTC")
            try:
                self.reqHistoricalData(self.req, contract, until, duration, "1 min",
                                       feed, 0, 2, False, [])
                if not self.request_done.wait(120):
                    self.cancelHistoricalData(self.req)
                    raise TimeoutError("Historical data request exceeded 120 seconds")
                if self.fatal:
                    raise RuntimeError(self.fatal)
                if self.issue:
                    raise RuntimeError(self.issue)
                return self.received
            finally:
                self.active = None

    return Historical()


def ranges(items, start, end):
    """Yield disjoint slices and uncovered intervals in chronological order."""
    cursor = start
    for a, b, fp in sorted(items):
        if b <= cursor or a >= end:
            continue
        if cursor < a:
            yield cursor, a, None
        yield max(a, cursor), min(b, end), fp
        cursor = min(b, end)
        if cursor == end:
            return
    if cursor < end:
        yield cursor, end, None


def cached_ranges(cache, kind, start, end):
    items = []
    for fp in cache.glob(f"*_{kind}.json"):
        left, right, _ = fp.stem.split("_")
        items.append((date.fromisoformat(left), date.fromisoformat(right), fp))
    yield from ranges(items, start, end)


def completed_ranges(path, instrument, kinds, first, end):
    items = []
    for fp in [path/"report.json", *path.glob("*_M1_*.report.json")]:
        if not fp.exists():
            continue
        report = json.loads(fp.read_text(encoding="utf-8"))
        if (report["source"] != "IBKR TWS API" or report["instrument"] != asdict(instrument)
                or report["requested"] != list(kinds)):
            continue
        a = date.fromisoformat(report["from_utc"][:10])
        b = date.fromisoformat(report["until_exclusive_utc"][:10])
        name = "m1.csv" if fp.name == "report.json" else fp.name.removesuffix(".report.json") + ".csv"
        items.append((a, b, path/name))
    yield from ranges(items, first, end)


def read_slice(fp, start, end):
    check(fp)
    lo, hi = epoch(start), epoch(end)
    streams = {kind: {} for kind in FEEDS}
    with fp.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            ts = int(row["ts"])
            if ts >= hi:
                break
            if ts >= lo:
                unpack(row, streams)
                if any(len(v)>=10000 for v in streams.values()):
                    yield streams
                    streams = {kind: {} for kind in FEEDS}
    yield streams


def clean_blocks(cache, kinds, first, end):
    if not cache.is_dir() or cache.is_symlink():
        return
    for kind in kinds:
        for fp in cache.glob(f"*_{kind}.json"):
            try:
                left, right, _ = fp.stem.split("_")
                a, b = date.fromisoformat(left), date.fromisoformat(right)
            except ValueError:
                continue
            if first <= a < b <= end and fp.name == f"{a}_{b}_{kind}.json" and fp.is_file():
                fp.unlink()
    if not any(cache.iterdir()):
        cache.rmdir()


def download(path,i,first,final,kinds,acquire):
    path.mkdir(parents=True,exist_ok=True)
    spec=dict(instrument=asdict(i),start=str(first),end=str(final),feeds=list(kinds),
              source="TWS",bar="1 min",useRTH=0,version=1)
    target = csv_file(path, i, first, final)
    job=path/"job.json"
    if job.exists():
        original = json.loads(job.read_text(encoding="utf-8"))
        if dict(original, start=str(first), end=str(final)) != spec:
            raise ValueError("Choose a separate folder for a different contract or feed selection")
    elif any(p.name != "imports" or not p.is_dir() for p in path.iterdir()):
        raise ValueError("Choose a new output directory")
    write_json(job,spec)
    cache=path/("blocchi" if (path/"blocchi").exists() else "blocks")
    if target.with_suffix(".report.json").exists():
        report = check(target)
        if report["instrument"] != asdict(i) or report["requested"] != list(kinds):
            raise ValueError("Existing report does not match request")
        clean_blocks(cache,kinds,first,final+DAY)
        return report

    def missing(first, final):
        for a,b in windows(first,final):
            streams={}
            for kind in kinds:
                rows={}
                for start, end, fp in cached_ranges(cache, kind, a, b):
                    if fp is None:
                        print(f"{i.id} {start} -> {end} exclusive | {kind}", flush=True)
                        stream=acquire(start,end,kind)
                        if not stream:
                            raise RuntimeError(f"No {kind} bars for {start} - {end} exclusive. Check calendar and permissions")
                        fp=cache/f"{start}_{end}_{kind}.json"
                        cache.mkdir(exist_ok=True)
                        write_json(fp,sorted(stream.items()))
                    records=json.loads(fp.read_text(encoding="utf-8"))
                    if not records:
                        raise ValueError(f"Empty block {fp}")
                    for ts,v in records:
                        insert(rows,ts,v,epoch(start),epoch(end),kind)
                streams[kind]=rows
            yield streams

    def blocks():
        for start, end, fp in completed_ranges(path,i,kinds,first,final+DAY):
            if fp is None:
                yield from missing(start,end-DAY)
            else:
                yield from read_slice(fp,start,end)

    report = export(path,i,first,final,"IBKR TWS API",kinds,blocks())
    check(target)
    clean_blocks(cache,kinds,first,final+DAY)
    return report


def run_tws(args,i,feeds):
    api=None
    def acquire(a,b,kind):
        nonlocal api
        if api is None:
            api=tws_factory()
            try:
                api.start_local(args.port, args.client)
            except (OSError, RuntimeError) as exc:
                raise RuntimeError(
                    f"Connection to 127.0.0.1:{args.port} (client {args.client}) "
                    f"failed. Check session, socket port and client ID. {exc}"
                ) from exc
        for attempt in range(3):
            try:
                return api.fetch(i,a,b,kind)
            except (TimeoutError,RuntimeError) as exc:
                if api.fatal or attempt==2 or not (isinstance(exc,TimeoutError) or "pacing" in str(exc).lower()):
                    raise
                time.sleep((20,60)[attempt])
    try:
        return download(args.out,i,args.start,args.end,feeds,acquire)
    finally:
        if api is not None:
            api.disconnect()


CONFIG = Path(__file__).resolve().parent / "config" / "config.toml"


def download_settings():
    settings = {}
    required = {"port", "client", "feeds"}
    local = CONFIG.with_name("config.local.toml")
    if CONFIG.parent.name == "config" and not local.exists():
        local = CONFIG.parent.parent / "config.local.toml"
    for path in (CONFIG, local):
        if path != CONFIG and not path.exists():
            continue
        try:
            with path.open("rb") as stream:
                values = tomllib.load(stream)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        unknown = values.keys() - required
        if unknown:
            raise ValueError(f"{path.name}: unknown settings {sorted(unknown)}")
        if path == CONFIG and required - values.keys():
            raise ValueError(f"{path.name}: missing settings {sorted(required - values.keys())}")
        for key in ("port", "client"):
            if key in values and type(values[key]) is not int:
                raise ValueError(f"{path.name}: {key} must be an integer")
        if "feeds" in values and not isinstance(values["feeds"], str):
            raise ValueError(f"{path.name}: feeds must be a comma-separated string")
        settings.update(values)
    return settings


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action",required=True)
    for name in ("download","import"):
        p=sub.add_parser(name)
        p.add_argument("id",help="Instrument ID from catalog")
        p.add_argument("--catalog",type=Path,default=CATALOG)
        p.add_argument("--start",type=date.fromisoformat,required=True,help="First UTC date YYYY-MM-DD")
        p.add_argument("--end",type=date.fromisoformat,required=True,help="Last completed UTC date, inclusive")
        p.add_argument("--out",type=Path,help="Override the catalog directory")
        if name=="download":
            p.add_argument("--port", type=int, default=argparse.SUPPRESS,
                           help="Local socket port for IB Gateway (paper 4002, live 4001)")
            p.add_argument("--client", type=int, default=argparse.SUPPRESS, help="Unused IBKR client ID")
            p.add_argument("--feeds",default=argparse.SUPPRESS,help="Comma-separated feed names")
        else:
            p.add_argument("--json",type=Path,required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("out",type=Path,help="Catalog ID, CSV or directory")
    verify.add_argument("--catalog", type=Path, default=CATALOG)
    verify.add_argument("--year", type=int, help="Filter by start year in the filename")
    # Accept earlier command lines while keeping help in English.
    argv = sys.argv[1:]
    if argv:
        argv[0] = {"scarica": "download", "importa": "import", "verifica": "verify"}.get(argv[0], argv[0])
    legacy = {"--catalogo": "--catalog", "--dal": "--start", "--al": "--end",
              "--porta": "--port", "--flussi": "--feeds"}
    for index, value in enumerate(argv):
        key, sep, rest = value.partition("=")
        if key in legacy:
            argv[index] = legacy[key] + sep + rest
    args=parser.parse_args(argv)
    if args.action=="verify":
        instruments, folders = load_catalog(args.catalog)
        key = str(args.out)
        if key in instruments or args.year is not None:
            for file in datasets(args.out, instruments, folders, args.year):
                report = check(file)
                if key in instruments and report["instrument"] != asdict(instruments[key]):
                    raise ValueError(f"Catalog mismatch for {file}")
                show(report, file)
            return 0
        r=check(args.out)
    else:
        if not args.start<=args.end<datetime.now(UTC).date():
            raise ValueError("Use ordered dates and completed UTC days")
        instruments, folders = load_catalog(args.catalog)
        i=instruments.get(args.id)
        if i is None:
            raise ValueError(f"Instrument missing from {args.catalog}")
        if args.out is None:
            args.out = directory(folders, i.id)
            if args.action == "import":
                args.out = args.out / "imports" / f"{args.start}_{args.end}"
        if args.action=="download":
            args = argparse.Namespace(**(download_settings() | vars(args)))
            if not 1 <= args.port <= 65535 or args.client < 0:
                raise ValueError("Expected port 1-65535 and a non-negative client ID")
            feeds=tuple(k.strip().upper() for k in args.feeds.split(","))
            if len(set(feeds))!=len(feeds) or not set(feeds)<=set(FEEDS):
                raise ValueError("Use TRADES, BID, ASK without duplicates")
            r=run_tws(args,i,feeds)
        else:
            packet=json.loads(args.json.read_text(encoding="utf-8"))
            if packet["instrument"]!=asdict(i):
                raise ValueError("JSON contract differs from catalog")
            trades=last(packet["data"],epoch(args.start),epoch(args.end+DAY))
            if not trades:
                raise ValueError("No bars in range")
            args.out.mkdir(parents=True,exist_ok=False)
            r=export(args.out,i,args.start,args.end,"IBKR connector Last",["TRADES"],[{"TRADES":trades}])
    show(r, args.out)
    return 0


def show(r, out):
    print(f"{r['instrument']['id']} | {r['first']} - {r['last']} | {r['rows']} M1 bars")
    print("Received feeds",r["counts"],"| internal missing minutes",r["internal_gap_minutes"])
    print("Unflagged rows with all feeds and volume",r["full_rows"])
    if r["full_rows"]<r["rows"] or r["internal_gap_minutes"]:
        print("WARNING | check coverage",r["flags"])
    print("CSV", (out if out.is_dir() else out.parent) / r.get("csv", "m1.csv"))
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,TypeError,KeyError,RuntimeError,OSError) as exc:
        sys.exit(f"Error | {exc}")
