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
            self.assertEqual(r["settings"]["policy"], "bridge-invalid")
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


class ContinuityTests(unittest.TestCase):
    def trial(self, stamps, prices, policy="resume", side="LONG"):
        times = [m*60 for m in stamps]
        dates = [m//1440 for m in stamps]
        minutes = [m%1440 for m in stamps]
        bars = [None if x is None else (x,)*4 for x in prices]
        keep, breaks, bridges, early = b.session_paths(times,bars,dates,minutes,0,10,policy)
        return b.simulate([times[i] for i in keep], b.TouchIndex([bars[i] for i in keep]),
                          [(0,100)],side,1,1,0,breaks,bridges,early)

    def test_isolated_hole(self):
        r=self.trial([0,2,3],[100,100,102])
        self.assertEqual((r["TP"],r["bridged"],r["TP_minutes"]["mean"]),(1,1,3))
        self.assertEqual(self.trial([0,2],[100,100])["pending"],1)
        self.assertEqual(self.trial([0,2],[100,100],"strict")["invalid"],1)
        self.assertEqual(self.trial([0,2],[100,99])["SL"],1)
        self.assertEqual(self.trial([0,3],[100,100])["invalid"],1)

    def test_short_session(self):
        r=self.trial([0,1440],[100,97])
        self.assertEqual((r["SL"],r["early_carry"],r["mean_net"]),(1,1,-3))
        self.assertEqual(self.trial([0,1440],[100,97],side="SHORT")["TP"],1)
        self.assertEqual(self.trial([0,1441],[100,97])["invalid"],1)
        self.assertEqual(self.trial([0,1440],[100,97],"strict")["invalid"],1)

    def test_isolated_bad_quotes(self):
        self.assertEqual(self.trial([0,1,2],[100,None,100])["invalid"],1)
        r=self.trial([0,1,2,3],[100,None,100,98],"bridge-invalid")
        self.assertEqual((r["bridged"],r["SL"]),(1,1))
        self.assertEqual(self.trial([0,1,2],[100,None,98],"bridge-invalid")["SL"],1)
        self.assertEqual(self.trial([0,1,2,3],[100,None,None,100],"bridge-invalid")["invalid"],1)

    def test_first_bar_after_hole(self):
        for side in ("LONG", "SHORT"):
            for high, low, outcome in [(101,100,"TP"),(100,99,"SL"),(101,99,"ambiguous")]:
                if side == "SHORT" and outcome != "ambiguous":
                    outcome = "SL" if outcome == "TP" else "TP"
                tree=b.TouchIndex([(100,)*4,(100,high,low,100)])
                result=b.simulate([0,120],tree,[(0,100)],side,1,1,0,[3,3],[0,1])
                self.assertEqual(result[outcome],1)
                self.assertEqual(result["invalid"],0)
                self.assertEqual(result["post_gap_exits"],int(outcome!="ambiguous"))

    def test_gap_open_execution(self):
        r=self.trial([0,2],[100,97],"bridge-invalid")
        self.assertEqual((r["SL"],r["mean_net"],r["post_gap_exits"]),(1,-3,1))


class SideValidationTests(unittest.TestCase):
    def run_rows(self, rows):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"instrument.csv"
            with p.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["ts","volume"]+[x+"_"+k for x in ("bid","ask") for k in "ohlc"])
                for i, row in enumerate(rows):
                    writer.writerow([i*60,""] + row)
            args = SimpleNamespace(zone="UTC",session="00:00-00:05",step=5,quantity=1,fee=0)
            report = b.analyze(p,args)
            b.render(report)
            return report["simulations"][1],report["simulations"][6]

    def test_crossed_close_does_not_change_entry_or_exit(self):
        for close in (100, 99, ""):
            long, short = self.run_rows([[100]*4+[100,100,100,close],
                                         [100,102,100,101]+[""]*4])
            self.assertEqual((long["entries"],long["TP"],long["resolved_with_anomaly"]),(1,1,1))
            self.assertEqual((short["entries"],short["invalid_exit"]),(1,1))

    def test_short_only_needs_ask(self):
        long, short = self.run_rows([[100]*8, [""]*4+[100,100,98,99]])
        self.assertEqual((long["invalid"],short["TP"]),(1,1))

    def test_crossed_open_blocks_entry(self):
        long, short = self.run_rows([[101]*4+[100]*4])
        self.assertEqual((long["entries"],short["entries"]),(0,0))

    def test_open_fill_precedes_bad_extrema(self):
        long, short = self.run_rows([[100]*8,[97,"","",""]+[100]*4])
        self.assertEqual((long["SL"],long["mean_net"],short["pending"]),(1,-3,1))

    def test_no_lookahead_on_incomplete_entry_bar(self):
        long, short = self.run_rows([[100,"",100,100]+[100]*4])
        self.assertEqual((long["entries"],long["invalid_exit"],short["pending"]),(1,1,1))

    def test_two_bad_closes_do_not_block_either_side(self):
        long, short = self.run_rows([[100]*8, [100,100,100,""]*2,
                                     [100,100,100,""]*2, [102]*8])
        self.assertEqual((long["TP"],short["SL"]),(1,1))

    def test_partial_ask_inside_and_outside(self):
        for high, expected in [(100, "TP"),(102, "invalid_exit")]:
            rows = [[100]*8, [100]*4+[100,high,"",100], [98]*8]
            long, short = self.run_rows(rows)
            self.assertEqual(short[expected],1)
            self.assertEqual(long["SL"],1)
            self.assertEqual(short["partial_trials"],int(high==100))

    def test_partial_bar_does_not_hide_open_fill(self):
        _, short = self.run_rows([[100]*8,[100]*4+[103,103,"",103],[98]*8])
        self.assertEqual(short["mean_net"],-3)

    def test_consecutive_partial_bars(self):
        _, short = self.run_rows([[100]*8]+[[100]*4+[100,100,"",100]]*2+[[98]*8])
        self.assertEqual(short["invalid_exit"],1)

    def test_order_fees_and_duration(self):
        r=b.simulate([0,60], b.TouchIndex([(100,)*4,(102,)*4]), [(0,100)],
                     "LONG",1,60,3,[3,3],dates=[1,1],fee_rate=0.0005)
        self.assertAlmostEqual(r["mean_net"],120-3-3.06)
        self.assertEqual((r["median_minutes"],r["same_day_pct"]),(1,100))


