"""Integration tests for catalog-driven storage without an IBKR connection."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import benchmark
import collector
from lib import instruments


class CatalogTests(unittest.TestCase):
    def test_existing_metadata_and_locations(self):
        items, paths = instruments.load_catalog()
        self.assertNotIn("data_dir", asdict(items["XNAS"]))
        self.assertEqual(paths["XNAS"], instruments.ROOT / "data/etf/XNAS")
        self.assertEqual(paths["MNQ_202703"], instruments.ROOT / "data/futures/MNQ/202703")

    def test_invalid_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp)/"local.csv"
            for folder in ("../data/etf/X", "data/etf/../X", "data/futures/MNQ/202703"):
                catalog.write_text(instruments.CATALOG.read_text().replace("data/etf/XNAS",folder))
                with self.assertRaises(ValueError):
                    instruments.load_catalog(catalog)

    def test_download_verify_and_benchmark_by_id(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(instruments,"ROOT",Path(tmp)), \
                redirect_stdout(io.StringIO()), patch.object(collector,"tws_factory") as factory:
            def fetch(contract, start, end, feed):
                return {collector.epoch(start)+36000: (10,11,9,10)+((5,) if feed=="TRADES" else ())}
            factory.return_value.fetch.side_effect = fetch
            for day in ("2024-01-03","2025-01-03"):
                with patch("sys.argv",["collector.py","download","XNAS","--start",day,"--end",day]):
                    self.assertEqual(collector.main(),0)
            folder = Path(tmp)/"data/etf/XNAS"
            self.assertEqual(len(list(folder.glob("*.csv"))),2)
            with patch("sys.argv",["collector.py","verify","XNAS"]):
                self.assertEqual(collector.main(),0)
            with patch("sys.argv",["benchmark.py","XNAS","--year","2025"]):
                self.assertEqual(benchmark.main(),0)
            html = list((folder/"benchmarks").glob("*.html"))
            self.assertEqual(len(html),1)
            self.assertTrue(html[0].name.startswith("XNAS_M1_2025"))
            with patch("sys.argv",["collector.py","download","XNAS","--start",day,"--end",day]):
                self.assertEqual(collector.main(),0)
            self.assertEqual(factory.call_count,2)
