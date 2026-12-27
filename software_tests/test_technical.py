"""Numerical, warm-up and look-ahead tests for the full feature catalog."""
import math
import unittest
from datetime import date
from zoneinfo import ZoneInfo

from lib.indicators import Frame
from lib.sessions import schedule_for
from lib.technical_indicators import Bar, Technical, GROUPS, percent_b, hurst

ZONE = ZoneInfo("Europe/Rome")
SESSION = schedule_for("XNAS",(540,1050),ZONE)
START = SESSION.opening(date(2025,2,3))


def minute(i, price, opening=None):
    start = START + 300*i
    return dict(ts=start,bid_o=opening or price,M5_start_ts=start,M5_end_ts=start+300,
                M5_expected=5,M5_elapsed=1,M5_bid_n=5,M5_bid_c=price,
                M5_bid_h=price+1,M5_bid_l=price-1,M5_bid_o=price,
                M5_volume_n=5,M5_volume=50)


class TechnicalTests(unittest.TestCase):
    def test_rms_uses_only_earlier_finalized_distances(self):
        for kind in ("sma","ema"):
            f = Frame("M5",[(kind,2)],SESSION,rms_window=2)
            for i,p in enumerate([100,110,120]):
                self.assertIsNone(f.step(minute(i,p),i)[1])
            row = minute(3,500,130)
            scale = math.sqrt(((5/105)**2+(5/115)**2)/2)
            average = 125 if kind=="sma" else (115+2*130)/3
            gap = 130/average-1
            self.assertAlmostEqual(f.step(row,3)[1],.5+.5*gap/(scale+abs(gap)))
            self.assertAlmostEqual(f.scales[0].rms, scale)

    def test_zero_rms_is_unavailable(self):
        f = Frame("M5",[("sma",2)],SESSION,rms_window=2)
        for i in range(5):
            self.assertIsNone(f.step(minute(i,100),i)[1])

    def test_percent_b_and_hurst(self):
        self.assertAlmostEqual(percent_b([1,2,3]),.5+1/(4*math.sqrt(2/3)))
        self.assertEqual(percent_b([1]*20),.5)
        self.assertEqual(percent_b([1]*19+[10]),1)
        self.assertEqual(percent_b([10]*19+[1]),0)
        self.assertAlmostEqual(hurst([1,2,3,4]),math.log(2/(1.253314*math.sqrt(1.25)),4))

    def test_trend_and_volume(self):
        tech = Technical(list(GROUPS))
        for i in range(1,241):
            b = Bar(i,i+1,i-1,i+0.5,50)
            old = tech.evaluate(b)
            self.assertEqual(old,tech.evaluate(b,True))
        values = dict(zip(tech.outputs,old,strict=True))
        self.assertTrue(all(v is not None and 0 <= v <= 1 for v in old))
        for key in ("adx","mfi","obv","demarker"):
            self.assertAlmostEqual(values[key],1)
        self.assertAlmostEqual(values["di_plus"],.5)
        self.assertEqual(values["di_minus"],0)
        self.assertAlmostEqual(values["atr"],.5)
        self.assertAlmostEqual(values["volume_osc"],.5)
        self.assertAlmostEqual(values["cmf"],.75)
        self.assertAlmostEqual(values["wpr"],.5/15)
        self.assertAlmostEqual(values["stoch_d"],5.5/6)
        self.assertAlmostEqual(values["rvi"],.625)
        self.assertAlmostEqual(values["macd"],values["macd_signal"])
        self.assertAlmostEqual(values["sar_close"],1/(1+math.exp(-2*(16.5/16-.5))))
        self.assertLess(values["psar"],.5)

    def test_fully_warmed_open_ignores_all_later_fields(self):
        def replay(change):
            f = Frame("M5",[("sma",14),("ema",10),("rsi",14),("rvol",2)],
                      SESSION,groups=list(GROUPS))
            for i in range(240):
                f.step(minute(i,100+math.sin(i)),i)
            row = minute(240,change,103)
            row["M5_volume"] = change
            result = f.step(row,240)
            return result, f.step(minute(241,100),241)
        first,next_a = replay(120)
        second,next_b = replay(90)
        self.assertEqual(first,second)
        self.assertNotEqual(next_a,next_b)

    def test_forming_high_low_exclude_current_extremes(self):
        f = Frame("M5",[],SESSION,groups=["levels"])
        for i in range(13):
            f.step(minute(i,100),i)
        row = minute(13,100,100)
        row.update(M5_bid_h=200, M5_bid_l=90)
        self.assertEqual(f.step(row,13)[1:5],[.5,.5,.5,.5])
        row.update(ts=row["ts"]+60,M5_elapsed=2,bid_o=110,M5_bid_h=500)
        self.assertEqual(f.step(row,14)[1:5],[10/110,1,0,20/110])

    def test_default_export_and_benchmark(self):
        import csv
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from unittest.mock import patch
        import collector
        import indicators
        import timeframes
        from lib import instruments
        with tempfile.TemporaryDirectory() as tmp, patch.object(instruments,"ROOT",Path(tmp)):
            items,dirs = instruments.load_catalog()
            folder = dirs["XNAS"]
            folder.mkdir(parents=True)
            day = date(2025,2,3)
            bars = {START+i*60:(100+i,102+i,99+i,101+i) for i in range(510)}
            trades = {t:(*bar,1) for t,bar in bars.items()}
            collector.export(folder,items["XNAS"],day,day,"offline",["TRADES","BID"],
                             [{"TRADES":trades,"BID":bars}])
            config = Path(tmp)/"config.toml"
            config.write_bytes(indicators.CONFIG.read_bytes())
            with patch.object(indicators,"CONFIG",config), patch.object(timeframes,"CONFIG",config), redirect_stdout(io.StringIO()):
                timeframes.main(["XNAS"])
                indicators.main(["XNAS","--correlate","M5_sma_14","M5_ema_14"])
            path, = (folder/"indicators").glob("*.csv")
            with path.open() as src:
                rows = list(csv.DictReader(src))
            self.assertEqual(len(rows[0]),557)
            self.assertEqual(rows[0]["norm_time"],"0.4")
            self.assertEqual(rows[214]["M5_sma_14"],"")
            self.assertNotEqual(rows[215]["M5_sma_14"],"")
            report = json.loads(path.with_suffix(".stats.json").read_text())["years"]["2025"]
            self.assertEqual(report["features"]["M5_sma_14"]["valid"],295)
            self.assertEqual(report["features"]["M5_sma_14_final"]["rows"],101)
            self.assertEqual(report["correlations"][0]["n"],295)
            self.assertEqual(report["features"]["W1_atr_14"]["missing_pct"],100)
            with patch.object(indicators,"CONFIG",config), redirect_stdout(io.StringIO()):
                indicators.main(["XNAS","--normalization","fixed"])
            fixed, = set((folder/"indicators").glob("*.csv")) - {path}
            with fixed.open() as src:
                self.assertNotEqual(list(csv.DictReader(src))[214]["M5_sma_14"],"")
