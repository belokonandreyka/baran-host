"""python3 -m unittest discover -s tests"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.join(os.path.dirname(__file__), "..", "libexec")
SCRIPT = os.path.join(HERE, "antigravity-statusline.py")
spec = importlib.util.spec_from_file_location("antigravity_statusline_context", SCRIPT)
statusline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(statusline)

ID = "0a1b2c3d-1111-2222-3333-444455556666"
SAMPLE = {
    "session_id": ID,
    "model": {"display_name": "Gemini 4 Neon (High)", "id": "secret-model-id"},
    "plan_tier": "Google AI Pro",
    "cwd": "/Users/someone/secret-project",
    "workspace": {"current_dir": "/Users/someone/secret-project"},
    "conversation_title": "Secret title",
    "last_message": "Secret reply text",
    "context_window": {"total_input_tokens": 76860, "context_window_size": 1048576, "used_percentage": 7.33,
                       "remaining_percentage": 92.67, "current_usage": {"note": "Secret usage"}},
}
NOW = float(int(time.time()))


def other(number):
    return "%08x-1111-2222-3333-444455556666" % number


def sample(**window):
    return dict(SAMPLE, context_window=dict(SAMPLE["context_window"], **window))


class ContextRecordTest(unittest.TestCase):
    def setUp(self):
        self.folder = os.path.join(tempfile.mkdtemp(), "baran", "agy-context")

    def names(self):
        return sorted(os.listdir(self.folder)) if os.path.isdir(self.folder) else []

    def test_the_record_holds_the_two_numbers_and_nothing_else(self):
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), [ID + ".json"])
        with open(os.path.join(self.folder, ID + ".json")) as handle:
            text = handle.read()
        record = json.loads(text)
        self.assertEqual(set(record), {"v", "id", "used_percentage", "context_window_size", "ts"})
        self.assertEqual(record, {"v": 1, "id": ID, "used_percentage": 7.33, "context_window_size": 1048576, "ts": NOW})
        for leaked in ("Secret", "secret", "Gemini", "Google", "76860", "92.67", "someone"):
            self.assertNotIn(leaked, text)

    def test_only_the_user_reads_the_folder_and_the_file(self):
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.folder, ID + ".json")).st_mode), 0o600)

    def test_a_folder_open_to_others_is_closed(self):
        os.makedirs(self.folder)
        os.chmod(self.folder, 0o755)
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)

    def test_the_record_appears_whole_or_not_at_all(self):
        statusline.keep_context(SAMPLE, self.folder, NOW)
        seen = []
        replace = os.replace

        def watched(source, target, src_dir_fd, dst_dir_fd):
            # Before the swap the old record is still whole, and the new one is complete beside it.
            for name in (target, source):
                self.assertEqual(os.path.basename(name), name)
                with open(os.path.join(self.folder, name)) as handle:
                    seen.append(json.load(handle)["used_percentage"])
            self.assertEqual(src_dir_fd, dst_dir_fd)
            self.assertTrue(os.path.samestat(os.fstat(src_dir_fd), os.stat(self.folder)))
            replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        with mock.patch.object(statusline.os, "replace", watched):
            statusline.keep_context(sample(used_percentage=50), self.folder, NOW + 1)
        self.assertEqual(seen, [7.33, 50])
        self.assertEqual(self.names(), [ID + ".json"])

    def test_a_write_that_fails_half_way_leaves_the_old_record_and_no_temporary_file(self):
        statusline.keep_context(SAMPLE, self.folder, NOW)
        with mock.patch.object(statusline.json, "dump", side_effect=OSError("disk full")):
            statusline.keep_context(sample(used_percentage=50), self.folder, NOW + 1)
        self.assertEqual(self.names(), [ID + ".json"])
        with open(os.path.join(self.folder, ID + ".json")) as handle:
            self.assertEqual(json.load(handle)["used_percentage"], 7.33)

    def test_a_name_that_is_not_a_conversation_id_writes_nothing(self):
        for name in (None, "", 7, "../../x", ID + "/..", ID.upper(), ID[:-1], ID + "0", " " + ID, ID + "\n",
                     "a/" + ID[2:], "." * 36):
            statusline.keep_context(dict(SAMPLE, session_id=name), self.folder, NOW)
            self.assertEqual(self.names(), [], repr(name))
        self.assertFalse(os.path.exists(self.folder))

    def test_numbers_not_to_trust_write_nothing_and_leave_the_record(self):
        statusline.keep_context(SAMPLE, self.folder, NOW)
        nan, infinity = float("nan"), float("inf")
        broken = [sample(used_percentage=v) for v in (None, "7", True, -0.1, 100.1, nan, infinity, [7])]
        broken += [sample(context_window_size=v) for v in (None, "1048576", True, 0, -1, 0.5, nan, infinity, 10 ** 9 + 1)]
        broken += [dict(SAMPLE, context_window=None), dict(SAMPLE, context_window=[]), {}]
        missing = dict(SAMPLE["context_window"])
        del missing["used_percentage"]
        broken.append(dict(SAMPLE, context_window=missing))
        for data in broken:
            statusline.keep_context(data, self.folder, NOW + 5)
            with open(os.path.join(self.folder, ID + ".json")) as handle:
                self.assertEqual(json.load(handle)["ts"], NOW, data.get("context_window"))
        self.assertEqual(self.names(), [ID + ".json"])

    def test_the_edges_of_the_numbers_are_kept(self):
        for used, size in ((0, 1), (100, 10 ** 9), (12.5, 200000.0)):
            statusline.keep_context(sample(used_percentage=used, context_window_size=size), self.folder, NOW)
            with open(os.path.join(self.folder, ID + ".json")) as handle:
                record = json.load(handle)
            self.assertEqual((record["used_percentage"], record["context_window_size"]), (used, int(size)))
            self.assertIs(type(record["context_window_size"]), int)

    def plant(self, name, age):
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        path = os.path.join(self.folder, name)
        with open(path, "w") as out:
            out.write("{}")
        os.utime(path, (NOW - age, NOW - age))

    def test_no_more_than_two_hundred_records_stay(self):
        for number in range(1, 206):
            self.plant(other(number) + ".json", number * 60)
        statusline.keep_context(SAMPLE, self.folder, NOW)
        names = self.names()
        self.assertEqual(len(names), 200)
        self.assertIn(ID + ".json", names)
        # The newest stay: 199 planted ones beside the one just written.
        self.assertIn(other(199) + ".json", names)
        self.assertNotIn(other(200) + ".json", names)

    def test_records_older_than_thirty_days_go(self):
        day = 86400
        self.plant(other(1) + ".json", 29 * day)
        self.plant(other(2) + ".json", 31 * day)
        self.plant("." + other(3) + ".00000000000000a1.tmp", 3600)
        self.plant("." + other(4) + ".00000000000000a2.tmp", 5)
        self.plant("notes.txt", 400 * day)
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), sorted(["." + other(4) + ".00000000000000a2.tmp", ID + ".json",
                                               other(1) + ".json", "notes.txt"]))

    def test_nothing_but_its_own_records_and_temporary_files_is_ever_removed(self):
        old = 400 * 86400
        foreign = ["x.tmp", "notes.json", ".x.tmp", "." + other(3) + ".tmp", "." + other(3) + ".1.tmp",
                   "." + other(3) + ".00000000000000A1.tmp", "ABCDEF00-1111-2222-3333-444455556666.json", other(3) + ".json.bak",
                   "a" + other(3) + ".json", other(3)[1:] + ".json"]
        for name in foreign:
            self.plant(name, old)
        # A folder under a record's name is not a record.
        os.mkdir(os.path.join(self.folder, other(5) + ".json"))
        os.utime(os.path.join(self.folder, other(5) + ".json"), (NOW - old, NOW - old))
        self.plant(other(6) + ".json", old)
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), sorted(foreign + [other(5) + ".json", ID + ".json"]))

    def test_a_temporary_file_already_there_is_never_written_into(self):
        os.makedirs(self.folder, mode=0o700)
        taken = "." + ID + ".00000000000000aa.tmp"
        path = os.path.join(self.folder, taken)
        with open(path, "w") as out:
            out.write("theirs")
        os.chmod(path, 0o644)
        with mock.patch.object(statusline, "temporary_name", return_value=taken):
            statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), [taken])
        with open(path) as handle:
            self.assertEqual(handle.read(), "theirs")
        # The name is not one to guess, and the next redraw writes under another.
        self.assertNotEqual(statusline.temporary_name(ID), statusline.temporary_name(ID))
        self.assertTrue(statusline.TEMPORARY.match(statusline.temporary_name(ID)))
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), sorted([taken, ID + ".json"]))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.folder, ID + ".json")).st_mode), 0o600)

    def test_the_record_is_closed_to_others_whatever_the_umask(self):
        before = os.umask(0)
        self.addCleanup(os.umask, before)
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.folder, ID + ".json")).st_mode), 0o600)

    def test_a_link_where_the_folder_should_be_gets_nothing(self):
        real = tempfile.mkdtemp()
        os.makedirs(os.path.dirname(self.folder))
        os.symlink(real, self.folder)
        statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(os.listdir(real), [])
        self.assertTrue(os.path.islink(self.folder))
        self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o700)

    def test_the_folder_is_checked_and_closed_through_its_descriptor(self):
        os.makedirs(self.folder)
        os.chmod(self.folder, 0o777)
        with mock.patch.object(statusline.os, "chmod", side_effect=AssertionError("by path")), \
                mock.patch.object(statusline.os, "fchmod", wraps=os.fchmod) as closed:
            statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertIs(type(closed.call_args_list[0].args[0]), int)
        self.assertEqual(closed.call_args_list[0].args[1], 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)
        self.assertEqual(self.names(), [ID + ".json"])

    def test_a_folder_that_stays_open_to_others_gets_nothing(self):
        os.makedirs(self.folder)
        os.chmod(self.folder, 0o755)
        with mock.patch.object(statusline.os, "fchmod"):
            statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), [])

    def test_a_folder_of_another_user_gets_nothing(self):
        os.makedirs(self.folder, mode=0o700)
        with mock.patch.object(statusline.os, "geteuid", return_value=os.geteuid() + 1):
            statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(self.names(), [])

    def test_no_descriptor_is_left_open(self):
        opened = []
        real = os.open

        def counted(*arguments, **named):
            opened.append(real(*arguments, **named))
            return opened[-1]

        with mock.patch.object(statusline.os, "open", counted):
            statusline.keep_context(SAMPLE, self.folder, NOW)
            with mock.patch.object(statusline.json, "dump", side_effect=OSError("disk full")):
                statusline.keep_context(SAMPLE, self.folder, NOW)
        self.assertEqual(len(opened), 4)
        for descriptor in opened:
            self.assertRaises(OSError, os.fstat, descriptor)


class HookTest(unittest.TestCase):
    """The whole script, as Antigravity runs it, in a home of its own."""

    def run_hook(self, home, data, *arguments):
        environment = dict(os.environ, HOME=home)
        return subprocess.run([sys.executable, SCRIPT, *arguments], input=json.dumps(data), env=environment,
                              capture_output=True, text=True)

    def test_the_hook_writes_the_record_under_the_users_baran_folder(self):
        home = tempfile.mkdtemp()
        done = self.run_hook(home, SAMPLE)
        self.assertEqual((done.stdout, done.stderr, done.returncode), ("Gemini 4 Neon (High) · ctx 7%\n", "", 0))
        folder = os.path.join(home, ".config", "baran", "agy-context")
        self.assertEqual(os.listdir(folder), [ID + ".json"])
        with open(os.path.join(folder, ID + ".json")) as handle:
            record = json.load(handle)
        self.assertEqual({k: record[k] for k in ("v", "id", "used_percentage", "context_window_size")},
                         {"v": 1, "id": ID, "used_percentage": 7.33, "context_window_size": 1048576})

    def test_a_folder_that_cannot_be_written_changes_nothing_of_the_line(self):
        plain, locked = tempfile.mkdtemp(), tempfile.mkdtemp()
        folder = os.path.join(locked, ".config", "baran", "agy-context")
        os.makedirs(folder)
        os.chmod(folder, 0o500)
        self.addCleanup(os.chmod, folder, 0o700)
        for arguments in ((), ("--wrap", "cat >/dev/null; echo mine")):
            expected, done = self.run_hook(plain, SAMPLE, *arguments), self.run_hook(locked, SAMPLE, *arguments)
            self.assertEqual((done.stdout, done.stderr, done.returncode),
                             (expected.stdout, expected.stderr, expected.returncode))
            self.assertEqual((done.stderr, done.returncode), ("", 0))
        self.assertEqual(os.listdir(folder), [])
        # A file where the folder should be, and no folder at all above it.
        blocked = tempfile.mkdtemp()
        os.makedirs(os.path.join(blocked, ".config"))
        with open(os.path.join(blocked, ".config", "baran"), "w") as out:
            out.write("not a folder")
        done = self.run_hook(blocked, SAMPLE)
        self.assertEqual((done.stdout, done.stderr, done.returncode), ("Gemini 4 Neon (High) · ctx 7%\n", "", 0))

    def test_input_that_is_not_json_still_prints_a_line(self):
        home = tempfile.mkdtemp()
        done = subprocess.run([sys.executable, SCRIPT], input="not json", env=dict(os.environ, HOME=home),
                              capture_output=True, text=True)
        self.assertEqual((done.stdout, done.stderr, done.returncode), ("\n", "", 0))
        self.assertFalse(os.path.exists(os.path.join(home, ".config")))


if __name__ == "__main__":
    unittest.main()
