"""Offline collector tests."""
import io
from contextlib import redirect_stdout, redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest
from datetime import date
from pathlib import Path
import collector as c

DAY=date(2026,12,18)
LO=c.epoch(DAY)
CAT=c.catalog(c.CATALOG)
A=CAT["MNQ_202703"]
B=CAT["MGC_202702"]
T=(100.,103.,98.,101.,37)
BID=(99.,102.,97.,100.)
ASK=(101.,104.,99.,102.)


class Tests(unittest.TestCase):
    def test_third_instrument(self):
        item=c.Instrument("XYZ","XYZ",1234,"SMART","STK","EUR","")
        for instr in (A,B,item):
            rows=list(c.combine(instr,{"TRADES":{LO:T},"BID":{LO:BID},"ASK":{LO:ASK}}))
            self.assertEqual(len(rows),1)
            r=rows[0]
            self.assertEqual((r["conid"],r["time_utc"],r["volume"],r["bid_c"],r["ask_c"],r["flags"]),
                             (instr.conid,"2026-12-18T00:00:00Z",37,100,102,""))

    def test_merge_without_fill(self):
        rows=list(c.combine(A,{"BID":{LO:BID},"ASK":{LO+60:ASK},"TRADES":{LO:T}}))
        self.assertEqual(len(rows),2)
        self.assertIsNone(rows[0]["ask_c"])
        self.assertIsNone(rows[1]["trade_o"])
        self.assertIsNone(rows[1]["volume"])
        self.assertIn("missing_BID",rows[1]["flags"])

    def test_duplicates_and_bounds(self):
        stream={}
        for ts in (LO-60,LO,LO,LO+60):
            c.insert(stream,ts,T,LO,LO+60,"TRADES")
        self.assertEqual(stream,{LO:T})
        with self.assertRaises(ValueError):
            c.insert(stream,LO,T[:4]+(40,),LO,LO+60,"TRADES")
        with self.assertRaises(ValueError):
            c.insert(stream,LO+1,T,LO,LO+60,"TRADES")

    def test_volume_and_ohlc(self):
        x={}
        c.insert(x,LO,(1,1,1,2,-1),LO,LO+60,"TRADES")
        row=next(c.combine(A,{"TRADES":x}))
        self.assertIsNone(row["volume"])
        self.assertIn("ohlc_TRADES",row["flags"])
        self.assertIn("missing_volume",row["flags"])
        c.insert(x,LO+60,T[:4]+(0,),LO,LO+120,"TRADES")
        self.assertEqual(x[LO+60][-1],0)

    def test_crossed_quotes(self):
        row=next(c.combine(A,{"BID":{LO:ASK},"ASK":{LO:BID},"TRADES":{LO:T}}))
        self.assertIn("cross_open",row["flags"])
        self.assertIn("cross_close",row["flags"])

    def test_last_schema(self):
        d=dict(source="Last",chart_step=60,time=[c.iso(LO)],open=[100],high=[103],low=[98],close=[101],volume=[37])
        self.assertEqual(c.last(d,LO,LO+60),{LO:T})
        for bad in ({"source":"MidPoint"},{"chart_step":300},{"open":[]},{"time":["2026-12-18T00:00:00"]}):
            with self.assertRaises(ValueError):
                c.last(dict(d,**bad),LO,LO+60)

    def test_windows(self):
        spans=list(c.windows(DAY,date(2027,1,2)))
        self.assertEqual(sum((b-a).days for a,b in spans),16)
        self.assertTrue(all(b==y for (a,b),(y,z) in zip(spans,spans[1:])))

    def test_report_gap(self):
        with tempfile.TemporaryDirectory() as folder:
            out=Path(folder)
            d={"TRADES":{LO:T,LO+120:T}}
            r=c.export(out,A,DAY,DAY,"test",["TRADES"],[d])
            self.assertEqual((r["rows"],r["full_rows"],r["internal_gap_minutes"]),(2,0,1))
            self.assertEqual(c.check(out)["rows"],2)
            csvpath=out/r["csv"]
            csvpath.write_bytes(csvpath.read_bytes()+b" ")
            with self.assertRaises(ValueError):
                c.check(out)

    def test_period_reuse(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            calls = []
            def fetch(a,b,kind):
                calls.append((a,b))
                return {c.epoch(a + n*c.DAY): T for n in range((b-a).days)}
            def run(first,last):
                return c.download(out,A,DAY+first*c.DAY,DAY+last*c.DAY,["TRADES"],fetch)
            initial = run(0,3)
            self.assertEqual(initial["csv"], "MNQ_202703_M1_2026-12-18_2026-12-21.csv")
            original = (out/initial["csv"]).read_bytes()
            self.assertEqual(original.splitlines()[0].decode(),
                             "ts,time_utc,trade_o,trade_h,trade_l,trade_c,volume,bid_o,bid_h,bid_l,bid_c,ask_o,ask_h,ask_l,ask_c")
            self.assertFalse((out/"blocks").exists())
            self.assertEqual(run(1,2)["rows"], 2)
            self.assertEqual(run(2,5)["rows"], 4)
            self.assertEqual(run(2,5)["rows"], 4)
            self.assertEqual(calls, [(DAY,DAY+4*c.DAY),(DAY+4*c.DAY,DAY+6*c.DAY)])
            self.assertEqual(c.check(out/initial["csv"]), initial)
            self.assertEqual((out/initial["csv"]).read_bytes(), original)
            job = c.json.loads((out/"job.json").read_text())
            self.assertEqual((job["start"],job["end"]), ("2026-12-20","2026-12-23"))
            self.assertFalse(list(out.glob("*.job.json")))
            self.assertFalse((out/"blocks").exists())
            with self.assertRaisesRegex(ValueError, "specific CSV"):
                c.check(out)

    def test_append_and_reuse_all_feeds(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            def fetch(a,b,kind):
                return {c.epoch(a): dict(TRADES=T,BID=BID,ASK=ASK)[kind]}
            for day in (DAY, DAY+c.DAY):
                c.download(out,A,day,day,c.FEEDS,fetch)
            result=c.download(out,A,DAY,DAY+c.DAY,c.FEEDS,self.fail)
            self.assertEqual(result["full_rows"],2)
            self.assertEqual(result["counts"],dict.fromkeys(c.FEEDS,2))
            self.assertEqual(len(list(out.glob("*.csv"))),3)
            self.assertFalse((out/"blocks").exists())

    def test_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"d"
            calls=[]
            def acquire(a,b,feed):
                calls.append(feed)
                if feed=="ASK" and len(calls)==3:
                    raise RuntimeError("simulated failure")
                return {LO:dict(TRADES=T,BID=BID,ASK=ASK)[feed]}
            with self.assertRaises(RuntimeError):
                c.download(path,A,DAY,DAY,c.FEEDS,acquire)
            self.assertFalse(list(path.glob("*.report.json")))
            self.assertEqual(len(list((path/"blocks").glob("*.json"))), 2)
            r=c.download(path,A,DAY,DAY,c.FEEDS,acquire)
            self.assertEqual(calls,["TRADES","BID","ASK","ASK"])
            self.assertEqual(r["full_rows"],1)
            self.assertFalse((path/"blocks").exists())
            with self.assertRaises(ValueError):
                c.download(path,B,DAY,DAY,c.FEEDS,acquire)

    def test_mock_tws(self):
        calls=[]
        class Client:
            def __init__(self, wrapper):
                self.wrapper=wrapper

            def isConnected(self):
                return True

            def reqHistoricalData(self,req,contract,end,duration,bar,feed,rth,fmt,live,options):
                calls.append((contract.conId,contract.exchange,contract.secType,contract.currency,
                              contract.includeExpired,bar,feed,rth,fmt,live))
                self.wrapper.error(req,1780000000,2188,"real-time subscription required","")
                if contract.conId==999:
                    self.wrapper.error(req,1780000000,162,"no permissions","")
                    return
                for stamp in [LO-60,LO,LO+86400]:
                    self.wrapper.historicalData(req,SimpleNamespace(date=str(stamp),open=10,
                                               high=11,low=8,close=9,volume=100))
                self.wrapper.historicalDataEnd(req,"","")

        mock={"ibapi":SimpleNamespace(),"ibapi.client":SimpleNamespace(EClient=Client),
              "ibapi.wrapper":SimpleNamespace(EWrapper=type("Wrapper",(),{})),
              "ibapi.contract":SimpleNamespace(Contract=SimpleNamespace)}
        with patch.dict("sys.modules",mock),patch.object(c.time,"sleep"):
            warnings = self.enterContext(redirect_stderr(io.StringIO()))
            ib=c.tws_factory()
            for item in (A,B,c.Instrument("XYZ","XYZ",123,"SMART","STK","EUR","")):
                for kind in c.FEEDS:
                    bars=ib.fetch(item,DAY,DAY+c.DAY,kind)
                    self.assertEqual(list(bars),[LO])
                    self.assertEqual(bars[LO],(10,11,8,9,100) if kind=="TRADES" else (10,11,8,9))
                    self.assertEqual(calls[-1],(item.conid,item.exchange,item.sec_type,item.currency,
                                     item.sec_type=="FUT","1 min",kind,0,2,False))
            self.assertIn("Warning | IB 2188", warnings.getvalue())
            with self.assertRaisesRegex(RuntimeError,"162"):
                ib.fetch(c.Instrument("X","X",999,"SMART","STK","USD",""),DAY,DAY+c.DAY,"TRADES")

    def test_local_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.toml"
            config.write_bytes(c.CONFIG.read_bytes())
            local = config.with_name("config.local.toml")
            with patch.object(c, "CONFIG", config):
                defaults = c.download_settings()
                self.assertEqual(defaults, dict(port=4001, client=71, feeds="TRADES,BID,ASK"))
                local.write_bytes(Path(__file__).resolve().parents[1].joinpath("config", "config.local.example.toml").read_bytes())
                self.assertEqual(c.download_settings(), defaults | {"port": 4002})
                local.write_text("prot = 4002")
                with self.assertRaisesRegex(ValueError, "prot"):
                    c.download_settings()

    def test_legacy_local_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config" / "config.toml"
            config.parent.mkdir()
            config.write_bytes(c.CONFIG.read_bytes())
            (root / "config.local.toml").write_text("port = 4002")
            with patch.object(c, "CONFIG", config):
                self.assertEqual(c.download_settings()["port"], 4002)
                config.with_name("config.local.toml").write_text("client = 80")
                self.assertEqual(c.download_settings(), dict(port=4001, client=80, feeds="TRADES,BID,ASK"))

    def test_gateway_cli(self):
        for port, extra in [(4001, []), (4002, []), (4003, ["--port", "4003"])]:
            with self.subTest(port=port), tempfile.TemporaryDirectory() as folder:
                config = Path(folder) / "config.toml"
                config.write_bytes(c.CONFIG.read_bytes())
                if port != 4001:
                    config.with_name("config.local.toml").write_text("port = 4002")
                out = Path(folder) / "data"
                argv = ["collector.py", "download", A.id, "--start", str(DAY),
                        "--end", str(DAY), "--out", str(out), *extra]
                with patch.object(c.sys, "argv", argv), patch.object(c, "tws_factory") as factory:
                    api = factory.return_value
                    api.fetch.side_effect = [{LO: T}, {LO: BID}, {LO: ASK}]
                    with patch.object(c, "CONFIG", config), redirect_stdout(io.StringIO()):
                        self.assertEqual(c.main(), 0)
                    api.start_local.assert_called_once_with(port, 71)
                    self.assertEqual([x.args[-1] for x in api.fetch.call_args_list], list(c.FEEDS))
                    api.disconnect.assert_called_once()
                    self.assertEqual(c.check(out)["full_rows"], 1)

    def test_no_data(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                c.export(Path(folder),A,DAY,DAY,"test",["TRADES"],[{"TRADES":{}}])

if __name__=="__main__":
    unittest.main()
