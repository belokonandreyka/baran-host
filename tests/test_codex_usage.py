"""python3 -m unittest discover -s tests"""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

HERE = os.path.join(os.path.dirname(__file__), "..", "libexec")
spec = importlib.util.spec_from_file_location("codex_usage", os.path.join(HERE, "codex-usage.py"))
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)

REPLY = {"plan_type": "prolite", "email": "x", "rate_limit": {
    "primary_window": {"used_percent": 43, "limit_window_seconds": 604800, "reset_at": 1796198415},
    "secondary_window": None}}


class CodexUsageTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "usage-limits.json")
        patch = mock.patch.object(usage, "LIMITS", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def stored(self):
        with open(self.path) as handle:
            return json.load(handle)

    def test_keeps_the_windows_and_nothing_about_the_account(self):
        with mock.patch.object(usage, "fetch", return_value=REPLY):
            usage.refresh_if_stale(now=1000)
        self.assertEqual(self.stored(), {
            "windows": [{"used_percent": 43, "window_minutes": 10080, "resets_at": 1796198415}],
            "plan": "prolite", "ts": 1000, "tried": 1000})

    def test_asks_at_most_every_five_minutes(self):
        with mock.patch.object(usage, "fetch", return_value=REPLY) as fetch:
            usage.refresh_if_stale(now=1000)
            usage.refresh_if_stale(now=1200)
            self.assertEqual(fetch.call_count, 1)
            usage.refresh_if_stale(now=1400)
            self.assertEqual(fetch.call_count, 2)

    def test_a_failure_keeps_the_old_numbers_and_waits(self):
        with mock.patch.object(usage, "fetch", return_value=REPLY):
            usage.refresh_if_stale(now=1000)
        with mock.patch.object(usage, "fetch", side_effect=OSError("401")) as fetch:
            usage.refresh_if_stale(now=2000)
            usage.refresh_if_stale(now=2100)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.stored()["ts"], 1000)
        self.assertEqual(self.stored()["windows"][0]["used_percent"], 43)

    def test_no_login_stores_no_windows(self):
        with mock.patch.object(usage, "fetch", return_value=None):
            usage.refresh_if_stale(now=1000)
        self.assertNotIn("windows", self.stored())


if __name__ == "__main__":
    unittest.main()
