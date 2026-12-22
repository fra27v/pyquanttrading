import csv
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import benchmark as b


class BenchmarkTests(unittest.TestCase):
    def test_index_matches_linear_scan(self):
        rng = random.Random(12)
        bars = [None if i==43 else (10,10+rng.random(),10-rng.random(),10)
                for i in range(117)]
        tree = b.TouchIndex(bars)
        for i in range(len(bars)):
            for d in (0.25, 0.9, 0.99, 2):
                expected = next((j for j in range(i,len(bars)) if not bars[j] or
                                 bars[j][1]>=10+d or bars[j][2]<=10-d),None)
                self.assertEqual(tree.first(i,10-d,10+d),expected)

    def test_outcomes(self):
        bars = [(100,102,98,100), (100,100,100,100), (103,104,96,99), None, (100,100,100,100)]
        for side in ("LONG","SHORT"):
            r = b.simulate([0,60,120,180,240], b.TouchIndex(bars),
                           [(i,100) for i in range(5)],side,1,2,1,[6]*5)
            self.assertEqual((r["ambiguous"],r["invalid"],r["pending"]),(1,1,1))
            self.assertEqual(r["win_pct"],100 if side=="LONG" else 0)
            self.assertEqual(r["mean_net"],4 if side=="LONG" else -8)
            self.assertEqual(r["TP_minutes" if side=="LONG" else "SL_minutes"]["p50"],0.5)

    def test_sessions_quotes_and_gaps(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"A_M1_test.csv"
            with p.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["ts","volume"]+[x+"_"+k for x in ("bid","ask") for k in "ohlc"])
                for day in ("2025-03-07","2025-03-10"):
                    for m in (0,1):
                        ts = int(datetime.fromisoformat(day+"T14:00:00+00:00").timestamp())+60*m
                        price = 100 if day.endswith("07") else 102
                        writer.writerow([ts,0 if m else ""]+[price-1]*4+[price+1]*4)
            args = SimpleNamespace(zone="Europe/Rome",session="15:00-15:02",step=5,quantity=1,fee=0)
            r=b.analyze(p,args)
            self.assertEqual(r["market"]["US overlap"]["minutes"],2)
            self.assertEqual(r["market"]["All"]["volume"]["n"],2)
            self.assertAlmostEqual(r["daily"]["signed_gap_pct"]["mean"],2)
            self.assertEqual(r["simulations"][0]["SL"],2)
            self.assertEqual(r["simulations"][5]["SL"],2)
            self.assertIn("overnight",b.render(r))
            self.assertIsNone(b.quote(dict(bid_o="")))

    def test_missing_bar_blocks_later_hit(self):
        r=b.simulate([0,120],b.TouchIndex([(100,100,100,100),(102,102,102,102)]),
                     [(0,100)],"LONG",1,1,0,[1,3])
        self.assertEqual(r["invalid"],1)
        self.assertIsNone(r["win_pct"])
