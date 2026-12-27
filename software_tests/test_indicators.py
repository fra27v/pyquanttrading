"""Independent formula checks and offline CSV integration tests."""
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import collector
import indicators
import timeframes
from lib import instruments
from lib.indicators import Frame, Indicator, lookup, lookup_at, normalized
from lib.sessions import schedule_for
from lib.settings import load_settings

ZONE = ZoneInfo("Europe/Rome")
SESSION = schedule_for("XNAS", (540,1050), ZONE)


def reference(values,n):
    if len(values) < n:
        return [None]*3
    ema = sum(values[:n])/n
    for p in values[n:]:
        ema = (2*p + (n-1)*ema)/(n+1)
    rsi = None
    if len(values) > n:
        changes = [b-a for a,b in zip(values,values[1:])]
        gain = sum(max(x,0) for x in changes[:n])/n
        loss = sum(max(-x,0) for x in changes[:n])/n
        for x in changes[n:]:
            gain = (gain*(n-1)+max(x,0))/n
            loss = (loss*(n-1)+max(-x,0))/n
        rsi = 100-100/(1+gain/loss) if loss else (100 if gain else 50)
    return [sum(values[-n:])/n,ema,rsi]


class IndicatorTests(unittest.TestCase):
    def test_every_snapshot_against_full_history(self):
        frame = Frame("H1", [("sma",3),("ema",3),("rsi",3)], SESSION, rms_window=None)
        origin = SESSION.opening(date(2025,2,3))
        history = []
        for hour, price in enumerate([8,12,10,9,14,11,15,12]):
            start = origin+3600*hour
            for i in range(60):
                current = price+(59-i)/10
                opening = current + 0.3
                row = dict(ts=start+60*i, bid_o=opening, H1_elapsed=i+1,
                           H1_start_ts=start,H1_end_ts=start+3600,H1_bid_c=current,
                           H1_bid_n=i+1,H1_expected=60)
                link,*values = frame.step(row,60*hour+i)
                self.assertEqual(link,60*hour-1 if hour else None)
                expected = reference(history+[opening],3)
                for actual, raw, kind in zip(values[:3],expected,("sma","ema","rsi")):
                    self.assertAlmostEqual(actual, normalized(kind,raw,opening))
                if hour and not i:
                    for actual,raw,kind in zip(values[3:],reference(history,3),("sma","ema","rsi")):
                        self.assertAlmostEqual(actual,normalized(kind,raw,history[-1]))
                else:
                    self.assertEqual(values[3:],[None]*3)
            history.append(price)

    def test_normalization(self):
        for kind in ("ema","sma"):
            for price, expected in ((99,.25),(100,.5),(101,.75)):
                self.assertAlmostEqual(normalized(kind,100,price),expected)
                self.assertAlmostEqual(normalized(kind,200,2*price),expected)
        for value in (0,30,50,70,100):
            self.assertEqual(normalized("rsi",value,91),value/100)

    def test_current_close_cannot_change_open_preview(self):
        def replay(close, count, opening):
            state = Frame("M5",[("sma",2),("ema",2),("rsi",2)],SESSION, rms_window=None)
            rows = []
            for i in range(4):
                row = dict(ts=i*300+240, bid_o=opening if i==2 else 104,
                           M5_elapsed=5, M5_start_ts=i*300,M5_end_ts=(i+1)*300,
                           M5_bid_c=close if i==2 else 100+i,
                           M5_bid_n=count if i==2 else 5,M5_expected=5)
                for j in range(4):
                    state.step(dict(row,ts=i*300+j*60,M5_elapsed=j+1,M5_bid_n=j+1),5*i+j)
                rows.append(state.step(row,5*i+4))
            return rows
        a = replay(120,5,102)
        b = replay(80,4,102)
        self.assertEqual(a[:3],b[:3])
        self.assertNotEqual(a[3],b[3])
        self.assertNotEqual(a[2][1:4],replay(120,5,98)[2][1:4])
        self.assertEqual(replay(120,5,"")[2][1:4],[None]*3)
        self.assertTrue(all(0 <= v <= 1 for v in a[2][1:4]))

    def test_m1_is_only_a_source(self):
        with self.assertRaisesRegex(ValueError, "M1"):
            Frame("M1", [("ema",2)], SESSION, rms_window=None)

    def test_flat_and_directional_rsi(self):
        for step, expected in ((0,50),(1,100),(-1,0)):
            rsi = Indicator("rsi",14)
            for i in range(14):
                self.assertIsNone(rsi.evaluate(20+step*i))
                rsi.evaluate(20+step*i,commit=True)
            self.assertAlmostEqual(rsi.evaluate(20+step*14), expected)

    def test_gap_resets_only_affected_frame(self):
        def step(state,i,count):
            return state.step(dict(ts=i*300,bid_o=10+i,M5_elapsed=1,M5_start_ts=i*300,M5_end_ts=(i+1)*300,
                                   M5_bid_c=10+i,M5_bid_n=count,M5_expected=5),i)
        state = Frame("M5",[("sma",2)],SESSION, rms_window=None)
        step(state,0,3)
        self.assertEqual(step(state,1,2),[0,normalized("sma",10.5,11),None])
        self.assertEqual(step(state,2,5),[None,None,None])
        self.assertEqual(step(state,4,5),[None,None,None])

    def test_cli_cross_year_links_and_integrity(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(instruments,"ROOT",Path(tmp)):
            items, dirs = instruments.load_catalog()
            folder = dirs["XNAS"]
            folder.mkdir(parents=True)
            config = Path(tmp)/"config.toml"
            config.write_bytes(indicators.CONFIG.read_bytes())
            config.with_name("config.local.toml").write_text(
                'timeframes=["M5","D1","W1"]\n[indicators]\nsma=[2,3]\nema=[2]\nrsi=[2]\n[normalization]\nmethod="fixed"\n[technical]\ngroups=[]')
            self.assertEqual(load_settings(config)["indicators"]["sma"],[2,3])
            for day, base in [(date(2024,12,30),10),(date(2025,1,2),20)]:
                t = SESSION.opening(day)
                bars = {t+60*i:(base+i+0.5,base+i+0.5,base+i,base+i)
                        for i in range(SESSION.length(day))}
                r = collector.export(folder,items["XNAS"],day,day,"offline",["BID"],[{"BID":bars}])
                source = timeframes.build(folder/r["csv"],{"M5":5,"D1":510,"W1":2550},
                                          ZONE,"09:00-17:30",items["XNAS"])
            with patch.object(indicators,"CONFIG",config), redirect_stdout(io.StringIO()):
                indicators.main(["XNAS"])
                path, = (folder/"indicators").glob("*.csv")
                with path.open(newline="") as src:
                    rows = list(csv.DictReader(src))
                self.assertEqual(len(rows),825)
                self.assertEqual(lookup(rows,315,"D1","sma_2"),normalized("sma",(324+20.5)/2,20.5))
                self.assertEqual(rows[315]["W1_prev_row"],"")
                self.assertEqual(lookup(rows,11,"M5","sma_2",1),normalized("sma",16.5,19))
                self.assertEqual(lookup(rows,11,"M5","sma_2",0),normalized("sma",20.25,21.5))
                self.assertIsNone(lookup(rows,11,"M5","sma_2",2))
                self.assertFalse(any(k.startswith("M1_") for k in rows[0]))
                meta = json.loads(path.with_suffix(".json").read_text())
                self.assertEqual(meta["frames"], ["M5","D1","W1"])
                self.assertEqual(len(rows[0]), 4 + 3*13)
                decision = int(rows[11]["ts"])
                self.assertEqual(lookup_at(rows,decision,"M5","sma_2"),normalized("sma",20.25,21.5))
                self.assertEqual(lookup_at(rows,decision+60,"M5","sma_2"),normalized("sma",20.75,22.5))
                self.assertIsNone(lookup_at(rows,int(rows[0]["ts"])-1,"M5","sma_2"))
                self.assertEqual(lookup(rows,16,"M5","sma_2",2),normalized("sma",16.5,19))
                self.assertEqual(rows[9]["M5_sma_2_final"],"")
                self.assertNotEqual(rows[10]["M5_sma_2_final"],"")
                self.assertEqual(rows[11]["M5_sma_2_final"],"")
                self.assertEqual(meta["terminal_closes"]["M5"]["available_ts"],int(rows[-1]["ts"])+60)
                self.assertNotIn("W1",meta["terminal_closes"])
                self.assertTrue(all(row["available_ts"] == row["ts"] for row in rows))
                self.assertEqual(json.loads(path.with_suffix(".json").read_text())["sha256"],
                                 collector.digest(path))
                before = path.stat().st_mtime_ns
                indicators.main(["XNAS"])
                self.assertEqual(path.stat().st_mtime_ns,before)
                source.write_text("corrupt")
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    indicators.main(["XNAS"])
