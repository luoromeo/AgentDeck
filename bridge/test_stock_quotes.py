import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import stock_quotes as sq

SAMPLE = {
    "code": 0,
    "data": {
        "sh600519": {
            "qt": {
                "sh600519": [
                    "1", "贵州茅台", "3", "1680.00", "4", "5", "100", "7", "8", "9",
                    "10", "11", "12", "13", "14", "15", "16", "17", "18", "19",
                    "20", "21", "22", "23", "24", "25", "26", "27", "28", "29",
                    "30", "8.50", "0.52", "1690", "1670", "35", "36", "37",
                ]
            }
        }
    },
}


class TestStockQuotes(unittest.TestCase):
    def test_validate_ok(self):
        self.assertEqual(sq.validate_code("SH600519"), "sh600519")

    def test_validate_bad(self):
        with self.assertRaises(ValueError):
            sq.validate_code("600519")

    def test_parse_minute(self):
        q = sq.parse_minute_json("sh600519", SAMPLE)
        self.assertEqual(q["n"], "贵州茅台")
        self.assertAlmostEqual(q["p"], 1680.0)
        self.assertAlmostEqual(q["pct"], 0.52)

    def test_load_default_indices(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(sq, "config_path", return_value=Path(d) / "stocks.json"):
                cfg = sq.load_config()
        self.assertEqual(cfg["indices"], ["sh000001", "sz399001"])
        self.assertEqual(cfg["watch"], [])


if __name__ == "__main__":
    unittest.main()