class SideGapTests(unittest.TestCase):
    def run_gap(self, length=4, opening=True, limit=5, policy="bridge-invalid",
                opposite=True, side="SHORT", price=102):
        times = [0]+[(1440 if opening else 1)*60+i*60 for i in range(length+1)]
        dates = [t//86400 for t in times]
        mins = [t//60%1440 for t in times]
        bars = [(100,)*4]+[None]*length+[(price,)*4]
        other = [(100,)*4 if opposite else None]*len(times)
        keep, stops, holes, early = b.session_paths(times,bars,dates,mins,0,1 if opening else 10,
                                                    policy,other,limit)
        return b.simulate([times[i] for i in keep],b.TouchIndex([bars[i] for i in keep]),
                          [(0,100)],side,1,1,0,stops,holes,early)

    def test_missing_ask_at_reopen(self):
        r=self.run_gap()
        self.assertEqual((r["SL"],r["mean_net"],r["post_gap_exits"]),(1,-2,1))
        self.assertEqual(r["SL_minutes"]["p50"],1444)
        self.assertEqual(self.run_gap(price=100)["pending"],1)

    def test_bounds_and_policy(self):
        self.assertEqual(self.run_gap(length=5,opening=False,side="LONG")["TP"],1)
        for kwargs in (dict(length=6),dict(limit=3),dict(opposite=False),
                       dict(policy="strict"),dict(policy="resume")):
            self.assertEqual(self.run_gap(**kwargs)["invalid"],1)
