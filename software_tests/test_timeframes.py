"""Offline checks for incremental aggregation and collector interoperability."""
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import collector
import timeframes
from lib import instruments
from lib.timeframes import FIELDS, periods, session_bounds, snapshots

ROME = ZoneInfo("Europe/Rome")
START = int(datetime(2025, 1, 2, 9, tzinfo=ROME).timestamp())


def minute(i, start=START):
    ts = start + i * 60
    row = dict(ts=str(ts), time_utc=collector.iso(ts), volume=str(i))
    for side in ("bid", "ask", "trade"):
        for key, value in zip("ohlc", (10, 14, 9, 12)):
            row[f"{side}_{key}"] = str(value + i)
    return row


def run(rows, frame="M5"):
    data = snapshots(rows, periods([frame], 510), ROME, session_bounds("09:00-17:30"))
    return [dict(zip(FIELDS, vals, strict=True), available_ts=ts) for _, ts, vals in data]


class Timeframes(unittest.TestCase):
    def test_prefix_and_previous_close(self):
        rows = [minute(i) for i in range(7)]
        result = run(rows)
        self.assertEqual(result[:3], run(rows[:3]))
        self.assertEqual(result[0]["volume"], 0)
        self.assertEqual(result[2]["bid_h"], 16)
        self.assertEqual([x["closed"] for x in result], [0,0,0,0,1,0,0])
        last = result[4]
        self.assertEqual([last["bid_"+k] for k in "ohlc"], [10,18,9,16])
        self.assertEqual(last["volume"], 10)
        self.assertEqual(last["available_ts"], result[6]["start_ts"])
        self.assertEqual(result[5]["bid_o"], 15)

    def test_partial_sources(self):
        rows = [minute(i) for i in range(6)]
        rows[0]["ask_h"] = ""
        rows[1]["trade_c"] = "999"
        rows[3]["volume"] = ""
        result = run(rows)
        self.assertEqual(result[4]["bid_c"], 16)
        self.assertEqual(result[4]["ask_n"], 4)
        self.assertIsNone(result[0]["ask_h"])
        self.assertEqual(result[4]["ask_o"], 11)
        self.assertEqual(result[4]["ask_h"], 18)
        self.assertEqual(result[4]["volume"], 7)
        self.assertEqual(result[4]["volume_n"], 4)
        self.assertEqual(result[4]["trade_n"], 4)
        self.assertEqual(result[4]["trade_o"], 10)

    def test_missing_ask_does_not_propagate(self):
        rows = [minute(i) for i in range(5)]
        rows[2]["ask_h"] = ""
        rows[4]["ask_c"] = ""
        for frame in ("M5", "H1", "D1", "W1"):
            result = run(rows, frame)
            self.assertEqual(result[2]["ask_c"], 13)
            self.assertEqual(result[4]["ask_c"], 15)
            self.assertEqual(result[4]["ask_n"], 3)
            self.assertEqual(result[4]["bid_n"], 5)
            self.assertEqual(result[4]["bid_c"], 16)

    def test_week_boundary(self):
        rows = [minute(i) for i in (0, 1440+509, 2880, 5760)]
        result = run(rows, "W1")
        self.assertEqual(result[0]["start_ts"], START - 3*86400)
        self.assertEqual(result[1]["expected"], 2550)
        self.assertEqual(result[1]["end_ts"], result[1]["available_ts"])
        self.assertEqual(result[1]["closed"], 1)
        self.assertEqual(result[1]["observed"], 2)
        self.assertIsNone(result[2]["bid_c"])
        self.assertEqual(result[3]["elapsed"], 1)
        self.assertEqual(result[3]["bid_n"], 1)
        self.assertEqual(result[3]["bid_o"], 5770)

    def test_config_and_week_across_archives(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(instruments, "ROOT", Path(tmp)):
            items, folders = instruments.load_catalog()
            folder = folders["XNAS"]
            folder.mkdir(parents=True)
            config = Path(tmp)/"config.toml"
            config.write_bytes(collector.CONFIG.read_bytes())
            local = config.with_name("config.local.toml")
            local.write_text('timeframes = ["W1"]')
            for day, ts, price in [(date(2024,12,31), START-172800, 9), (date(2025,1,2), START, 12)]:
                block = {"BID": {ts: (price,price,price,price)}}
                collector.export(folder, items["XNAS"], day, day, "offline", ["BID"], [block])
            with patch.object(timeframes, "CONFIG", config), redirect_stdout(io.StringIO()):
                timeframes.main(["XNAS","--year","2025"])
                dest, = (folder/"timeframes").glob("*.csv")
                with dest.open(newline="") as src:
                    row, = csv.DictReader(src)
                self.assertEqual(row["W1_bid_o"], "9.0")
                self.assertEqual(row["W1_bid_c"], "12.0")
                self.assertEqual(row["W1_bid_n"], "2")
                self.assertNotIn("M5_closed", row)
                self.assertEqual(len(json.loads(dest.with_suffix(".json").read_text())["history"]), 1)
                timeframes.main(["XNAS","--year","2025","--frames","M5"])
                other, = set((folder/"timeframes").glob("*.csv")) - {dest}
                with other.open(newline="") as src:
                    row, = csv.DictReader(src)
                self.assertNotIn("W1_closed", row)
                self.assertIn("M5_closed", row)

    def test_missing_minute_and_missing_close(self):
        result = run([minute(i) for i in (0,1,3,4,5,6,10)])
        self.assertEqual(result[3]["observed"], 4)
        self.assertEqual(result[3]["closed"], 1)
        self.assertEqual(result[3]["bid_c"], 16)
        self.assertEqual(result[4]["bid_o"], 15)
        self.assertEqual(result[5]["closed"], 0)
        self.assertEqual(result[6]["start_ts"], START + 600)

    def test_session_tail_and_daylight_saving(self):
        summer = int(datetime(2025, 7, 1, 9, tzinfo=ROME).timestamp())
        rows = [minute(i) for i in range(480, 511)] + [minute(0, summer)]
        result = run(rows, "H1")
        self.assertEqual(len(result), 31)
        self.assertEqual(result[-2]["expected"], 30)
        self.assertEqual(result[-2]["closed"], 1)
        self.assertEqual(result[-1]["start_ts"], summer)
        self.assertEqual(result[-1]["observed"], 1)
        daily = run(rows, "D1")
        self.assertEqual(daily[-2]["expected"], 510)
        self.assertEqual(daily[-2]["bid_c"], 521)
        self.assertEqual(daily[-1]["bid_o"], 10)

    def test_reject_invalid_settings_and_order(self):
        for names in (["M1"], ["M60", "H1"], ["H9"], ["W2"]):
            with self.assertRaises(ValueError):
                periods(names, 510)
        with self.assertRaises(ValueError):
            session_bounds("17:00-09:00")
        with self.assertRaises(ValueError):
            run([minute(2), minute(2)])

    def test_verified_cli(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(instruments, "ROOT", Path(tmp)):
            items, folders = instruments.load_catalog()
            folder = folders["XNAS"]
            folder.mkdir(parents=True)
            day = date(2025, 1, 2)
            block = {"BID": {START + i*60: (10,11,9,10) for i in range(5)}}
            report = collector.export(folder, items["XNAS"], day, day, "offline", ["BID"], [block])
            config = Path(tmp)/"config.toml"
            config.write_bytes(collector.CONFIG.read_bytes())
            with patch.object(timeframes, "CONFIG", config), redirect_stdout(io.StringIO()):
                timeframes.main(["XNAS", "--year", "2025"])
            dest, = (folder/"timeframes").glob("*.csv")
            meta = json.loads(dest.with_suffix(".json").read_text())
            self.assertEqual(meta["sha256"], collector.digest(dest))
            self.assertEqual(meta["source_sha256"], report["sha256"])
            with dest.open(newline="") as src:
                rows = list(csv.DictReader(src))
            self.assertEqual(rows[-1]["M5_bid_c"], "10.0")
            self.assertEqual(rows[-1]["M5_ask_o"], "")
            self.assertEqual(rows[-1]["H4_closed"], "0")
            self.assertEqual(rows[-1]["D1_elapsed"], "5")
            source = folder/report["csv"]
            self.assertEqual(collector.digest(source), report["sha256"])
            source.write_text("corrupt")
            with self.assertRaisesRegex(ValueError, "checksum"):
                timeframes.build(source, {"M5":5}, ROME, "09:00-17:30")
