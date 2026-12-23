"""Session and aggregate quality regressions using verified collector files."""
import csv
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import collector
import timeframes
from lib.instruments import load_catalog
from lib.sessions import schedule_for
from lib.timeframes import periods, closed_value

ZONE = ZoneInfo("Europe/Rome")
SESSION = "09:00-17:30"
BOUNDS = (540,1050)
SCHEDULE = schedule_for("XNAS", BOUNDS, ZONE)
FRAMES = periods(["M5","M30","H1","H4","D1","W1"], 510)


def build(day, minutes, calendar=None, extra_days=0):
    start = SCHEDULE.opening(day)
    bids = {start+i*60: (10,11,9,10) for i in minutes}
    asks = {ts: (10,11,9,10) for ts in bids}
    asks[start] = (9,11,9,9)
    trades = {ts: (10,11,9,10,0) for ts in bids}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        item = load_catalog()[0]["XNAS"]
        report = collector.export(folder, item, day, day+timedelta(days=extra_days),
                                  "offline", collector.FEEDS,
                                  [{"BID":bids, "ASK":asks, "TRADES":trades}])
        dest = timeframes.build(folder/report["csv"], FRAMES, ZONE, SESSION, calendar=calendar)
        with dest.open(newline="") as src:
            rows = list(csv.DictReader(src))
        return rows, json.loads(dest.with_suffix(".json").read_text())["quality"]


class SessionTests(unittest.TestCase):
    def test_scheduled_short_session(self):
        rows, q = build(date(2025,12,30), range(316))
        self.assertEqual(len(rows),315)
        end = rows[-1]
        for name, length in (("M30",15), ("H1",15), ("H4",75), ("D1",315)):
            self.assertEqual(int(end[name+"_expected"]),length)
            self.assertEqual(end[name+"_closed"],"1")
            self.assertEqual(end[name+"_end_ts"],end["available_ts"])
            self.assertEqual(closed_value(end,name,"bid_c",int(end["available_ts"])),10)
        h = q["frames"]["H1"]
        self.assertEqual((h["candles"],h["shortened"],h["zero_volume"]), (6,1,6))
        self.assertEqual(h["feeds"]["bid"]["valid"],6)
        self.assertEqual(h["feeds"]["bid"]["min_coverage_pct"],100)
        self.assertEqual(q["crossed_m1_open"],1)
        self.assertEqual(q["sessions"]["excluded_rows"],1)
        self.assertEqual(q["frames"]["W1"]["pending"],1)

    def test_interruption_is_not_a_short_session(self):
        rows, q = build(date(2025,12,29),range(315))
        self.assertEqual(rows[-1]["H1_expected"],"60")
        self.assertEqual(rows[-1]["H1_closed"],"0")
        h = q["frames"]["H1"]
        self.assertEqual(h["missing"],3)
        self.assertEqual(h["missing_last_minute"],1)
        self.assertEqual(h["feeds"]["bid"]["invalid"],4)
        self.assertEqual(q["sessions"]["exceptions"][0]["missing"],195)

    def test_missing_tail_and_absent_session(self):
        rows, q = build(date(2025,12,29),range(509),extra_days=1)
        self.assertEqual(q["frames"]["D1"]["missing"],1)
        self.assertEqual(q["frames"]["D1"]["feeds"]["bid"]["valid"],1)
        self.assertEqual(q["frames"]["D1"]["feeds"]["bid"]["partial"],1)
        self.assertEqual(q["sessions"]["observed_minutes"],{"509":1,"0":1})
        self.assertEqual(rows[-1]["D1_closed"],"0")

    def test_holiday_friday_and_monday(self):
        thursday = date(2025,4,17)
        _, end, duration, before = SCHEDULE.week(thursday)
        self.assertEqual(end, SCHEDULE.opening(thursday)+510*60)
        self.assertEqual((duration,before),(2040,1530))
        tuesday = date(2025,4,22)
        start, _, duration, before = SCHEDULE.week(tuesday)
        self.assertEqual(start,SCHEDULE.opening(tuesday))
        self.assertEqual((duration,before),(2040,0))

    def test_calendar_override_and_fallback(self):
        day = date(2025,12,30)
        self.assertEqual(schedule_for("OTHER", BOUNDS, ZONE).length(day),510)
        self.assertEqual(schedule_for("XNAS", BOUNDS, ZONE, "none").length(day),510)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"calendar.toml"
            path.write_text('zone="Europe/Rome"\nsession="09:00-17:30"\n[early_closes]\n2025-12-30="13:30"')
            self.assertEqual(schedule_for("XNAS", BOUNDS, ZONE, path).length(day),270)
            with self.assertRaises(ValueError):
                schedule_for("XNAS",(540,960),ZONE,path)
