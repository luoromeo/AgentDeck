import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pages


class TestPages(unittest.TestCase):
    def test_default(self):
        self.assertEqual(pages.default_config()["home"], "quota")
        self.assertEqual(pages.default_config()["pages"][0], "water")

    def test_normalize_drops_bad_and_fixes_home(self):
        got = pages._normalize(["quota", "nope", "quota", "tasks"], "water")
        self.assertEqual(got["pages"], ["quota", "tasks"])
        self.assertEqual(got["home"], "quota")

    def test_save_reject_empty(self):
        with self.assertRaises(ValueError):
            pages.save({"pages": [], "home": "quota"})

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "pages.json"
            with mock.patch.object(pages, "config_path", return_value=path):
                saved = pages.save({
                    "pages": ["tasks", "stocks", "quota"],
                    "home": "stocks",
                })
                self.assertEqual(saved["home"], "stocks")
                loaded = pages.load()
                self.assertEqual(loaded, saved)
                self.assertTrue(path.is_file())
                disk = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(disk["pages"], ["tasks", "stocks", "quota"])

    def test_wire_fields(self):
        w = pages.wire_fields({"pages": ["quota", "tasks"], "home": "tasks"})
        self.assertEqual(w["pg"], ["quota", "tasks"])
        self.assertEqual(w["ph"], "tasks")


if __name__ == "__main__":
    unittest.main()
