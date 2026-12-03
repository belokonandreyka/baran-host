"""python3 -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "libexec"))
import doctor  # noqa: E402


class StatusLineTest(unittest.TestCase):
    def test_a_script_that_runs_baran_statusline_counts_as_ours(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as script:
            script.write("#!/bin/sh\nprintf '%s' \"$IN\" | /opt/homebrew/bin/baran statusline >/dev/null\n")
        self.addCleanup(os.remove, script.name)
        self.assertTrue(doctor.calls_baran_statusline(script.name))
        self.assertTrue(doctor.calls_baran_statusline(f"'{script.name}' --compact"))

    def test_other_lines_do_not(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as script:
            script.write("#!/bin/sh\necho hi\n")
        self.addCleanup(os.remove, script.name)
        self.assertFalse(doctor.calls_baran_statusline(script.name))
        self.assertFalse(doctor.calls_baran_statusline("npx ccstatusline"))
        self.assertFalse(doctor.calls_baran_statusline(""))


class EnglishTest(unittest.TestCase):
    def test_the_terminal_report_has_no_ukrainian_left(self):
        import re
        source = open(doctor.__file__, encoding="utf-8").read()
        checks = source[source.index("def checks("):source.index("def claude_state(")]
        texts = [t for t in re.findall(r'"([^"]*)"', checks) if re.search("[а-яіїє]", t, re.I)]
        self.assertGreater(len(texts), 10)
        for text in texts:
            text = re.sub(r": (\{.*\})?$", "", text)
            self.assertNotRegex(doctor.english(text), "[а-яіїєА-ЯІЇЄ]", text)

    def test_lists_and_counts_keep_their_values(self):
        self.assertEqual(doctor.english("Зареєстровано пристроїв: 2"), "Devices registered: 2")
        self.assertEqual(doctor.english("Бракує: openssl, curl з HTTP/2"), "Missing: openssl, curl with HTTP/2")
        self.assertEqual(doctor.english("herdr"), "herdr")


class CoreVersionTest(unittest.TestCase):
    def test_absent_hc_does_not_run(self):
        with mock.patch.object(doctor, "tool", return_value=None), \
                mock.patch.object(doctor.subprocess, "run") as run:
            self.assertIsNone(doctor.hc_version())
            run.assert_not_called()

    def test_new_old_and_broken_versions(self):
        for output, expected in [("hc 0.1.23\n", "0.1.23"), ("hc v0.1.18\nextra", "0.1.18"),
                                 ("hc 0.1.23 (abc123)", "0.1.23"), ("broken", None),
                                 ("hc version 0.2.0 extra", None), ("error: core requires 0.1.20", None),
                                 ("error: hc 0.1.23", None), ("hc 0.1.23-dev", None),
                                 ("hc 0.1.23+x", None), ("hc 0.1.23rc1", None),
                                 ("hc 0.1", None), ("hc 0.1.23.4", None)]:
            with self.subTest(output=output), \
                    mock.patch.object(doctor.shutil, "which", return_value="/bin/hc"), \
                    mock.patch.object(doctor.subprocess, "run", return_value=
                                      subprocess.CompletedProcess([], 0, stdout=output)) as run:
                self.assertEqual(doctor.hc_version(), expected)
                run.assert_called_once_with(["/bin/hc", "--version"], capture_output=True, text=True, timeout=3)

    def test_hc_in_extra_directory_is_found(self):
        path = os.path.expanduser("~/.local/bin/hc")
        with mock.patch.object(doctor.shutil, "which", return_value=None), \
                mock.patch.object(doctor.os.path, "exists", side_effect=lambda candidate: candidate == path), \
                mock.patch.object(doctor.subprocess, "run", return_value=
                                  subprocess.CompletedProcess([], 0, stdout="hc 0.1.23")) as run:
            self.assertEqual(doctor.hc_version(), "0.1.23")
            run.assert_called_once_with([path, "--version"], capture_output=True, text=True, timeout=3)

    def test_absent_hc_has_no_terminal_line(self):
        data = {"version": "1.0.0", "latest": None, "hc_version": None,
                "checks": [], "integrations": []}
        with mock.patch.object(doctor, "report", return_value=data), \
                mock.patch.object(doctor, "tool", return_value=None):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(doctor.doctor([]), 0)
            self.assertFalse(any(line.startswith("hc") for line in output.getvalue().splitlines()))

    def test_failed_command_is_unknown(self):
        with mock.patch.object(doctor.shutil, "which", return_value="/bin/hc"), \
                mock.patch.object(doctor.subprocess, "run", return_value=
                                  subprocess.CompletedProcess([], 1, stdout="hc 0.1.23")):
            self.assertIsNone(doctor.hc_version())
        for error in [subprocess.TimeoutExpired("hc", 3), FileNotFoundError("hc")]:
            with self.subTest(error=error), \
                    mock.patch.object(doctor.shutil, "which", return_value="/bin/hc"), \
                    mock.patch.object(doctor.subprocess, "run", side_effect=error):
                self.assertIsNone(doctor.hc_version())

    def test_report_adds_version_without_changing_checks(self):
        checks = [{"id": "herdr", "title": "herdr", "ok": True, "detail": "herdr", "fix": None}]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(doctor, "latest", return_value=None))
            stack.enter_context(mock.patch.object(doctor, "tool", return_value="/bin/hc"))
            stack.enter_context(mock.patch.object(doctor, "checks", return_value=checks))
            for name in ["claude_state", "codex_state", "hermes_state", "pi_state", "antigravity_state"]:
                stack.enter_context(mock.patch.object(doctor, name, return_value={}))
            stack.enter_context(mock.patch.object(doctor.settings, "load", return_value={}))
            for core_version in [None, "0.1.18", "0.1.23"]:
                with self.subTest(version=core_version), \
                        mock.patch.object(doctor, "hc_version", return_value=core_version):
                    data = doctor.report()
                    self.assertEqual(data["hc_version"], core_version)
                    self.assertEqual(data["version"], doctor.version())
                    self.assertEqual(data["checks"], checks)
                    data["integrations"] = []
                    with mock.patch.object(doctor, "report", return_value=data):
                        output = io.StringIO()
                        with contextlib.redirect_stdout(output):
                            self.assertEqual(doctor.doctor([]), 0)
                        self.assertEqual("warning:" in output.getvalue(), core_version == "0.1.18")
                        self.assertIn("hc " + (core_version or "version unknown"), output.getvalue())
                        output = io.StringIO()
                        with contextlib.redirect_stdout(output):
                            self.assertEqual(doctor.doctor(["--json"]), 0)
                        self.assertEqual(json.loads(output.getvalue())["hc_version"], core_version)


if __name__ == "__main__":
    unittest.main()
