"""Regression tests for the timestamp boundary across the complete CSV pipeline."""
import csv
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import collector
import indicators
import timeframes
from lib.indicators import Frame, lookup
from lib.instruments import load_catalog
from lib.sessions import schedule_for
from lib.volume_indicators import Volume, relative_volume

ZONE = ZoneInfo("Europe/Rome")
SESSION = schedule_for("XNAS", (540,1050), ZONE)
SPECS = [(name, 2) for name in ("sma","ema","rsi","rvol","rvol_tod")]


def generate(change=False):
    first = date(2025,2,3)
    blocks = {"BID": {}, "TRADES": {}}
    for day in range(3):
        start = SESSION.opening(first+timedelta(days=day))
        for i in range(510):
            ts = start+60*i
            price = 100+day+i/100
            delta = 20 if change and day==2 and i>=3 else 0
            blocks["BID"][ts] = (price, price+delta, price, price+delta)
            blocks["TRADES"][ts] = (price,price,price,price,(day+1)*10+delta)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        item = load_catalog()[0]["XNAS"]
        raw = collector.export(folder,item,first,first+timedelta(days=2),
                               "offline",list(blocks),[blocks])
        frames = {"M5":5,"D1":510}
        path = timeframes.build(folder/raw["csv"],frames,ZONE,"09:00-17:30",item)
        meta = json.loads(path.with_suffix(".json").read_text())
        result = indicators.build(folder/"indicators",[(path, meta)],SESSION,frames,SPECS)
        with result.open(newline="") as src:
            return list(csv.DictReader(src))


class VolumeTests(unittest.TestCase):
    def test_end_to_end_future_changes_cannot_affect_open(self):
        before, after = generate(), generate(True)
        i = 2*510+3
        self.assertEqual(before[:i+1], after[:i+1])
        self.assertNotEqual(before[i+1]["M5_rvol_2"],after[i+1]["M5_rvol_2"])
        self.assertNotEqual(before[i+1]["D1_rvol_tod_2"],after[i+1]["D1_rvol_tod_2"])
        self.assertEqual(before[i+1]["M5_ema_2"],after[i+1]["M5_ema_2"])
        self.assertNotEqual(before[i+2]["M5_ema_2_final"],after[i+2]["M5_ema_2_final"])
        self.assertEqual(before[i-3]["M5_rvol_tod_2"],"")
        self.assertEqual(float(before[i-3]["M5_rvol_2"]),0)
        self.assertAlmostEqual(float(before[i]["M5_rvol_2"]),90/(90+100))
        self.assertAlmostEqual(float(before[i]["M5_rvol_tod_2"]),90/(90+45))
        self.assertAlmostEqual(lookup(before,i+3,"M5","rvol_tod_2",1),150/(150+75))
        self.assertAlmostEqual(lookup(before,i+3,"M5","rvol_2",1),150/(150+100))

    def test_open_needs_no_end_of_minute_fields(self):
        state = Frame("M5",SPECS,SESSION)
        row = dict(ts=0,bid_o=100,M5_start_ts=0,M5_end_ts=300,M5_expected=5,M5_elapsed=1)
        self.assertEqual(state.open_row(row),[None]*11)

    def test_zero_missing_and_insufficient_history(self):
        self.assertIsNone(relative_volume(1,[0,0],2))
        self.assertIsNone(relative_volume(None,[1,1],2))
        self.assertIsNone(relative_volume(2,[1],2))
        self.assertEqual(relative_volume(0,[1,1],2),0)
        volume = Volume([("rvol",2),("rvol_tod",2)],ZONE)
        for day in (date(2025,3,27),date(2025,3,28)):
            volume.begin(SESSION.opening(day),5)
            volume.stage(2,2,10)
            volume.stage(5,5,50)
            volume.commit()
        volume.begin(SESSION.opening(date(2025,3,31)),5)
        volume.stage(1,1,10)
        self.assertEqual(volume.preview(2),[None,None])
        volume.stage(2,2,10)
        self.assertEqual(volume.preview(2),[10/60,0.5])
        self.assertEqual(volume.commit(),[None,None])
        volume.begin(SESSION.opening(date(2025,4,1))+300,5)
        volume.stage(2,2,10)
        self.assertEqual(volume.preview(2),[10/60,None])
