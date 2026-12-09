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

    def test_validate_bare_digits(self):
        # 用户常只填 6 位：6/5→沪，0/3/1→深
        self.assertEqual(sq.validate_code("600519"), "sh600519")
        self.assertEqual(sq.validate_code("002428"), "sz002428")
        self.assertEqual(sq.validate_code("300750"), "sz300750")
        self.assertEqual(sq.validate_code("510300"), "sh510300")

    def test_validate_bad(self):
        with self.assertRaises(ValueError):
            sq.validate_code("abc")
        with self.assertRaises(ValueError):
            sq.validate_code("12345")

    def test_search_by_name(self):
        rows = sq.search_stocks("茅台")
        self.assertTrue(any(r["code"] == "sh600519" for r in rows))
        self.assertTrue(all("code" in r and "name" in r for r in rows))

    def test_search_by_code(self):
        rows = sq.search_stocks("002428")
        self.assertTrue(any(r["code"] == "sz002428" for r in rows))

    def test_search_empty(self):
        self.assertEqual(sq.search_stocks(""), [])
        self.assertEqual(sq.search_stocks("   "), [])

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

    def test_parse_qt(self):
        # gbk 字节串：名=贵州茅台，现价 1518.80，昨收 1502.00
        raw = (
            'v_sh600519="1~贵州茅台~600519~1518.80~1502.00~1510.00~0~0~0~'
            '0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~16.80~1.12~"'
        ).encode("gbk")
        got = sq.parse_qt_body(raw)
        self.assertIn("sh600519", got)
        self.assertEqual(got["sh600519"]["n"], "贵州茅台")
        self.assertAlmostEqual(got["sh600519"]["p"], 1518.80)
        self.assertAlmostEqual(got["sh600519"]["pct"], 1.12, places=2)

    def test_parse_minute_series(self):
        doc = {
            "code": 0,
            "data": {
                "sh600519": {
                    "data": {
                        "data": [
                            "0930 1510.00 1 1",
                            "0931 1511.00 1 1",
                            "1200 9999.00 1 1",  # 午休丢弃
                            "1300 1512.00 1 1",
                        ]
                    },
                    "qt": {
                        "sh600519": [
                            "1", "贵州茅台", "3", "1512.00", "1500.00",
                        ] + ["0"] * 27 + ["0.80"]
                    },
                }
            },
        }
        s = sq.parse_minute_series("sh600519", doc)
        self.assertEqual(len(s["pts"]), 3)
        self.assertEqual(s["pts"][0], [930, 1510.0])
        self.assertEqual(s["n"], "贵州茅台")

    def test_parse_day_bars(self):
        rows = []
        for i in range(25):
            rows.append([f"2026-01-{i+1:02d}", "10", "11", "12", "9", "100"])
        doc = {"code": 0, "data": {"sh600519": {"qfqday": rows}}}
        s = sq.parse_day_bars("sh600519", doc)
        self.assertEqual(len(s["bars"]), 20)
        self.assertEqual(s["bars"][-1]["c"], 11.0)
        self.assertEqual(s["bars"][-1]["t"], 20260125)

    def test_chart_frame_err(self):
        fr = sq.chart_frame("bad", "m")
        self.assertEqual(fr["t"], "skd")
        self.assertTrue(fr["err"])


if __name__ == "__main__":
    unittest.main()
