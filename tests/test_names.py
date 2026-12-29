"""The tool answers to two names, baran and mofuro; hooks always say baran."""
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest

DISPATCHER = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "bin", "baran"))


class NamesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = folder.name
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        for name in ("baran", "mofuro"):
            os.symlink(DISPATCHER, os.path.join(self.bin, name))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("BARAN_") and k != "XDG_CONFIG_HOME"}
        self.env.update(HOME=self.home, PATH=self.bin + os.pathsep + os.path.dirname(sys.executable) + ":/usr/bin:/bin")

    def run_as(self, name, *arguments):
        return subprocess.run([os.path.join(self.bin, name), *arguments], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def claude_commands(self):
        with open(os.path.join(self.home, ".claude", "settings.json"), encoding="utf-8") as handle:
            settings = json.load(handle)
        hooks = [h["command"] for entries in settings["hooks"].values() for e in entries for h in e["hooks"]]
        return hooks, settings["statusLine"]["command"]

    def test_both_names_print_the_same_version(self):
        self.assertEqual(self.run_as("mofuro", "--version").stdout, self.run_as("baran", "--version").stdout)
        self.assertRegex(self.run_as("mofuro", "--version").stdout, r"^baran \d")

    def test_a_subcommand_runs_the_same_through_both_names(self):
        for arguments in (["settings"], ["doctor", "--help"]):
            baran, mofuro = self.run_as("baran", *arguments), self.run_as("mofuro", *arguments)
            self.assertEqual((mofuro.returncode, mofuro.stdout), (baran.returncode, baran.stdout))

    def test_hooks_written_through_mofuro_still_call_baran(self):
        done = self.run_as("mofuro", "integrate", "claude")
        self.assertEqual(done.returncode, 0, done.stderr)
        hooks, line = self.claude_commands()
        baran = os.path.join(self.bin, "baran")
        self.assertTrue(hooks)
        self.assertEqual(set(hooks), {f"{baran} push claude-hook"})
        self.assertEqual(line, f"{baran} statusline")
        self.assertIn("claude: installed", done.stdout)

    def test_hooks_written_through_baran_are_unchanged(self):
        self.assertEqual(self.run_as("baran", "integrate", "claude").returncode, 0)
        hooks, line = self.claude_commands()
        baran = os.path.join(self.bin, "baran")
        self.assertEqual(set(hooks), {f"{baran} push claude-hook"})
        self.assertEqual(line, f"{baran} statusline")

    def test_an_inherited_mofuro_baran_bin_is_not_written_into_hooks(self):
        self.env["BARAN_BIN"] = os.path.join(self.bin, "mofuro")
        self.assertEqual(self.run_as("mofuro", "integrate", "claude").returncode, 0)
        hooks, line = self.claude_commands()
        baran = os.path.join(self.bin, "baran")
        self.assertEqual(set(hooks), {f"{baran} push claude-hook"})
        self.assertEqual(line, f"{baran} statusline")

    def test_mofuro_alone_falls_back_to_the_dispatcher(self):
        os.remove(os.path.join(self.bin, "baran"))
        self.assertEqual(self.run_as("mofuro", "integrate", "claude").returncode, 0)
        hooks, line = self.claude_commands()
        self.assertEqual(set(hooks), {f"{DISPATCHER} push claude-hook"})
        self.assertEqual(line, f"{DISPATCHER} statusline")

    def install(self, extra):
        root = os.path.dirname(os.path.dirname(DISPATCHER))
        archive = os.path.join(self.home, "host.tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            for name in ("bin", "libexec", "install.sh"):
                tar.add(os.path.join(root, name), arcname="baran-host-main/" + name)
        env = dict(self.env, BARAN_ARCHIVE="file://" + archive, BARAN_EXTRA_BINS=extra,
                   PATH=extra + os.pathsep + self.env["PATH"])
        done = subprocess.run(["sh", os.path.join(root, "install.sh")], env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Installed baran ", done.stdout)
        return os.path.join(self.home, ".local", "share", "baran", "bin", "baran")

    def test_install_sh_links_both_names(self):
        extra = os.path.join(self.home, "extra")
        os.makedirs(extra)
        target = self.install(extra)
        for folder in (os.path.join(self.home, ".local", "bin"), extra):
            for name in ("baran", "mofuro"):
                self.assertEqual(os.readlink(os.path.join(folder, name)), target)

    def test_install_sh_leaves_a_brew_install_alone(self):
        extra = os.path.join(self.home, "extra")
        os.makedirs(extra)
        brew = os.path.join(self.home, "Cellar-baran")
        open(brew, "w").close()
        for name in ("baran", "mofuro"):
            os.symlink(brew, os.path.join(extra, name))
        target = self.install(extra)
        for name in ("baran", "mofuro"):
            self.assertEqual(os.readlink(os.path.join(extra, name)), brew)
            self.assertEqual(os.readlink(os.path.join(self.home, ".local", "bin", name)), target)

    def test_install_sh_leaves_a_foreign_mofuro_alone(self):
        extra = os.path.join(self.home, "extra")
        local = os.path.join(self.home, ".local", "bin")
        os.makedirs(extra)
        os.makedirs(local)
        with open(os.path.join(local, "mofuro"), "w") as handle:
            handle.write("foreign")
        os.symlink(os.path.join(self.home, "gone"), os.path.join(extra, "mofuro"))
        target = self.install(extra)
        with open(os.path.join(local, "mofuro")) as handle:
            self.assertEqual(handle.read(), "foreign")
        self.assertEqual(os.readlink(os.path.join(extra, "mofuro")), os.path.join(self.home, "gone"))
        for folder in (local, extra):
            self.assertEqual(os.readlink(os.path.join(folder, "baran")), target)


if __name__ == "__main__":
    unittest.main()
