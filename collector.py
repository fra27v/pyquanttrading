"""Collector storico M1 con IB Gateway o TWS per singolo conId IBKR. Solo lettura, nessun ordine."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

CATALOG=Path(__file__).with_name("strumenti.csv")
UTC=timezone.utc
DAY=timedelta(days=1)
FEEDS=("TRADES","BID","ASK")
FIELDS=["root","month","exchange","sec_type","currency","conid","ts","time_utc",
        "trade_o","trade_h","trade_l","trade_c","volume","bid_o","bid_h","bid_l","bid_c",
        "ask_o","ask_h","ask_l","ask_c","flags"]


@dataclass(frozen=True)
class Instrument:
    id:str
    root:str
    conid:int
    exchange:str
    sec_type:str
    currency:str
    month:str


def catalog(path):
    out={}
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        for record in csv.DictReader(f):
            record["conid"]=int(record["conid"])
            i=Instrument(**record)
            if (not all((i.id,i.root,i.exchange,i.sec_type,i.currency)) or i.conid<=0
                or i.id in out or i.sec_type=="CONTFUT"):
                raise ValueError(f"Identificatore o contratto non valido {i.id}")
            out[i.id]=i
    return out


def epoch(day):
    return int(datetime(day.year,day.month,day.day,tzinfo=UTC).timestamp())


def iso(ts):
    return datetime.fromtimestamp(ts,UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def windows(first,final):
    """Date utente incluse. Confine interno destro escluso."""
    end=final+DAY
    while first<end:
        right=min(first+7*DAY,end)
        if (end-right).days in (1,2):
            right=end
        yield first,right
        first=right


def insert(target,ts,values,lo,hi,kind):
    if ts%60:
        raise ValueError(f"Fuori minuto {ts}")
    if not lo<=ts<hi:
        return
    if len(values)!=(5 if kind=="TRADES" else 4):
        raise ValueError("Numero campi non valido")
    v=tuple(float(x) for x in values[:4])
    if not all(math.isfinite(x) and abs(x)<1e15 for x in v):
        raise ValueError(f"Prezzi non validi {ts}")
    if kind=="TRADES":
        vol=float(values[4]) if values[4] is not None else -1
        v+=(vol if math.isfinite(vol) and 0<=vol<1e18 else None,)
    if ts in target and target[ts]!=v:
        raise ValueError(f"Duplicato discordante {iso(ts)} {kind}")
    target[ts]=v


def last(data,lo,hi):
    """Vettori del connettore IBKR. Nessuna inferenza di bid/ask da Last."""
    if data.get("source")!="Last" or data.get("chart_step")!=60:
        raise ValueError("Si richiede source=Last, chart_step=60")
    arrays=[data[k] for k in ("time","open","high","low","close","volume")]
    rows={}
    for stamp,*values in zip(*arrays,strict=True):
        dt=datetime.fromisoformat(stamp.replace("Z","+00:00"))
        if dt.tzinfo is None or dt.microsecond:
            raise ValueError(f"Timestamp non valido {stamp}")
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


def export(out,i,first,final,source,kinds,blocks):
    tmp=out/"m1.csv.part"
    target=out/"m1.csv"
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
                    raise ValueError("Minuti duplicati, disordinati o fuori finestra")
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
                writer.writerow(r)
    if not n:
        raise ValueError("Nessuna barra nel periodo. Controllare calendario, contratto e permessi")
    report=dict(schema=1,instrument=asdict(i),source=source,requested=list(kinds),
                from_utc=iso(lo),until_exclusive_utc=iso(hi),first=iso(start),last=iso(prev),
                rows=n,full_rows=full,counts=totals,flags=flags,
                leading_minutes=(start-lo)//60,trailing_minutes=(hi-prev)//60-1,
                internal_gap_minutes=sum(g[2] for g in gaps),gaps_start_end_exclusive_minutes=gaps,
                sha256=digest(tmp))
    tmp.replace(target)
    write_json(out/"report.json",report)
    return report


def check(path):
    report=json.loads((path/"report.json").read_text(encoding="utf-8"))
    csvpath=path/"m1.csv"
    if digest(csvpath)!=report["sha256"]:
        raise ValueError("CSV diverso dal rapporto")
    n=full=0
    prev=None
    with csvpath.open(encoding="utf-8",newline="") as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=FIELDS:
            raise ValueError("Schema CSV non valido")
        for row in reader:
            ts=int(row["ts"])
            if (ts%60 or (prev is not None and ts<=prev) or iso(ts)!=row["time_utc"]
                or int(row["conid"])!=report["instrument"]["conid"]):
                raise ValueError(f"Identità o timestamp incoerente {ts}")
            n+=1
            prev=ts
            full+=int(not row["flags"])
    if n!=report["rows"] or full!=report["full_rows"]:
        raise ValueError("Conteggio incoerente")
    return report


def tws_factory():
    try:
        from ibapi.client import EClient
        from ibapi.wrapper import EWrapper
        from ibapi.contract import Contract
    except ImportError as exc:
        raise RuntimeError("Serve ibapi dal pacchetto ufficiale TWS API. "
                           "Vedere README.md.") from exc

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
            self.halt("Connessione a IB Gateway/TWS chiusa")

        def error(self, reqId, *args, **kwargs):
            # IB ha aggiunto errorTime prima di errorCode nelle versioni recenti.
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
                self.issue = f"Errore nella barra {exc}"
                self.request_done.set()

        def historicalDataEnd(self, reqId, start, end):
            if reqId == self.active:
                self.request_done.set()

        def start_local(self, port, client):
            self.connect("127.0.0.1", port, client)
            if self.fatal or not self.isConnected():
                raise RuntimeError(self.fatal or "IB Gateway/TWS non raggiungibile")
            threading.Thread(target=self.run, name="tws-data", daemon=True).start()
            if not self.api_ready.wait(20) or self.fatal:
                raise RuntimeError(self.fatal or "IB Gateway/TWS non ha completato la connessione")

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
                raise RuntimeError(self.fatal or "IB Gateway/TWS non connesso")
            self.req += 1
            self.received = {}
            self.issue = None
            self.feed = feed
            self.lo, self.hi = epoch(start), epoch(end)
            self.request_done.clear()
            self.active = self.req
            self.last_request = time.monotonic()
            # Un giorno di margine per i confini di sessione. Taglio successivo in UTC.
            duration = f"{(end - start).days + 1} D"
            until = end.strftime("%Y%m%d 00:00:00 UTC")
            try:
                self.reqHistoricalData(self.req, contract, until, duration, "1 min",
                                       feed, 0, 2, False, [])
                if not self.request_done.wait(120):
                    self.cancelHistoricalData(self.req)
                    raise TimeoutError("Attesa per il server storico oltre 120 secondi")
                if self.fatal:
                    raise RuntimeError(self.fatal)
                if self.issue:
                    raise RuntimeError(self.issue)
                return self.received
            finally:
                self.active = None

    return Historical()


def download(path,i,first,final,kinds,acquire):
    path.mkdir(parents=True,exist_ok=True)
    spec=dict(instrument=asdict(i),start=str(first),end=str(final),feeds=list(kinds),
              source="TWS",bar="1 min",useRTH=0,version=1)
    job=path/"job.json"
    if job.exists():
        if json.loads(job.read_text(encoding="utf-8"))!=spec:
            raise ValueError("Cartella usata per un'altra richiesta. Scegliere una cartella nuova")
    elif any(path.iterdir()):
        raise ValueError("Usare una nuova cartella di destinazione")
    else:
        write_json(job,spec)
    if (path/"report.json").exists():
        return check(path)
    cache=path/"blocchi"
    cache.mkdir(exist_ok=True)

    def blocks():
        for a,b in windows(first,final):
            streams={}
            for kind in kinds:
                fp=cache/f"{a}_{b}_{kind}.json"
                if not fp.exists():
                    print(f"{i.id} {a} -> {b} escluso | {kind}", flush=True)
                    stream=acquire(a,b,kind)
                    if not stream:
                        raise RuntimeError(f"Nessuna barra {kind} per {a} - {b} escluso. Controllare calendario e permessi")
                    write_json(fp,sorted(stream.items()))
                rows={}
                for ts,v in json.loads(fp.read_text(encoding="utf-8")):
                    insert(rows,ts,v,epoch(a),epoch(b),kind)
                if not rows:
                    raise ValueError(f"Blocco vuoto {fp}")
                streams[kind]=rows
            yield streams
    return export(path,i,first,final,"IBKR TWS API",kinds,blocks())


def run_tws(args,i,feeds):
    api=None
    def acquire(a,b,kind):
        nonlocal api
        if api is None:
            api=tws_factory()
            try:
                api.start_local(args.porta, args.client)
            except (OSError, RuntimeError) as exc:
                raise RuntimeError(
                    f"Connessione a 127.0.0.1:{args.porta} (client {args.client}) "
                    f"fallita. Controllare sessione, porta socket e client ID. {exc}"
                ) from exc
        for attempt in range(3):
            try:
                return api.fetch(i,a,b,kind)
            except (TimeoutError,RuntimeError) as exc:
                if api.fatal or attempt==2 or not (isinstance(exc,TimeoutError) or "pacing" in str(exc).lower()):
                    raise
                time.sleep((20,60)[attempt])
    try:
        return download(args.out,i,args.dal,args.al,feeds,acquire)
    finally:
        if api is not None:
            api.disconnect()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action",required=True)
    for name in ("scarica","importa"):
        p=sub.add_parser(name)
        p.add_argument("id",help="Chiave nel catalogo")
        p.add_argument("--catalogo",type=Path,default=CATALOG)
        p.add_argument("--dal",type=date.fromisoformat,required=True,help="Prima data UTC AAAA-MM-GG")
        p.add_argument("--al",type=date.fromisoformat,required=True,help="Ultima data UTC inclusa, già terminata")
        p.add_argument("--out",type=Path,required=True)
        if name=="scarica":
            p.add_argument("--porta", type=int, default=4002,
                           help="Porta socket locale di IB Gateway (paper 4002, live 4001)")
            p.add_argument("--client", type=int, default=71, help="Client ID IBKR libero (default 71)")
            p.add_argument("--flussi",default="TRADES,BID,ASK",help="Elenco separato da virgole")
        else:
            p.add_argument("--json",type=Path,required=True)
    sub.add_parser("verifica").add_argument("out",type=Path)
    args=parser.parse_args()
    if args.action=="verifica":
        r=check(args.out)
    else:
        if not args.dal<=args.al<datetime.now(UTC).date():
            raise ValueError("Usare date ordinate e giornate UTC già terminate")
        i=catalog(args.catalogo).get(args.id)
        if i is None:
            raise ValueError(f"Strumento assente da {args.catalogo}")
        if args.action=="scarica":
            feeds=tuple(k.strip().upper() for k in args.flussi.split(","))
            if len(set(feeds))!=len(feeds) or not set(feeds)<=set(FEEDS):
                raise ValueError("Usare TRADES, BID, ASK senza duplicati")
            r=run_tws(args,i,feeds)
        else:
            packet=json.loads(args.json.read_text(encoding="utf-8"))
            if packet["instrument"]!=asdict(i):
                raise ValueError("Contratto del JSON diverso dal catalogo")
            trades=last(packet["data"],epoch(args.dal),epoch(args.al+DAY))
            if not trades:
                raise ValueError("Nessuna barra nel periodo")
            args.out.mkdir(parents=True,exist_ok=False)
            r=export(args.out,i,args.dal,args.al,"IBKR connettore Last",["TRADES"],[{"TRADES":trades}])
    print(f"{r['instrument']['id']} | {r['first']} - {r['last']} | {r['rows']} barre M1")
    print("Flussi ricevuti",r["counts"],"| minuti interni assenti",r["internal_gap_minutes"])
    print("Righe con tre flussi e volume senza segnalazioni",r["full_rows"])
    if r["full_rows"]<r["rows"] or r["internal_gap_minutes"]:
        print("ATTENZIONE | copertura da verificare",r["flags"])
    print("CSV e rapporto in",args.out)
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,TypeError,KeyError,RuntimeError,OSError) as exc:
        sys.exit(f"Errore | {exc}")
