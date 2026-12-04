"""python3 -m unittest discover -s tests"""
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

HERE = os.path.join(os.path.dirname(__file__), "..", "libexec")
spec = importlib.util.spec_from_file_location("claude_statusline", os.path.join(HERE, "claude-statusline.py"))
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)

REPLY = {"limits": [
    {"kind": "weekly_scoped", "percent": 13, "resets_at": "2026-12-05T16:00:00+00:00",
     "scope": {"model": {"display_name": "Fable"}}},
    {"kind": "weekly_all", "percent": 40, "resets_at": "2026-12-05T16:00:00+00:00"}]}


def too_many(retry_after=None):
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}
    return urllib.error.HTTPError("https://api.anthropic.com", 429, "Too Many Requests", headers, io.BytesIO())


class ClaudeUsageTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "usage-scoped.json")
        for name, value in (("SCOPED", self.path), ("sys", mock.Mock(platform="linux"))):
            patch = mock.patch.object(usage, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def stored(self):
        with open(self.path) as handle:
            return json.load(handle)

    def test_keeps_the_windows(self):
        with mock.patch.object(usage, "fetch", return_value=REPLY):
            usage.refresh_if_stale(now=1000)
        stored = self.stored()
        self.assertEqual(stored["scoped"][0]["name"], "Fable")
        self.assertEqual(stored["seven_day"]["used_percentage"], 40)
        self.assertEqual((stored["ts"], stored["tried"]), (1000, 1000))

    def test_a_refusal_is_not_asked_again_on_every_look(self):
        with mock.patch.object(usage, "fetch", return_value=REPLY):
            usage.refresh_if_stale(now=1000)
        with mock.patch.object(usage, "fetch", side_effect=too_many()) as fetch:
            usage.refresh_if_stale(now=2000)
            usage.refresh_if_stale(now=2100)
            usage.refresh_if_stale(now=2200)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.stored()["ts"], 1000)
        self.assertEqual(self.stored()["scoped"][0]["used_percentage"], 13)

    def test_waits_longer_after_each_refusal_up_to_an_hour(self):
        now, waits = 1000, []
        with mock.patch.object(usage, "fetch", side_effect=too_many()):
            for _ in range(7):
                usage.refresh_if_stale(now=now)
                retry = self.stored()["retry_at"]
                waits.append(retry - now)
                now = retry
        self.assertEqual(waits, [300, 600, 1200, 2400, 3600, 3600, 3600])

    def test_follows_retry_after_when_it_is_longer(self):
        with mock.patch.object(usage, "fetch", side_effect=too_many(retry_after=7200)):
            usage.refresh_if_stale(now=1000)
        self.assertEqual(self.stored()["retry_at"], 8200)

    def test_success_clears_the_backoff(self):
        with mock.patch.object(usage, "fetch", side_effect=too_many()):
            usage.refresh_if_stale(now=1000)
        with mock.patch.object(usage, "fetch", return_value=REPLY):
            usage.refresh_if_stale(now=1300)
        self.assertNotIn("retry_at", self.stored())
        self.assertNotIn("failures", self.stored())

    def test_names_claude_code_as_the_client(self):
        reply = mock.Mock(stdout="2.1.400 (Claude Code)\n")
        with mock.patch.object(usage.subprocess, "run", return_value=reply):
            self.assertEqual(usage.user_agent(), "claude-cli/2.1.400 (external, cli)")
        with mock.patch.object(usage.subprocess, "run", side_effect=OSError):
            self.assertTrue(usage.user_agent().startswith("claude-cli/2."))

    def test_no_login_keeps_the_file(self):
        with mock.patch.object(usage, "fetch", return_value=None):
            usage.refresh_if_stale(now=1000)
        self.assertNotIn("scoped", self.stored())


if __name__ == "__main__":
    unittest.main()
