"""python3 -m unittest discover -s tests"""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

HERE = os.path.join(os.path.dirname(__file__), "..", "libexec")
spec = importlib.util.spec_from_file_location("copilot_usage", os.path.join(HERE, "copilot-usage.py"))
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)


def quota(left, remaining, entitlement, **more):
    return {"percent_remaining": left, "remaining": remaining, "entitlement": entitlement, "quota_remaining": float(remaining),
            "unlimited": False, "has_quota": True, "overage_count": 0, "quota_reset_at": 0, **more}


# A free plan: chat and completions are limited, there are no premium requests.
FREE = {"login": "someone", "id": 1, "copilot_plan": "individual", "access_type_sku": "free_limited_copilot",
        "quota_reset_date": "2027-01-01", "quota_reset_date_utc": "2027-01-01T00:00:00.000Z",
        "quota_snapshots": {"chat": quota(62.5, 125, 200), "completions": quota(100.0, 2000, 2000),
                            "premium_interactions": quota(0.0, 0, 0, has_quota=False)}}
# A paid plan: only the premium requests are counted.
PAID = {"login": "someone", "copilot_plan": "individual", "quota_reset_date_utc": "2027-01-01T00:00:00.000Z",
        "quota_snapshots": {"chat": quota(100.0, 0, 0, unlimited=True), "completions": quota(100.0, 0, 0, unlimited=True),
                            "premium_interactions": quota(19.67, 59, 300)}}
RESETS = 1798761600


KEYCHAIN = usage.keychain


class CopilotUsageTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), ".copilot", "usage-limits.json")
        for name, value in (("LIMITS", self.path), ("gh", lambda: "/usr/bin/gh"), ("keychain", lambda reveal=False: None if reveal else False)):
            patch = mock.patch.object(usage, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # As at a desk: the Keychain answers, no launchd job is needed.
        manager = mock.patch.object(usage.subprocess, "run", return_value=mock.Mock(stdout="Aqua\n"))
        self.run = manager.start()
        self.addCleanup(manager.stop)

    def stored(self):
        with open(self.path) as handle:
            return json.load(handle)

    def test_keeps_the_limited_quotas_and_nothing_about_the_account(self):
        with mock.patch.object(usage, "fetch", return_value=FREE):
            usage.refresh_if_stale(now=1000)
        self.assertEqual(self.stored(), {
            "windows": [
                {"name": "chat", "used_percent": 37.5, "remaining": 125, "entitlement": 200, "resets_at": RESETS},
                {"name": "completions", "used_percent": 0.0, "remaining": 2000, "entitlement": 2000, "resets_at": RESETS}],
            "plan": "individual", "ts": 1000, "tried": 1000})

    def test_unlimited_quotas_are_left_out(self):
        with mock.patch.object(usage, "fetch", return_value=PAID):
            usage.refresh_if_stale(now=1000)
        self.assertEqual(self.stored()["windows"], [
            {"name": "premium_interactions", "used_percent": 80.33, "remaining": 59, "entitlement": 300, "resets_at": RESETS}])

    def test_odd_replies_store_no_windows(self):
        for reply in ({}, {"quota_snapshots": None}, {"quota_snapshots": ["chat"]},
                      {"quota_snapshots": {"chat": "full", "completions": {"percent_remaining": None}, "x": {"percent_remaining": True}}}):
            self.assertEqual(usage.windows(reply), [])
        # No reset date: the numbers still count, the time is unknown.
        self.assertEqual(usage.windows({"quota_snapshots": {"chat": quota(120, 1, 1)}}),
                         [{"name": "chat", "used_percent": 0.0, "remaining": 1, "entitlement": 1, "resets_at": None}])

    def test_asks_at_most_every_five_minutes(self):
        with mock.patch.object(usage, "fetch", return_value=FREE) as fetch:
            usage.refresh_if_stale(now=1000)
            usage.refresh_if_stale(now=1200)
            self.assertEqual(fetch.call_count, 1)
            usage.refresh_if_stale(now=1400)
            self.assertEqual(fetch.call_count, 2)

    def test_a_failure_keeps_the_old_numbers_and_waits(self):
        with mock.patch.object(usage, "fetch", return_value=FREE):
            usage.refresh_if_stale(now=1000)
        with mock.patch.object(usage, "fetch", side_effect=OSError("404")) as fetch:
            usage.refresh_if_stale(now=2000)
            usage.refresh_if_stale(now=2100)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.stored()["ts"], 1000)
        self.assertEqual(self.stored()["windows"][0]["used_percent"], 37.5)

    def test_no_login_stores_no_windows(self):
        with mock.patch.object(usage, "fetch", return_value=None):
            usage.refresh_if_stale(now=1000)
        self.assertNotIn("windows", self.stored())

    def test_without_gh_nothing_is_written(self):
        with mock.patch.object(usage, "gh", lambda: None), mock.patch.object(usage, "fetch") as fetch:
            usage.refresh_if_stale(now=1000)
        fetch.assert_not_called()
        self.assertFalse(os.path.exists(self.path))

    def test_pi_keychain_token_comes_before_the_gh_login(self):
        with mock.patch.object(usage, "keychain", lambda reveal=False: "pi-token" if reveal else True):
            self.assertEqual(usage.token(), "pi-token")
        self.run.return_value = mock.Mock(stdout="gh-token\n")
        self.assertEqual(usage.token(), "gh-token")

    def test_the_keychain_token_alone_is_enough_to_ask(self):
        with mock.patch.object(usage, "gh", lambda: None), \
                mock.patch.object(usage, "keychain", lambda reveal=False: "pi-token" if reveal else True), \
                mock.patch.object(usage, "fetch", return_value=PAID) as fetch:
            usage.refresh_if_stale(now=1000)
        fetch.assert_called_once()
        self.assertEqual(self.stored()["windows"][0]["name"], "premium_interactions")

    def test_keychain_is_asked_only_on_a_mac(self):
        with mock.patch.object(usage.sys, "platform", "linux"):
            self.assertFalse(KEYCHAIN())
            self.assertIsNone(KEYCHAIN(reveal=True))

    def test_over_ssh_on_a_mac_the_login_session_asks(self):
        self.run.return_value = mock.Mock(stdout="Background\n")
        with mock.patch.object(usage.sys, "platform", "darwin"), mock.patch.object(usage, "refresh_in_gui") as job, \
                mock.patch.object(usage, "fetch") as fetch:
            usage.refresh_if_stale(now=1000)
            usage.refresh_if_stale(now=1100)
        fetch.assert_not_called()
        self.assertEqual(job.call_count, 1)
        self.assertEqual(self.stored(), {"tried": 1000})


if __name__ == "__main__":
    unittest.main()
