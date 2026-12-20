"""python3 -m unittest discover -s tests"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.join(os.path.dirname(__file__), "..", "libexec")
sys.path.insert(0, HERE)
import doctor  # noqa: E402

spec = importlib.util.spec_from_file_location("antigravity_statusline", os.path.join(HERE, "antigravity-statusline.py"))
statusline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(statusline)

SAMPLE = {
    "model": {"display_name": "Gemini 4 Neon (High)"},
    "plan_tier": "Google AI Pro",
    "quota": {
        "3p-5h": {"remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z", "reset_in_seconds": 0},
        "gemini-5h": {"remaining_fraction": 0.9625, "reset_time": "2026-11-29T22:29:13Z", "reset_in_seconds": 15248},
        "gemini-weekly": {"remaining_fraction": 0.5, "reset_time": "2026-12-06T17:29:13Z", "reset_in_seconds": 602048},
        "broken": "nope",
    },
}


class StatusLineTest(unittest.TestCase):
    def test_the_line_names_the_model_and_what_is_used(self):
        quota = statusline.buckets(SAMPLE)
        self.assertEqual(statusline.line(SAMPLE, quota), "Gemini 4 Neon (High) · 5h 4% · 7d 50%")
        self.assertNotIn("broken", quota)
        self.assertEqual(quota["gemini-weekly"], {"remaining_fraction": 0.5, "reset_time": "2026-12-06T17:29:13Z"})

    def test_no_quota_prints_the_model_alone(self):
        data = {"model": {"display_name": "Gemini"}}
        self.assertEqual(statusline.line(data, statusline.buckets(data)), "Gemini")
        self.assertEqual(statusline.line({}, {}), "")

    def test_the_line_shows_how_full_the_context_is(self):
        data = dict(SAMPLE, context_window={"total_input_tokens": 76860, "context_window_size": 1048576,
                                            "used_percentage": 7.33, "current_usage": None})
        self.assertEqual(statusline.line(data, statusline.buckets(data)),
                         "Gemini 4 Neon (High) · ctx 7% · 5h 4% · 7d 50%")
        data["context_window"] = {"total_input_tokens": 262144, "context_window_size": 1048576}
        self.assertEqual(statusline.context(data), "ctx 25%")
        self.assertEqual(statusline.context({"context_window": {"context_window_size": 0, "used_percentage": 0}}), "")


class WrapTest(unittest.TestCase):
    def test_the_users_line_gets_the_input_and_the_quota_is_kept(self):
        folder = tempfile.mkdtemp()
        limits = os.path.join(folder, "usage-limits.json")
        script = os.path.join(HERE, "antigravity-statusline.py")
        code = f"import runpy,sys; sys.argv=[{script!r},'--wrap','python3 -c \\'import json,sys; print(\"mine \" + json.load(sys.stdin)[\"plan_tier\"])\\'']; " \
               f"m=runpy.run_path({script!r}); m['main'].__globals__['LIMITS']={limits!r}; m['main'](sys.argv[2])"
        done = subprocess.run([sys.executable, "-c", code], input=json.dumps(SAMPLE), capture_output=True, text=True)
        self.assertEqual(done.stdout, "mine Google AI Pro\n", done.stderr)
        with open(limits) as handle:
            self.assertEqual(json.load(handle)["quota"]["gemini-weekly"]["remaining_fraction"], 0.5)


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.path = os.path.join(folder, "antigravity-cli", "settings.json")
        self.hooks = os.path.join(folder, "config", "hooks.json")
        for patch in (mock.patch.object(doctor, "ANTIGRAVITY_SETTINGS", self.path),
                      mock.patch.object(doctor, "ANTIGRAVITY_HOOKS", self.hooks),
                      mock.patch.object(doctor, "command_path", lambda: "/opt/bin/baran")):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, value):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as out:
            json.dump(value, out)

    def read(self):
        with open(self.path) as handle:
            return json.load(handle)

    def test_installs_beside_the_other_settings_and_removes(self):
        self.write({"model": "Gemini"})
        self.assertEqual(doctor.antigravity_state()["state"], "missing")
        doctor.integrate_antigravity(False)
        self.assertEqual(doctor.antigravity_state()["state"], "installed")
        self.assertEqual(self.read()["model"], "Gemini")
        self.assertEqual(self.read()["statusLine"]["command"], "/opt/bin/baran statusline antigravity")
        doctor.integrate_antigravity(True)
        self.assertEqual(self.read(), {"model": "Gemini"})

    def test_hooks_go_beside_other_groups_and_come_out_alone(self):
        os.makedirs(os.path.dirname(self.hooks))
        with open(self.hooks, "w") as out:
            json.dump({"moshi-hook": {"Stop": [], "enabled": True}}, out)
        doctor.integrate_antigravity(False)
        with open(self.hooks) as handle:
            hooks = json.load(handle)
        self.assertEqual(sorted(hooks), ["baran", "moshi-hook"])
        self.assertEqual(hooks["baran"]["Stop"][0]["command"], "/opt/bin/baran push antigravity-hook")
        self.assertEqual(sorted(k for k in hooks["baran"] if k != "enabled"), sorted(doctor.ANTIGRAVITY_EVENTS))
        doctor.integrate_antigravity(True)
        with open(self.hooks) as handle:
            self.assertEqual(json.load(handle), {"moshi-hook": {"Stop": [], "enabled": True}})
        self.assertEqual(doctor.antigravity_state()["state"], "missing")

    def test_the_status_line_alone_from_0_3_23_is_outdated(self):
        self.write({"statusLine": {"type": "command", "command": "/opt/bin/baran statusline antigravity"}})
        self.assertEqual(doctor.antigravity_state()["state"], "outdated")

    def test_someone_elses_line_is_wrapped_and_comes_back(self):
        self.write({"statusLine": {"type": "command", "command": "my-line --flag 'a b'", "padding": 1}})
        doctor.integrate_antigravity(False)
        line = self.read()["statusLine"]
        self.assertEqual(line["command"], """/opt/bin/baran statusline antigravity --wrap 'my-line --flag '"'"'a b'"'"''""")
        self.assertEqual(line["padding"], 1)
        self.assertEqual(doctor.antigravity_state()["state"], "installed")
        doctor.integrate_antigravity(False)
        self.assertEqual(self.read()["statusLine"]["command"], line["command"])
        doctor.integrate_antigravity(True)
        self.assertEqual(self.read()["statusLine"], {"type": "command", "command": "my-line --flag 'a b'", "padding": 1})
        self.assertEqual(doctor.antigravity_state()["state"], "missing")

    def test_a_line_left_alone_by_an_older_baran_is_partial(self):
        self.write({"statusLine": {"type": "command", "command": "my-line"}})
        os.makedirs(os.path.dirname(self.hooks), exist_ok=True)
        with open(self.hooks, "w") as out:
            json.dump({"baran": doctor.antigravity_hooks("/opt/bin/baran")}, out)
        self.assertEqual(doctor.antigravity_state()["state"], "partial")
        doctor.integrate_antigravity(False)
        self.assertEqual(doctor.antigravity_state()["state"], "installed")

    def test_a_line_from_another_install_is_outdated(self):
        self.write({"statusLine": {"type": "command", "command": "/old/baran statusline antigravity"}})
        self.assertEqual(doctor.antigravity_state()["state"], "outdated")
        doctor.integrate_antigravity(False)
        self.assertEqual(doctor.antigravity_state()["state"], "installed")


if __name__ == "__main__":
    unittest.main()
