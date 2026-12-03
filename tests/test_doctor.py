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
            stack.enter_context(mock.patch.object(doctor, "tool", side_effect=
                                                 lambda name: "/bin/hc" if name == "hc" else None))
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


class TmuxDoctorTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.binary = os.path.join(self.folder.name, "tmux")
        self.log = os.path.join(self.folder.name, "calls")
        with open(self.binary, "w") as out:
            out.write('''#!/bin/sh
printf '%s\\n' "$*" >> "$TMUX_TEST_LOG"
case "$*" in
  -V) printf '%s\\n' "$TMUX_TEST_VERSION"; exit "${TMUX_TEST_VERSION_EXIT:-0}" ;;
  '-L default list-sessions -F #{session_id}')
    if [ "$TMUX_TEST_SERVER" = running ]; then
      printf '$0\\n$1\\n'
    else
      printf '%s\\n' "${TMUX_TEST_ERROR:-no server running on /tmp/default}" >&2
      exit 1
    fi ;;
  *) exit 99 ;;
esac
''')
        os.chmod(self.binary, 0o755)
        self.real_tool = doctor.tool
        for patch in (mock.patch.dict(os.environ, {
                "HOME": self.folder.name, "PATH": self.folder.name, "TMUX": "/tmp/other,123,0",
                "TMUX_TEST_LOG": self.log, "TMUX_TEST_VERSION": "tmux 3.7b", "TMUX_TEST_SERVER": "stopped"}),
                mock.patch.object(doctor, "tool", side_effect=lambda name: doctor.shutil.which(name)),
                mock.patch.object(doctor, "latest", return_value=None),
                mock.patch.object(doctor, "read_json", return_value=None),
                mock.patch.object(doctor.settings, "load", return_value={})):
            patch.start()
            self.addCleanup(patch.stop)
        for name in ["claude_state", "codex_state", "hermes_state", "pi_state", "antigravity_state"]:
            patch = mock.patch.object(doctor, name, return_value={"state": "missing", "name": name, "present": False})
            patch.start()
            self.addCleanup(patch.stop)

    def output(self, arguments=()):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(doctor.doctor(list(arguments)), 0)
        return output.getvalue()

    def test_absent(self):
        os.remove(self.binary)
        status = doctor.tmux_status()
        self.assertEqual(status, {"tmux_installed": False, "tmux_version": None, "tmux_warning": None,
                                  "tmux_server_running": False, "tmux_session_count": 0})
        self.assertFalse(os.path.exists(self.log))
        self.assertNotIn("tmux version unknown", self.output())
        # A missing tmux must not become a failed check: the app counts those as problems.
        self.assertFalse(any(item["id"] == "tmux" for item in doctor.checks()))

    def test_versions_are_preserved_without_spurious_warnings(self):
        for version in ["tmux 3.2a", "tmux next-3.5", "tmux master", "tmux 3.7b",
                        "tmux openbsd-6.8", "tmux openbsd-7.4", "unrecognized"]:
            with self.subTest(version=version), mock.patch.dict(os.environ, {"TMUX_TEST_VERSION": version}):
                status = doctor.tmux_status()
                self.assertEqual(status["tmux_version"], version)
                self.assertIsNone(status["tmux_warning"])
                self.assertIn(version + "\n", self.output())
                self.assertNotIn("warning:", self.output())

    def test_old_version_warns_but_floor_does_not(self):
        for version, warning in [("tmux 3.1c", True), ("tmux next-3.1", True),
                                 ("tmux 3.1-rc", True), ("tmux 3.1-rc2", True),
                                 ("tmux 3.2-rc", False), ("tmux 3.2", False)]:
            with self.subTest(version=version), mock.patch.dict(os.environ, {"TMUX_TEST_VERSION": version}):
                self.assertEqual(bool(doctor.tmux_status()["tmux_warning"]), warning)
                self.assertEqual("warning: tmux 3.2 or newer is required for Baran terminal sessions" in self.output(),
                                 warning)

    def test_running_server_counts_sessions_and_uses_only_read_commands(self):
        with mock.patch.dict(os.environ, {"TMUX_TEST_SERVER": "running"}):
            status = doctor.tmux_status()
        self.assertIs(status["tmux_server_running"], True)
        self.assertEqual(status["tmux_session_count"], 2)
        with open(self.log) as source:
            self.assertEqual(source.read().splitlines(), ["-V", "-L default list-sessions -F #{session_id}"])

    def test_no_server_is_normal_and_not_an_unknown_failure(self):
        for error in ["no server running on /tmp/default", "error connecting to /tmp/default (No such file or directory)"]:
            with self.subTest(error=error), mock.patch.dict(os.environ, {"TMUX_TEST_ERROR": error}):
                status = doctor.tmux_status()
                self.assertIs(status["tmux_server_running"], False)
                self.assertEqual(status["tmux_session_count"], 0)
                self.assertIn("  tmux default server: not running, sessions: 0", self.output())

    def test_failed_probe_does_not_claim_no_server(self):
        with mock.patch.dict(os.environ, {"TMUX_TEST_ERROR": "Permission denied"}):
            status = doctor.tmux_status()
            self.assertIsNone(status["tmux_server_running"])
            self.assertIsNone(status["tmux_session_count"])
            self.assertIn("  tmux default server: status unknown", self.output())

    def test_failed_version_still_reports_installed_and_probes_server(self):
        with mock.patch.dict(os.environ, {"TMUX_TEST_VERSION_EXIT": "1", "TMUX_TEST_SERVER": "running"}):
            status = doctor.tmux_status()
            self.assertTrue(status["tmux_installed"])
            self.assertIsNone(status["tmux_version"])
            self.assertTrue(status["tmux_server_running"])
            self.assertIn("tmux version unknown", self.output())

    def test_timeouts_and_missing_executable_are_unknown(self):
        for error in [subprocess.TimeoutExpired("tmux", 3), FileNotFoundError("tmux")]:
            with self.subTest(error=error), mock.patch.object(doctor.subprocess, "run", side_effect=error) as run:
                status = doctor.tmux_status()
                self.assertTrue(status["tmux_installed"])
                self.assertIsNone(status["tmux_version"])
                self.assertIsNone(status["tmux_server_running"])
                self.assertIsNone(status["tmux_session_count"])
                if isinstance(error, subprocess.TimeoutExpired):
                    run.assert_called_once_with([self.binary, "-V"], capture_output=True, text=True, timeout=3)

    def test_tmux_is_found_in_extra_directory_with_minimal_path(self):
        directory = os.path.join(self.folder.name, ".local", "bin")
        os.makedirs(directory)
        os.rename(self.binary, os.path.join(directory, "tmux"))
        with mock.patch.object(doctor, "tool", side_effect=self.real_tool):
            self.assertEqual(doctor.tmux_status()["tmux_version"], "tmux 3.7b")

    def test_tmux_only_summary_and_json_preserve_legacy_herdr_check(self):
        output = self.output()
        self.assertIn("Terminal sessions: available (tmux)", output)
        self.assertIn("  --   herdr: Not installed: tmux sessions only", output)
        self.assertNotIn("a plain terminal only", output)
        self.assertNotIn("  ok   tmux:", output)
        data = json.loads(self.output(["--json"]))
        self.assertIsNone(data["hc_version"])
        self.assertFalse(any(item["id"] == "tmux" for item in data["checks"]))
        self.assertIs(data["tmux_installed"], True)
        self.assertEqual(data["tmux_version"], "tmux 3.7b")
        self.assertIsNone(data["tmux_warning"])
        self.assertIs(data["tmux_server_running"], False)
        self.assertEqual(data["tmux_session_count"], 0)
        self.assertEqual(next(item for item in data["checks"] if item["id"] == "herdr"), {
            "id": "herdr", "title": "herdr", "ok": False,
            "detail": "Не встановлено: лише звичайний термінал", "fix": "herdr"})
        with mock.patch.dict(os.environ, {"TMUX_TEST_SERVER": "running"}):
            data = json.loads(self.output(["--json"]))
        self.assertIs(data["tmux_server_running"], True)
        self.assertEqual(data["tmux_session_count"], 2)

    def test_existing_herdr_and_core_lines_are_unchanged(self):
        for herdr, hc, detail in [(True, False, "Sessions, sidebar and chat"),
                                  (False, True, "herdr-core: terminals, sidebar and chat"),
                                  (True, True, "Sessions, sidebar and chat; herdr-core too")]:
            def tool(name):
                return "/stub/" + name if (name == "herdr" and herdr) or (name == "hc" and hc) else doctor.shutil.which(name)
            with self.subTest(herdr=herdr, hc=hc), mock.patch.object(doctor, "tool", side_effect=tool), \
                    mock.patch.object(doctor, "hc_version", return_value="0.1.23" if hc else None):
                output = self.output()
                self.assertIn("  ok   herdr: " + detail + "\n", output)
                self.assertEqual("hc 0.1.23\n" in output, hc)
                backends = (["herdr"] if herdr else []) + (["herdr-core"] if hc else []) + ["tmux"]
                self.assertIn("Terminal sessions: available (" + ", ".join(backends) + ")\n", output)


class CodexIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.hooks = os.path.join(self.folder.name, "hooks.json")
        self.config = os.path.join(self.folder.name, "config.toml")
        for patch in (mock.patch.object(doctor, "CODEX_HOOKS", self.hooks),
                      mock.patch.object(doctor, "CODEX_CONFIG", self.config),
                      mock.patch.object(doctor, "command_path", return_value="/bin/baran"),
                      mock.patch.object(doctor.shutil, "which", return_value="/bin/codex")):
            patch.start()
            self.addCleanup(patch.stop)

    def cli(self, version):
        return mock.patch.object(doctor.subprocess, "run", return_value=
                                 subprocess.CompletedProcess([], 0, stdout="codex-cli " + version + "\n"))

    def test_supported_events_follow_installed_cli_version(self):
        for version, extra in (("0.115.0", []), ("0.116.0", ["UserPromptSubmit"]),
                               ("0.117.0", ["UserPromptSubmit", "PostToolUse"]),
                               ("0.167.2", ["UserPromptSubmit", "PostToolUse"]),
                               ("0.117.0-alpha.1", []), ("unrecognized", [])):
            with self.subTest(version=version), self.cli(version):
                self.assertEqual(doctor.codex_events(), list(doctor.CODEX_EVENTS) + extra)
        with mock.patch.object(doctor.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(doctor.codex_events(), list(doctor.CODEX_EVENTS))
        with mock.patch.object(doctor.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 3)):
            self.assertEqual(doctor.codex_events(), list(doctor.CODEX_EVENTS))
        with mock.patch.object(doctor, "tool", return_value=None), \
                mock.patch.object(doctor.subprocess, "run") as run:
            self.assertEqual(doctor.codex_events(), list(doctor.CODEX_EVENTS))
            run.assert_not_called()

    def test_unknown_version_preserves_installed_clear_hooks(self):
        with self.cli("0.167.2"):
            doctor.integrate_codex(False)
        installed = doctor.read_json(self.hooks)
        for outcome in (self.cli("unrecognized"), self.cli("0.117.0-alpha.1"),
                        mock.patch.object(doctor.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 3)),
                        mock.patch.object(doctor, "tool", return_value=None)):
            with outcome:
                self.assertEqual(doctor.codex_state()["state"], "installed")
                doctor.integrate_codex(False)
                self.assertEqual(doctor.read_json(self.hooks), installed)

    def test_codex_is_found_with_tool_helper(self):
        with mock.patch.object(doctor, "tool", return_value="/opt/homebrew/bin/codex") as tool, self.cli("0.117.0"):
            self.assertIn("PostToolUse", doctor.codex_events())
            tool.assert_called_once_with("codex")

    def test_reinstall_preserves_positions_and_foreign_hooks(self):
        before = {"hooks": [{"type": "command", "command": "before"}]}
        ours = {"hooks": [{"type": "command", "command": "/old/baran push codex-hook"}]}
        after = {"hooks": [{"type": "command", "command": "after"}]}
        with open(self.hooks, "w") as out:
            json.dump({"hooks": {"Stop": [before, ours, after]}}, out)
        with self.cli("0.117.0"):
            doctor.integrate_codex(False)
            installed = doctor.read_json(self.hooks)
            doctor.integrate_codex(False)
        self.assertEqual(doctor.read_json(self.hooks), installed)
        entries = installed["hooks"]["Stop"]
        self.assertEqual((entries[0], entries[2]), (before, after))
        self.assertEqual(entries[1]["hooks"][0]["command"], "/bin/baran push codex-hook")
        self.assertEqual(entries[1]["hooks"][0]["timeout"], 15)

    def test_atomic_write_failure_preserves_original(self):
        with open(self.hooks, "w") as out:
            out.write("original")
        with mock.patch.object(doctor.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                doctor.atomic_write(self.hooks, "replacement")
        with open(self.hooks) as source:
            self.assertEqual(source.read(), "original")
        self.assertEqual(os.listdir(self.folder.name), ["hooks.json"])

    def test_removal_keeps_other_commands_in_a_shared_entry(self):
        other = {"type": "command", "command": "other-hook"}
        with open(self.hooks, "w") as out:
            json.dump({"hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [
                other, {"type": "command", "command": "/old/baran push codex-hook"}]}]}}, out)
        doctor.integrate_codex(True)
        self.assertEqual(doctor.read_json(self.hooks)["hooks"], {
            "PostToolUse": [{"matcher": "Bash", "hooks": [other]}]})

    def test_install_upgrade_doctor_reinstall_downgrade_remove(self):
        other = {"hooks": [{"type": "command", "command": "other-hook"}]}
        with open(self.hooks, "w") as out:
            json.dump({"other": True, "hooks": {"Stop": [other], "UserPromptSubmit": [other]}}, out)
        with self.cli("0.115.0"):
            doctor.integrate_codex(False)
            self.assertEqual(doctor.codex_state()["state"], "installed")
        with self.cli("0.167.2"):
            self.assertEqual(doctor.codex_state()["state"], "outdated")
            doctor.integrate_codex(False)
            installed = doctor.read_json(self.hooks)
            self.assertEqual(doctor.codex_state()["state"], "installed")
            doctor.integrate_codex(False)
            self.assertEqual(doctor.read_json(self.hooks), installed)
            self.assertTrue(installed["other"])
            self.assertEqual(installed["hooks"]["Stop"][0], other)
            self.assertEqual(installed["hooks"]["UserPromptSubmit"][0], other)
            # Duplicate/misplaced hooks must not masquerade as a complete setup.
            broken = json.loads(json.dumps(installed))
            broken["hooks"]["PostToolUse"] = []
            broken["hooks"]["Stop"].append(installed["hooks"]["UserPromptSubmit"][-1])
            with open(self.hooks, "w") as out:
                json.dump(broken, out)
            self.assertEqual(doctor.codex_state()["state"], "outdated")
            doctor.integrate_codex(False)
            self.assertEqual(doctor.codex_state()["state"], "installed")
        with self.cli("0.115.0"):
            doctor.integrate_codex(False)
            self.assertNotIn("PostToolUse", doctor.read_json(self.hooks)["hooks"])
            self.assertEqual(doctor.read_json(self.hooks)["hooks"]["UserPromptSubmit"], [other])
            self.assertEqual(doctor.codex_state()["state"], "installed")
        with self.cli("0.167.2"):
            doctor.integrate_codex(False)
            doctor.integrate_codex(True)
            self.assertEqual(doctor.codex_state()["state"], "missing")
            self.assertEqual(doctor.read_json(self.hooks)["hooks"], {"Stop": [other], "UserPromptSubmit": [other]})


class HermesIntegrationTest(unittest.TestCase):
    def test_upgrade_and_reinstall_refresh_the_plugin_and_doctor(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(doctor, "HERMES_PLUGIN", folder), \
                mock.patch.object(doctor, "hermes_cli", return_value="/bin/hermes"), \
                mock.patch.object(doctor, "hermes_enabled", return_value=True), \
                mock.patch.object(doctor, "command_path", return_value="/bin/baran"), \
                mock.patch.object(doctor.subprocess, "run") as run:
            with open(os.path.join(folder, "__init__.py"), "w") as out:
                out.write("old plugin")
            self.assertEqual(doctor.hermes_state()["state"], "outdated")
            for _ in range(2):
                doctor.integrate_hermes(False)
                self.assertEqual(doctor.hermes_state()["state"], "installed")
                with open(os.path.join(folder, "__init__.py")) as installed:
                    text = installed.read()
                self.assertIn('BARAN = "/bin/baran"', text)
                self.assertIn("post_approval_response", text)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
