"""python3 -m unittest discover -s tests"""
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "libexec"))
import push  # noqa: E402


class PushKindTest(unittest.TestCase):
    def test_kind_rides_inside_the_box_only_when_set(self):
        self.assertEqual(json.loads(push.sealed_message("T", "B")), {"t": "T", "b": "B"})
        self.assertEqual(json.loads(push.sealed_message("T", "B", "ask"))["k"], "ask")

    def test_a_question_says_where_it_was_asked(self):
        with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p2", "HERDR_SOCKET_PATH": "/s.sock"}):
            asked = json.loads(push.sealed_message("T", "B", "ask", "HOST-ID"))
            done = json.loads(push.sealed_message("T", "B", None, "HOST-ID"))
        self.assertEqual((asked["h"], asked["p"], asked["s"]), ("HOST-ID", "w1:p2", "/s.sock"))
        self.assertEqual((done["h"], done["p"], done["s"]), ("HOST-ID", "w1:p2", "/s.sock"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("p", json.loads(push.sealed_message("T", "B", "ask", "HOST-ID")))
        # Inside a herdr-core terminal: its address, and "hc" in place of a socket.
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t7"}, clear=True):
            core = json.loads(push.sealed_message("T", "B", "ask", "HOST-ID"))
        self.assertEqual((core["h"], core["p"], core["s"]), ("HOST-ID", "t7", "hc"))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t7", "HERDR_PANE_ID": "w1:p2"}, clear=True):
            self.assertEqual(json.loads(push.sealed_message("T", "B", "ask", "HOST-ID"))["p"], "w1:p2")

    def test_direct_path_marks_questions_time_sensitive(self):
        self.assertNotIn("interruption-level", json.loads(push.direct_payload("T", "B"))["aps"])
        aps = json.loads(push.direct_payload("T", "B", "ask"))["aps"]
        self.assertEqual(aps["interruption-level"], "time-sensitive")

    def test_cli_reads_an_optional_kind(self):
        self.assertEqual(push.split_kind(["--kind", "ask", "T", "B"]), ("ask", ["T", "B"]))
        self.assertEqual(push.split_kind(["T", "B"]), (None, ["T", "B"]))

    def hook(self, function, event, at_the_mac=False, calls=None):
        calls = [] if calls is None else calls
        record = lambda *args, **kw: calls.append((function, args, kw)) or 0  # noqa: E731
        with mock.patch.object(push, "send", side_effect=lambda t, b, only_always=False, kind=None, tool=None, **kwargs:
                                  record(t, b, kind=kind, only_always=only_always)), \
                mock.patch.object(push, "at_the_mac", return_value=at_the_mac), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(event))):
            getattr(push, function)()
        return calls[0][2].get("kind")

    def test_waiting_hooks_send_ask_and_stop_does_not(self):
        ask = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "cwd": "/x",
               "tool_input": {"questions": [{"question": "Which?"}]}}
        self.assertEqual(self.hook("claude_hook", ask), "ask")
        self.assertEqual(self.hook("claude_hook", {"hook_event_name": "PermissionRequest", "cwd": "/x"}), "ask")
        self.assertEqual(self.hook("codex_hook", {"hook_event_name": "PermissionRequest", "cwd": "/x"}), "ask")
        stop = {"hook_event_name": "Stop", "cwd": "/x", "last_assistant_message": "done"}
        self.assertIsNone(self.hook("claude_hook", stop))

    def test_antigravity_stop_waits_for_the_turn_to_be_over(self):
        stop = {"hookEventName": "Stop", "cwd": "/x/weather", "fullyIdle": True, "continuationActive": False}
        calls = []
        self.assertIsNone(self.hook("antigravity_hook", stop, calls=calls))
        self.assertEqual(calls[0][1], ("Antigravity · weather", "Finished and is waiting for you."))
        calls = []
        with mock.patch("sys.stdin", io.StringIO(json.dumps({**stop, "continuationActive": True}))), \
                mock.patch.object(push, "send", side_effect=lambda *a, **k: calls.append(a) or 0):
            push.antigravity_hook()
        self.assertEqual(calls, [])
        self.assertEqual(self.hook("antigravity_hook", {"hookEventName": "PermissionRequest", "cwd": "/x"}), "ask")

    def test_antigravity_going_on_clears(self):
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"hookEventName": "PreInvocation", "cwd": "/x/weather"}))), \
                mock.patch.object(push, "clear", return_value=0) as clear:
            push.antigravity_hook()
        clear.assert_called_once_with("Antigravity · weather")

    def transcript(self, *records):
        import tempfile
        handle = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        handle.write("\n".join(json.dumps(r) for r in records) + "\n")
        handle.close()
        self.addCleanup(os.remove, handle.name)
        return handle.name

    def test_antigravity_question_is_the_last_thing_in_the_conversation(self):
        ask = {"step_index": 9, "type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "ask_question", "args": {"questions": [{"question": "Which?", "options": ["A", "B"]}]}}]}
        old = {"step_index": 3, "type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "\"ask_question\"", "args": json.dumps({"questions": [{"question": "Old?"}]})}]}
        answered = {"step_index": 10, "type": "GENERIC", "status": "DONE"}
        self.assertEqual(push.antigravity_asked(self.transcript(ask)), (9, "Which?"))
        self.assertEqual(push.antigravity_asked(self.transcript(old)), (3, "Old?"))
        self.assertIsNone(push.antigravity_asked(self.transcript(ask, answered)))
        self.assertIsNone(push.antigravity_asked(self.transcript({"type": "PLANNER_RESPONSE", "content": "hi"})))
        self.assertIsNone(push.antigravity_asked("/nope"))

    def test_antigravity_watch_tells_once_and_stops_at_the_marker(self):
        import tempfile
        path = self.transcript({"step_index": 1, "type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "ask_question", "args": {"questions": [{"question": "Which?"}]}}]})
        sent = []
        looks = {"n": 0}

        def sleep(_):
            looks["n"] += 1
            if looks["n"] == 5:
                marker = push.antigravity_marker(path)
                os.makedirs(os.path.dirname(marker), exist_ok=True)
                open(marker, "w").close()
                os.utime(marker, (push.time.time() + 5, push.time.time() + 5))

        with mock.patch.object(push, "BASE", tempfile.mkdtemp()), mock.patch.object(push.time, "sleep", sleep), \
                mock.patch.object(push, "send", side_effect=lambda t, b, kind=None: sent.append((t, b, kind)) or 0):
            push.antigravity_watch(path, "Antigravity · x", limit=60)
        self.assertEqual(sent, [("Antigravity · x", "Asks: Which?", "ask")])
        self.assertEqual(looks["n"], 5)

    def test_antigravity_model_call_starts_a_watch_and_its_end_leaves_the_marker(self):
        import tempfile
        base = tempfile.mkdtemp()
        event = {"hookEventName": "PreInvocation", "cwd": "/x/weather", "transcriptPath": "/t/transcript.jsonl"}
        with mock.patch.object(push, "BASE", base), mock.patch.object(push, "clear", return_value=0), \
                mock.patch.object(push.subprocess, "Popen") as popen, \
                mock.patch("sys.stdin", io.StringIO(json.dumps(event))):
            push.antigravity_hook()
            self.assertEqual(popen.call_args[0][0][2:], ["antigravity-watch", "/t/transcript.jsonl", "Antigravity · weather"])
            self.assertFalse(os.path.exists(push.antigravity_marker("/t/transcript.jsonl")))
        with mock.patch.object(push, "BASE", base), \
                mock.patch("sys.stdin", io.StringIO(json.dumps({**event, "hookEventName": "PostInvocation"}))):
            push.antigravity_hook()
            self.assertTrue(os.path.exists(push.antigravity_marker("/t/transcript.jsonl")))

    def test_questions_are_not_silenced_at_the_mac(self):
        for function in ("claude_hook", "codex_hook"):
            calls = []
            self.hook(function, {"hook_event_name": "PermissionRequest", "cwd": "/x"}, at_the_mac=True, calls=calls)
            self.assertFalse(calls[0][2]["only_always"], function)
        calls = []
        self.hook("codex_hook", {"hook_event_name": "Stop", "cwd": "/x"}, at_the_mac=True, calls=calls)
        self.assertTrue(calls[0][2]["only_always"])


class AsksOnlyTest(unittest.TestCase):
    def test_a_phone_that_wants_only_questions_gets_no_done_push(self):
        devices = [{"relay": "r", "id": "all"}, {"relay": "r", "id": "asks", "asks_only": True}]
        for kind, expected in ((None, ["all"]), ("ask", ["all", "asks"])):
            sent = []
            with mock.patch.object(push, "quiet", return_value=False), \
                    mock.patch.object(push, "remember"), \
                    mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(devices))), \
                    mock.patch.object(push, "send_relayed",
                                      side_effect=lambda d, *a: sent.append(d["id"]) or (True, False)):
                push.send("T", "B", kind=kind)
            self.assertEqual(sent, expected, kind)


class ClearTest(unittest.TestCase):
    """A push leaves a mark; the answer takes it and tells the phones once."""

    def setUp(self):
        import tempfile
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        devices = [{"relay": "https://r", "id": "a", "secret": "s", "key": "AA=="}, {"token": "raw"}]
        with open(os.path.join(self.folder.name, "devices.json"), "w") as out:
            json.dump(devices, out)
        self.cleared = []
        for patch in (mock.patch.object(push, "BASE", self.folder.name),
                      mock.patch.object(push, "quiet", return_value=False),
                      mock.patch.object(push, "send_relayed", return_value=(True, False)),
                      mock.patch.object(push, "clear_relayed", side_effect=lambda d, t: self.cleared.append((d["id"], t))),
                      mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1"})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_only_the_phones_a_push_reached_are_told(self):
        devices = [{"relay": "https://r", "id": "a", "secret": "s", "key": "AA=="},
                   {"relay": "https://r", "id": "q", "secret": "s", "key": "AA==", "asks_only": True}]
        with open(os.path.join(self.folder.name, "devices.json"), "w") as out:
            json.dump(devices, out)
        push.send("pi · x", "Done")
        push.clear("pi · x")
        self.assertEqual(self.cleared, [("a", "pi · x")])
        # A question reaches both; a finished turn before it is not forgotten.
        self.cleared.clear()
        push.send("pi · x", "Done")
        push.send("pi · x", "Asks: Which?", kind="ask")
        push.clear("pi · x")
        self.assertEqual(sorted(self.cleared), [("a", "pi · x"), ("q", "pi · x")])

    def test_nothing_is_sent_when_nothing_waits(self):
        push.clear("Claude · x")
        self.assertEqual(self.cleared, [])

    def test_an_answer_clears_once_and_only_relayed_phones(self):
        push.send("Claude · x", "Asks: Which?", kind="ask")
        push.clear("Claude · x")
        push.clear("Claude · x")
        self.assertEqual(self.cleared, [("a", "Claude · x")])

    def test_another_tool_finishing_leaves_a_permission_request(self):
        push.send("Claude · x", "Needs permission: Bash rm", kind="ask", tool="Bash")
        push.clear("Claude · x", tool="Read")
        self.assertEqual(self.cleared, [])
        push.clear("Claude · x", tool="Bash")
        self.assertEqual(len(self.cleared), 1)

    def test_panes_do_not_clear_each_other(self):
        push.send("Claude · x", "done")
        with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p2"}):
            push.clear("Claude · x")
        self.assertEqual(self.cleared, [])

    def test_claude_hooks_clear(self):
        push.send("Claude · x", "done")
        event = {"hook_event_name": "UserPromptSubmit", "cwd": "/x"}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))):
            self.assertEqual(push.claude_hook(), 0)
        self.assertEqual(self.cleared, [("a", "Claude · x")])

    def test_codex_hooks_clear_the_delivered_push(self):
        for event in ("UserPromptSubmit", "PostToolUse"):
            with self.subTest(event=event):
                self.cleared.clear()
                push.send("Codex · x", "Waiting", kind="ask", tool="Bash")
                payload = {"hook_event_name": event, "cwd": "/x", "tool_name": "Bash"}
                with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                    self.assertEqual(push.codex_hook(), 0)
                    sys.stdin.seek(0)
                    push.codex_hook()
                self.assertEqual(self.cleared, [("a", "Codex · x")])

    def test_codex_permission_keeps_the_tool_until_it_runs(self):
        payload = {"hook_event_name": "PermissionRequest", "cwd": "/x", "tool_name": "Bash"}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            push.codex_hook()
        for tool, count in (("Read", 0), ("Bash", 1)):
            payload.update(hook_event_name="PostToolUse", tool_name=tool)
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                push.codex_hook()
            self.assertEqual(len(self.cleared), count)

    def test_codex_other_panes_and_unknown_events_do_not_clear(self):
        push.send("Codex · x", "Waiting", kind="ask")
        with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p2"}), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(
                    {"hook_event_name": "UserPromptSubmit", "cwd": "/x"}))):
            push.codex_hook()
        for payload in ({"hook_event_name": "FutureEvent"}, [], None):
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                self.assertEqual(push.codex_hook(), 0)
        self.assertEqual(self.cleared, [])

    def test_codex_post_tool_requires_matching_agent(self):
        for sender, finisher, count in (("main", "child", 0), ("main", None, 0),
                                         (None, "child", 0), ("main", "main", 1), (None, None, 1)):
            with self.subTest(sender=sender, finisher=finisher):
                self.cleared.clear()
                push.send("Codex · x", "Waiting", kind="ask", tool="Bash", agent_id=sender)
                payload = {"hook_event_name": "PostToolUse", "cwd": "/x", "tool_name": "Bash", "agent_id": finisher}
                with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                    self.assertEqual(push.codex_hook(), 0)
                self.assertEqual(len(self.cleared), count)

    def test_codex_sessions_outside_herdr_and_legacy_marker(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            payload = {"hook_event_name": "PermissionRequest", "cwd": "/x", "session_id": "one"}
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                push.codex_hook()
            for session, count in (("two", 0), ("one", 1)):
                payload.update(hook_event_name="UserPromptSubmit", session_id=session)
                with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                    push.codex_hook()
                self.assertEqual(len(self.cleared), count)
            push.send("Codex · x", "Legacy")
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                push.codex_hook()
            self.assertEqual(len(self.cleared), 2)

    def test_codex_clear_failure_is_silent_and_successful(self):
        import contextlib
        for event in ("UserPromptSubmit", "PostToolUse"):
            with mock.patch.object(push, "clear", side_effect=ValueError("bad key")), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": event}))), \
                    contextlib.redirect_stdout(io.StringIO()) as output, \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(push.codex_hook(), 0)
                self.assertEqual((output.getvalue(), errors.getvalue()), ("", ""))

    def test_the_clear_box_says_what_it_is(self):
        message = json.loads(push.sealed_message("Claude · x", "", "clear", "HOST"))
        self.assertEqual((message["k"], message["h"], message["p"]), ("clear", "HOST", "w1:p1"))


class NotificationIdTest(unittest.TestCase):
    """`--id` names a push: it rides in the box, is kept with the waiting
    note, and a clear that names another one leaves the newer push alone."""

    def setUp(self):
        import seal
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        with open(os.path.join(self.folder.name, "devices.json"), "w") as out:
            json.dump([{"relay": "https://r", "id": "a", "secret": "s", "key": "AA==", "host": "HOST"}], out)
        self.boxes, self.requests = [], []

        def curl(command, **kwargs):
            self.requests.append(command[-1].rsplit("/", 1)[-1])
            return mock.Mock(stdout="\n200", stderr="", returncode=0)

        for patch in (mock.patch.object(push, "BASE", self.folder.name),
                      mock.patch.object(push, "quiet", return_value=False),
                      mock.patch.object(push, "at_the_mac", return_value=False),
                      mock.patch.object(seal, "seal", side_effect=lambda key, text: self.boxes.append(json.loads(text)) or b"box"),
                      mock.patch.object(push.subprocess, "run", side_effect=curl),
                      mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1", "HERDR_SOCKET_PATH": ""})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_push(self, *words):
        self.assertEqual(push.main(["push.py", *words]), 0)

    def waiting(self):
        folder = os.path.join(self.folder.name, "waiting")
        notes = os.listdir(folder) if os.path.isdir(folder) else []
        self.assertLessEqual(len(notes), 1)
        if not notes:
            return None
        with open(os.path.join(folder, notes[0])) as note:
            return json.load(note)

    def test_send_and_notify_put_the_id_in_the_box_and_in_the_waiting_note(self):
        self.run_push("send", "--id", "form:frm_1", "--kind", "ask", "T", "B")
        self.assertEqual(self.boxes, [{"t": "T", "b": "B", "k": "ask", "n": "form:frm_1", "h": "HOST", "p": "w1:p1"}])
        self.assertEqual(self.waiting()["id"], "form:frm_1")
        self.run_push("send", "--kind", "ask", "--id", "permission:per.2", "T", "B")
        self.assertEqual((self.boxes[-1]["k"], self.boxes[-1]["n"]), ("ask", "permission:per.2"))
        self.run_push("notify", "--id", "done:evt-3", "T", "B")
        self.assertEqual(self.boxes[-1], {"t": "T", "b": "B", "n": "done:evt-3", "h": "HOST", "p": "w1:p1"})
        self.assertEqual(self.waiting()["id"], "done:evt-3")
        self.assertEqual(self.requests, ["push"] * 3)

    def test_without_an_id_nothing_changes(self):
        self.run_push("send", "--id", "form:frm_1", "T", "B")
        self.run_push("send", "--kind", "ask", "T", "B")
        self.assertEqual(self.boxes[-1], {"t": "T", "b": "B", "k": "ask", "h": "HOST", "p": "w1:p1"})
        # The note is the one of the newest push: the older id is gone with it.
        self.assertEqual(sorted(self.waiting()), ["agent_id", "at", "devices", "session_id", "title", "tool"])
        self.run_push("notify", "T", "B")
        self.assertEqual(self.boxes[-1], {"t": "T", "b": "B", "h": "HOST", "p": "w1:p1"})
        # Two words after `send` are a title and a body, whatever they are.
        self.run_push("send", "--id", "x")
        self.assertEqual((self.boxes[-1]["t"], self.boxes[-1]["b"]), ("--id", "x"))
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(push.main(["push.py", "send", "--kind", "ask", "T"]), 2)
            self.assertEqual(push.main(["push.py", "clear", "--id", "x"]), 2)
            self.assertEqual(push.main(["push.py", "clear", "--kind", "ask", "T"]), 2)

    def test_an_id_that_does_not_fit_is_left_out(self):
        for bad in ("x" * 65, "", "a b", "a/b", "ключ", "a|b", "a\n"):
            self.run_push("send", "--id", bad, "T", "B")
            self.assertEqual(self.boxes[-1], {"t": "T", "b": "B", "h": "HOST", "p": "w1:p1"}, bad)
            self.assertNotIn("id", self.waiting())
        self.run_push("send", "--id", "x" * 64, "T", "B")
        self.assertEqual(self.boxes[-1]["n"], "x" * 64)
        # A clear with such an id is a clear without one.
        self.run_push("clear", "--id", "a b", "T")
        self.assertEqual(self.boxes[-1], {"t": "T", "b": "", "k": "clear", "h": "HOST", "p": "w1:p1"})
        self.assertIsNone(self.waiting())

    def test_a_clear_with_the_same_id_clears_and_names_it(self):
        self.run_push("send", "--id", "form:frm_1", "T", "B")
        self.run_push("clear", "--id", "form:frm_1", "T")
        self.assertEqual(self.boxes[-1], {"t": "T", "b": "", "k": "clear", "n": "form:frm_1", "h": "HOST", "p": "w1:p1"})
        self.assertEqual(self.requests, ["push", "clear"])
        self.assertIsNone(self.waiting())

    def test_a_push_of_another_integration_is_cleared_the_old_way(self):
        # opencode's push, then pi's from the same pane, then opencode's answer:
        # pi's is what the phone shows, and it has no id to be named by.
        self.run_push("send", "--id", "form:frm_1", "opencode · x", "B")
        self.run_push("send", "pi · x", "B")
        self.run_push("clear", "--id", "form:frm_1", "opencode · x")
        self.assertEqual(self.boxes[-1], {"t": "pi · x", "b": "", "k": "clear", "h": "HOST", "p": "w1:p1"})
        self.assertEqual(self.requests, ["push", "push", "clear"])
        self.assertIsNone(self.waiting())
        # pi's own clear then finds nothing left to do.
        self.run_push("clear", "pi · x")
        self.assertEqual(len(self.requests), 3)

    def test_a_damaged_id_in_the_waiting_note_counts_as_none(self):
        for bad in (7, ["form:frm_2"], "a b", "x" * 65):
            self.run_push("send", "--id", "form:frm_2", "T", "B")
            folder = os.path.join(self.folder.name, "waiting")
            path = os.path.join(folder, os.listdir(folder)[0])
            damaged = {**self.waiting(), "id": bad}
            with open(path, "w") as note:
                json.dump(damaged, note)
            self.run_push("clear", "--id", "form:frm_1", "T")
            self.assertEqual(self.boxes[-1], {"t": "T", "b": "", "k": "clear", "h": "HOST", "p": "w1:p1"}, bad)
            self.assertIsNone(self.waiting(), bad)

    def test_a_named_send_that_is_held_back_says_so_and_an_unnamed_one_exits_as_ever(self):
        named = ["--id", "done:evt_1"]
        # The Mac in use and no phone that wants to hear anyway.
        with mock.patch.object(push, "at_the_mac", return_value=True):
            self.assertEqual(push.main(["push.py", "notify", *named, "T", "B"]), 3)
            self.assertEqual(push.main(["push.py", "notify", "T", "B"]), 0)
        # The quiet settings.
        with mock.patch.object(push, "quiet", return_value=True):
            self.assertEqual(push.main(["push.py", "send", *named, "T", "B"]), 3)
            self.assertEqual(push.main(["push.py", "send", "T", "B"]), 0)
        # No phone set up.
        os.remove(os.path.join(self.folder.name, "devices.json"))
        self.assertEqual(push.main(["push.py", "send", *named, "T", "B"]), 3)
        self.assertEqual(push.main(["push.py", "send", "T", "B"]), 0)
        self.assertEqual((self.requests, self.waiting()), ([], None))

    def test_an_option_without_a_title_and_a_body_fails_as_it_did(self):
        with mock.patch("sys.stderr", io.StringIO()):
            for command in ("send", "notify"):
                self.assertEqual(push.main(["push.py", command, "--kind", "BODY"]), 2)
                self.assertEqual(push.main(["push.py", command, "--kind", "ask", "--id", "x", "T"]), 2)
        self.assertEqual(self.requests, [])
        # What `--kind` took before `--id` came, it takes now.
        for words in (["--kind", "BODY"], ["--kind", "ask", "T"], ["--kind", "ask", "T", "B"], ["T", "B"],
                      ["--kind", "a", "--kind", "b"], ["--kind", "a", "--id", "b"], ["--kind"], []):
            kind, ident, rest = push.split_options(words)
            self.assertEqual((kind, rest, ident), (*push.split_kind(words), None), words)

    def test_a_clear_with_another_id_leaves_the_newer_push(self):
        self.run_push("send", "--id", "form:frm_2", "T", "B")
        before = self.waiting()
        self.run_push("clear", "--id", "form:frm_1", "T")
        self.assertEqual(self.requests, ["push"])
        self.assertEqual(self.waiting(), before)
        self.run_push("clear", "--id", "form:frm_2", "T")
        self.assertEqual(self.requests, ["push", "clear"])

    def test_a_clear_without_an_id_clears_whatever_waits(self):
        for sent in (["--id", "form:frm_1"], []):
            self.run_push("send", *sent, "T", "B")
            self.run_push("clear", "T")
            self.assertEqual(self.boxes[-1], {"t": "T", "b": "", "k": "clear", "h": "HOST", "p": "w1:p1"})
            self.assertIsNone(self.waiting())
        self.assertEqual(self.requests, ["push", "clear"] * 2)
        # Nothing waits: nothing is asked of the relay, with an id or without.
        self.run_push("clear", "T")
        self.run_push("clear", "--id", "form:frm_1", "T")
        self.assertEqual(len(self.requests), 4)

    def test_the_direct_path_has_no_id(self):
        self.assertEqual(json.loads(push.direct_payload("T", "B")), {"aps": {"alert": {"title": "T", "body": "B"},
                                                                           "sound": "default"}})


class HermesClearTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..", "extensions", "hermes", "baran-push", "__init__.py")
        spec = importlib.util.spec_from_file_location("hermes_push", path)
        self.plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.plugin)
        self.plugin._INTERACTIVE = True

    def test_real_clarify_approval_and_next_turn_order(self):
        p = self.plugin
        with mock.patch.object(p, "_push") as sent, mock.patch.object(p, "_note"):
            p.on_pre_llm_call(session_id="a", platform="cli")
            p.on_pre_api_request(session_id="a", task_id="turn-1", platform="cli")
            p.on_pre_tool_call(tool_name="clarify", args={"question": "Which?"}, session_id="", task_id="turn-1")
            # Hermes handles clarify directly, with no post_tool_call.
            p.on_pre_api_request(session_id="a", task_id="turn-1", platform="cli")
            p.on_pre_api_request(session_id="a", platform="cli")
            p.on_pre_approval_request(command="ls", surface="cli")
            p.on_post_approval_response(surface="cli", choice="deny")
            p.on_pre_llm_call(session_id="a", platform="cli")
            self.assertEqual([call.args[0] for call in sent.call_args_list],
                             ["clear", "send", "clear", "send", "clear", "clear"])

    def test_turn_start_fallback_and_noninteractive_sessions(self):
        p = self.plugin
        with mock.patch.object(p, "_push") as sent, mock.patch.object(p, "_note"):
            p.on_pre_llm_call(session_id="a", platform="cli")
            p.on_pre_tool_call(tool_name="clarify", session_id="a")
            p.on_pre_llm_call(session_id="a", platform="cli")
            p.on_pre_api_request(session_id="a", platform="cli")
            self.assertEqual([call.args[0] for call in sent.call_args_list], ["clear", "send", "clear"])
            sent.reset_mock()
            p.on_pre_llm_call(session_id="g", platform="telegram")
            p.on_pre_tool_call(tool_name="clarify", session_id="g")
            p.on_pre_api_request(session_id="g", platform="telegram")
            p.on_pre_api_request(session_id="other", platform="cli")
            p.on_post_approval_response(surface="gateway")
            p._INTERACTIVE = False
            p.on_pre_llm_call(session_id="a", platform="cli")
            p.on_pre_api_request(session_id="a", platform="cli")
            p.on_post_approval_response(surface="cli")
            sent.assert_not_called()

    def test_optional_hooks_are_skipped_on_older_hermes(self):
        import types
        for events in (set(), {"pre_api_request"}, {"pre_api_request", "post_approval_response"}):
            with self.subTest(events=events), mock.patch.dict(sys.modules, {
                    "hermes_cli": types.ModuleType("hermes_cli"),
                    "hermes_cli.plugins": types.SimpleNamespace(VALID_HOOKS=events)}):
                ctx = mock.Mock()
                self.plugin.register(ctx)
                names = [c.args[0] for c in ctx.register_hook.call_args_list]
                self.assertEqual(set(names[4:]), events)
                self.assertEqual(len(names), 4 + len(events))

    def test_send_and_clear_commands_are_ordered_and_inherit_the_same_pane(self):
        import threading
        started, release = threading.Event(), threading.Event()
        calls = []

        def run(args, **kwargs):
            calls.append((args, os.environ.get("HERDR_PANE_ID")))
            if len(calls) == 1:
                started.set()
                release.wait(2)

        p = self.plugin
        with mock.patch.object(p.subprocess, "run", side_effect=run), \
                mock.patch.dict(os.environ, {"HERDR_PANE_ID": "w1:p1"}):
            p._push("send", "Hermes · x", "Question")
            try:
                self.assertTrue(started.wait(2))
                p._push("clear", "Hermes · x")
            finally:
                release.set()
                p._outgoing.join()
        self.assertEqual(calls, [([p.BARAN, "push", "send", "Hermes · x", "Question"], "w1:p1"),
                                 ([p.BARAN, "push", "clear", "Hermes · x"], "w1:p1")])


# Feeds the opencode plugin the events of opencode 2.x's terminal plugin API
# (`data.listen`) and a stand-in for the terminal's own data. Every `baran`
# the plugin starts must be detached and unref'd, and only one may run at a
# time; the driver waits for them to end after each event (`settle`), or only
# at the very end, or not at all (`abandon`: a sender that hangs).
OPENCODE_DRIVER = """
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
const spec = JSON.parse(process.argv[2]);
const live = new Set();
let attached = 0;
let together = 0;
const spawn = childProcess.spawn;
childProcess.spawn = (command, args, options) => {
  if (live.size) together++;
  const child = spawn(command, args, options);
  if (!options?.detached) attached++;
  attached++;
  child.unref = () => { attached--; };
  const over = new Promise((resolve) => { child.on("exit", resolve); child.on("error", resolve); });
  live.add(over);
  over.then(() => live.delete(over));
  return child;
};
syncBuiltinESMExports();
const plugin = (await import("./tui.mjs")).default;
const settled = async () => {
  do {
    await Promise.all([...live]);
    await new Promise((resolve) => setTimeout(resolve, 5));
  } while (live.size);
};
let handler;
const below = (id) => Object.keys(spec.sessions).filter((key) => {
  for (let at = key; at; at = spec.sessions[at]?.parentID) if (at === id) return true;
  return false;
});
plugin.setup({
  location: { directory: spec.directory },
  ui: { router: { current: () => spec.route } },
  data: {
    listen: (listener) => { handler = listener; return () => {}; },
    session: {
      get: (id) => spec.sessions[id],
      family: below,
      status: (id) => (spec.running.includes(id) ? "running" : "idle"),
      message: { list: (id) => spec.messages[id] ?? [] },
    },
  },
});
for (const event of spec.events) {
  if (event.route) spec.route = event.route;
  else if (event.running) spec.running = event.running;
  else if (!event.settle) handler({ details: event });
  if (spec.settle || event.settle) await settled();
}
if (spec.abandon) {
  await new Promise((resolve) => setTimeout(resolve, 300));
  if (attached || together) process.exit(3);
  process.exit(0);
}
await settled();
if (attached) throw new Error("a baran call was not detached and unref'd");
if (together) throw new Error("a baran call was started while another one ran");
"""

# Stands in for `baran` with the real `baran push` behind it, up to the relay:
# what would reach a phone is logged with the pane it came from.
OPENCODE_HOST = """#!/usr/bin/env python3
import os, sys
sys.path.insert(0, os.environ["LIBEXEC"])
import push
pane = os.environ["HERDR_PANE_ID"]
def log(*words):
    with open(os.environ["CALLS"], "a") as out:
        out.write("|".join(words) + "\\n")
push.BASE = os.environ["BASE"]
push.quiet = lambda kind: False
push.at_the_mac = lambda: False
push.send_relayed = lambda device, title, body, kind=None, ident=None: (log("sent", pane, body), (True, False))[1]
push.clear_relayed = lambda device, title, ident=None: log("cleared", pane)
push.main(sys.argv[1:])
"""


@unittest.skipUnless(shutil.which("node"), "the opencode plugin is JavaScript: needs node")
class OpencodePluginTest(unittest.TestCase):
    ROOT, KID, OTHER = "ses_root", "ses_kid", "ses_other"
    # Stands in for `baran`: logs the call; one with SLOW in it takes a while
    # and logs its end, one with FAIL in it exits with an error, one with HANG
    # in it logs its pid and stays.
    BARAN = ("#!/bin/sh\nIFS='|'\nprintf '%s\\n' \"$*\" >> \"$CALLS\"\n"
             "case \"$*\" in\n*SLOW*) sleep 1; echo over >> \"$CALLS\";;\n*FAIL*) exit 7;;\n"
             "*HANG*) echo \"pid $$\" >> \"$CALLS\"; exec sleep 60;;\nesac\n")
    # Stands in for a phone: a push is on its screen ($CALLS.shown) until a
    # clear takes it off, and a clear takes 300 ms to get there. A call is
    # logged when it has reached the phone.
    PHONE = ("#!/bin/sh\nIFS='|'\ncase \"$2\" in\nclear) sleep 0.3; : > \"$CALLS.shown\";;\n"
             "*) printf '%s\\n' \"$*\" > \"$CALLS.shown\";;\nesac\nprintf '%s\\n' \"$*\" >> \"$CALLS\"\n")
    # The same with the Mac in use: `baran push notify` sends nothing.
    PHONE_AT_THE_MAC = PHONE.replace("*) printf", "notify) ;;\n*) printf")
    # The real `baran push` with the Mac in use, its calls logged and its exit code kept.
    HOST_AT_THE_MAC = OPENCODE_HOST.replace("at_the_mac = lambda: False", "at_the_mac = lambda: True").replace(
        "push.main(sys.argv[1:])", "log(*sys.argv[1:])\nsys.exit(push.main(sys.argv[1:]))")

    def run_plugin(self, events, route=None, messages=None, running=(), settle=True, baran=BARAN, panes=("w1:p1",),
                   abandon=False):
        """The `baran push` calls the plugin makes, in order. `panes`: one
        terminal for each, all at once, each fed the same events."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log, path = os.path.join(folder.name, "calls"), os.path.join(folder.name, "baran")
        if baran:
            with open(path, "w") as out:
                out.write(baran)
            os.chmod(path, 0o755)
        with open(os.path.join(folder.name, "devices.json"), "w") as out:
            json.dump([{"relay": "https://r", "id": "a", "secret": "s", "key": "AA=="}], out)
        here = os.path.dirname(os.path.abspath(__file__))
        source = os.path.join(here, "..", "extensions", "opencode", "baran-push", "tui.js")
        with open(source, encoding="utf-8") as bundled, open(os.path.join(folder.name, "tui.mjs"), "w") as out:
            out.write(bundled.read().replace("@BARAN@", path))
        with open(os.path.join(folder.name, "driver.mjs"), "w") as out:
            out.write(OPENCODE_DRIVER)
        spec = {"directory": "/work/weather", "events": events, "running": list(running), "messages": messages or {},
                "route": route or {"type": "session", "sessionID": self.ROOT}, "settle": settle, "abandon": abandon,
                "sessions": {self.ROOT: {"id": self.ROOT}, self.KID: {"id": self.KID, "parentID": self.ROOT},
                             self.OTHER: {"id": self.OTHER}}}
        env = {**os.environ, "CALLS": self.log, "BASE": folder.name, "LIBEXEC": os.path.join(here, "..", "libexec")}
        terminals = [subprocess.Popen([shutil.which("node"), os.path.join(folder.name, "driver.mjs"), json.dumps(spec)],
                                      env={**env, "HERDR_PANE_ID": pane}, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for pane in panes]
        for terminal in terminals:
            errors = terminal.communicate(timeout=60)[1]
            self.assertEqual(terminal.returncode, 0, errors)
        try:
            with open(self.log) as calls:
                self.named = calls.read().splitlines()
        except OSError:
            self.named = []
        # `self.named` has the calls as they were made, with their `--id`.
        return [re.sub(r"\|--id\|[^|]*", "", call) for call in self.named]

    def event(self, kind, session=None, **data):
        """Every opencode event has its own id, the same in every terminal."""
        self.events = getattr(self, "events", 0) + 1
        return {"id": f"evt_{self.events}", "type": kind,
                "data": {**({"sessionID": session} if session else {}), **data}}

    def asked(self, name, action="shell", session=None):
        return self.event("permission.asked", session or self.ROOT, id=name, action=action)

    def replied(self, name, session=None):
        return self.event("permission.replied", session or self.ROOT, requestID=name)

    def test_a_finished_session_sends_the_reply_and_the_next_prompt_clears(self):
        reply = {"type": "assistant", "content": [{"type": "tool"}, {"type": "text", "text": "All  done.\nSee x."}]}
        calls = self.run_plugin([self.event("session.execution.succeeded", self.ROOT),
                                 self.event("session.execution.started", self.ROOT)],
                                messages={self.ROOT: [{"type": "user", "text": "go"}, reply, {"type": "idle"}]})
        self.assertEqual(calls, ["push|notify|opencode · weather|All done. See x.",
                                 "push|clear|opencode · weather"])
        self.assertEqual(self.run_plugin([self.event("session.execution.succeeded", self.ROOT)]),
                         ["push|notify|opencode · weather|Finished and is waiting for you."])

    def test_a_subagent_finishing_sends_nothing(self):
        created = self.event("session.created", self.KID, parentID=self.ROOT)
        self.assertEqual(self.run_plugin([created, self.event("session.execution.started", self.KID),
                                          self.event("session.execution.succeeded", self.KID),
                                          self.event("session.execution.failed", self.KID, error={"message": "x"})]), [])
        # The parent's turn that only waits for its subagent is not the end either.
        self.assertEqual(self.run_plugin([self.event("session.execution.succeeded", self.ROOT)], running=[self.KID]), [])

    def test_a_subagents_question_and_permission_go_out(self):
        form = {"id": "frm_1", "sessionID": self.KID, "title": "Questions",
                "fields": [{"key": "q0", "title": "Colour", "description": "Which colour?"}]}
        created = self.event("form.created", form=form)
        asked = self.event("permission.asked", self.KID, id="per_1", action="shell", resources=["rm -r build", "ls"])
        calls = self.run_plugin([created, created, asked, self.event("form.replied", self.KID, id="frm_1"),
                                 self.replied("per_1", self.KID)])
        # The push comes off when the question it shows, the newest, is answered.
        ask = "push|send|--kind|ask|opencode · weather|Asks: Which colour?"
        self.assertEqual(calls, [ask, ask,
                                 "push|send|--kind|ask|opencode · weather|Needs permission: shell rm -r build; ls",
                                 "push|clear|opencode · weather"])

    def test_sessions_of_other_terminals_are_left_to_them(self):
        events = [self.event("session.execution.succeeded", self.OTHER), self.asked("per_2", session=self.OTHER)]
        self.assertEqual(self.run_plugin(events), [])
        self.assertEqual(self.run_plugin(events, route={"type": "home"}), [])
        # Nor their answers: this terminal sent nothing it could take off.
        self.assertEqual(self.run_plugin(events + [self.replied("per_2", self.OTHER),
                                                   self.event("session.execution.started", self.OTHER)]), [])
        # A session that was on this screen stays this terminal's after a look at another one.
        moved = [self.event("session.status", self.ROOT), {"route": {"type": "session", "sessionID": self.OTHER}},
                 self.event("session.execution.succeeded", self.ROOT)]
        self.assertEqual(self.run_plugin(moved), ["push|notify|opencode · weather|Finished and is waiting for you."])

    def test_two_terminals_on_one_session_each_push_and_each_clears_its_own(self):
        events = [self.asked("per_1"), self.replied("per_1"), self.event("session.execution.succeeded", self.ROOT),
                  self.event("session.execution.started", self.ROOT),
                  self.event("session.execution.succeeded", self.KID)]
        calls = self.run_plugin(events, baran=OPENCODE_HOST, panes=("w1:p1", "w1:p2"))
        # Every terminal that shows the session tells of it (twice on the
        # phone), in the order of the events, and takes off what it sent.
        for pane in ("w1:p1", "w1:p2"):
            self.assertEqual([call.replace(f"|{pane}", "") for call in calls if pane in call],
                             ["sent|Needs permission: shell", "cleared", "sent|Finished and is waiting for you.", "cleared"])
        self.assertEqual(len(calls), 8)

    def on_the_phone(self):
        try:
            with open(self.log + ".shown") as shown:
                return shown.read().strip().split("|")[-1]
        except OSError:
            return ""

    def test_one_call_runs_and_one_waits_and_the_newest_takes_its_place(self):
        calls = self.run_plugin([self.asked("per_1", "SLOW"), self.asked("per_2", "two"), self.asked("per_3", "three")],
                                settle=False)
        self.assertEqual([call.split(" ")[-1] for call in calls], ["SLOW", "over", "three"])
        # However many events come behind a slow sender, one send is all that waits.
        many = [self.asked(f"per_{number}", f"n{number}") for number in range(300)]
        calls = self.run_plugin([self.asked("per_s", "SLOW")] + many, settle=False)
        self.assertEqual([call.split(" ")[-1] for call in calls], ["SLOW", "over", "n299"])
        # With nothing in the way every call goes out, in the order of the events.
        calls = self.run_plugin([self.asked("per_1", "one"), self.asked("per_2", "two"), self.replied("per_1"),
                                 self.replied("per_2"), self.asked("per_3", "three")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "send", "clear", "send"])

    def other_too(self):
        """The steps that put a second session on this terminal's screen and go back."""
        return [{"route": {"type": "session", "sessionID": self.OTHER}}, self.event("session.status", self.OTHER),
                {"route": {"type": "session", "sessionID": self.ROOT}}]

    def test_whatever_overtakes_what_the_phone_ends_up_right(self):
        """The first call is still running when the other events come: all of
        them meet in the one waiting place. A clear takes 300 ms."""
        done, start = (self.event(f"session.execution.{kind}", self.ROOT) for kind in ("succeeded", "started"))
        ask = {name: self.asked(f"per_{name}", name) for name in "ABC"}
        got = {name: self.replied(f"per_{name}") for name in "ABC"}
        finished, permission = "Finished and is waiting for you.", "Needs permission: "
        # A second session that was on this terminal's screen, with its own question and end.
        seen = self.other_too()
        ask_other, got_other = self.asked("per_O", "O", self.OTHER), self.replied("per_O", self.OTHER)
        done_other = self.event("session.execution.succeeded", self.OTHER)
        cases = [
            # A send that waits gives way to a newer send.
            ("send, send, send", [ask["A"], ask["B"], ask["C"]], ["send", "send"], permission + "C"),
            # Answered while its send still runs: the clear comes after it.
            ("send, clear", [ask["A"], got["A"]], ["send", "clear"], ""),
            # A send that waits gives way to the clear: it is never shown.
            ("send, send, clear", [ask["A"], ask["B"], got["A"], got["B"]], ["send", "clear"], ""),
            # A clear that waits stays in front of whatever is sent after it.
            ("notify, clear, ask", [done, start, ask["A"]], ["notify", "clear", "send"], permission + "A"),
            ("send, clear, ask", [ask["A"], got["A"], ask["B"]], ["send", "clear", "send"], permission + "B"),
            ("send, clear, notify", [ask["A"], got["A"], done], ["send", "clear", "notify"], finished),
            # ... the send behind it gives way to a newer send or to a newer clear.
            ("send, clear, notify, clear", [ask["A"], got["A"], done, start], ["send", "clear"], ""),
            ("send, clear, notify, ask", [ask["A"], got["A"], done, ask["B"]], ["send", "clear", "send"],
             permission + "B"),
            ("send, clear, notify, ask, clear", [ask["A"], got["A"], done, ask["B"], got["B"], start],
             ["send", "clear"], ""),
            # A clear in flight is over before the next question is sent.
            ("notify; clear, ask", [done, {"settle": True}, start, ask["A"]], ["notify", "clear", "send"],
             permission + "A"),
            ("notify; clear, ask, ask, clear, ask", [done, {"settle": True}, start, ask["A"], ask["B"], got["A"],
                                                     got["B"], ask["C"]], ["notify", "clear", "clear", "send"],
             permission + "C"),
            # Two sessions in this terminal: the end of one does not replace the other's open question,
            ("send, other's notify", seen + [ask["A"], done_other], ["send"], permission + "A"),
            ("send, other's notify, clear", seen + [ask["A"], done_other, got["A"]], ["send", "clear"], ""),
            # ... and does not keep the other's answered question on the phone.
            ("other's notify, send, clear", seen + [done_other, ask["A"], got["A"]], ["notify", "clear"], ""),
            ("other's notify; send, clear", seen + [done_other, {"settle": True}, ask["A"], got["A"]],
             ["notify", "send", "clear"], ""),
            ("send, other's send, clear, clear", seen + [ask["A"], ask_other, got["A"], got_other],
             ["send", "clear"], ""),
        ]
        for name, events, expected, left in cases:
            with self.subTest(name):
                calls = self.run_plugin(events, settle=False, baran=self.PHONE)
                self.assertEqual([call.split("|")[1] for call in calls], expected)
                self.assertEqual(self.on_the_phone(), left)
        # Why the clear stays in front of "finished": with the Mac in use that
        # push is not sent, and the answered question would stay on the phone.
        calls = self.run_plugin([ask["A"], got["A"], done], settle=False, baran=self.PHONE_AT_THE_MAC)
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "notify"])
        self.assertEqual(self.on_the_phone(), "")

    def test_the_clear_waits_for_this_terminals_last_question(self):
        calls = self.run_plugin([self.asked("per_1", "SLOW"), self.replied("per_1")], settle=False)
        self.assertEqual([call.split("|")[:2][-1] for call in calls], ["send", "over", "clear"])
        calls = self.run_plugin([self.asked("per_1"), self.asked("per_2"), self.replied("per_1"), self.replied("per_1"),
                                 self.replied("per_2"), self.replied("per_2")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "send", "clear"])
        # A turn cut short takes its question with it.
        calls = self.run_plugin([self.asked("per_1", session=self.KID),
                                 self.event("session.execution.interrupted", self.KID, reason="user")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear"])
        # So does a turn that ends with its question open, before "finished" is told.
        calls = self.run_plugin([self.asked("per_1"), self.event("session.execution.succeeded", self.ROOT)])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "notify"])

    def test_a_clear_that_waits_is_not_given_up_for_the_next_question(self):
        # Answered while its send still runs, then the next question's send fails:
        # without the clear the answered question would stay on the phone.
        calls = self.run_plugin([self.asked("per_1", "SLOW"), self.replied("per_1"), self.asked("per_2", "FAIL")],
                                settle=False)
        self.assertEqual([call.split("|")[:2][-1] for call in calls], ["send", "over", "clear", "send"])

    def test_the_clear_is_the_terminals_whatever_another_session_left(self):
        done = self.event("session.execution.succeeded", self.OTHER)
        # The other session's "finished" was replaced on the phone by the question: it holds no clear back.
        calls = self.run_plugin(self.other_too() + [done, self.asked("per_1"), self.replied("per_1")])
        self.assertEqual([call.split("|")[1] for call in calls], ["notify", "send", "clear"])
        # Nor does the newest "finished" stay when its own session goes on.
        calls = self.run_plugin(self.other_too() + [done, self.event("session.execution.succeeded", self.ROOT),
                                                    self.event("session.execution.started", self.OTHER),
                                                    self.event("session.execution.started", self.ROOT)])
        self.assertEqual([call.split("|")[1] for call in calls], ["notify", "notify", "clear"])
        # Questions of two sessions: the clear waits for the last of them.
        calls = self.run_plugin(self.other_too() + [self.asked("per_1"), self.asked("per_2", session=self.OTHER),
                                                    self.replied("per_1"), self.replied("per_2", self.OTHER)])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "send", "clear"])

    def test_a_finished_session_does_not_replace_an_open_question_of_another(self):
        done = self.event("session.execution.succeeded", self.OTHER)
        failed = self.event("session.execution.failed", self.OTHER, error={"message": "No credit"})
        for end in (done, failed):
            calls = self.run_plugin(self.other_too() + [self.asked("per_1"), end], baran=self.PHONE)
            self.assertEqual([call.split("|")[1] for call in calls], ["send"])
            self.assertEqual(self.on_the_phone(), "Needs permission: shell")
        # The "finished" held back is not sent once the question is answered: the phone is clear.
        calls = self.run_plugin(self.other_too() + [self.asked("per_1"), done, self.replied("per_1")], baran=self.PHONE)
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear"])
        self.assertEqual(self.on_the_phone(), "")
        # It was still the end of that turn: a late error of it is not told either, the next turn is.
        calls = self.run_plugin(self.other_too() + [self.asked("per_1"), done, self.replied("per_1"), failed,
                                                    self.event("session.execution.started", self.OTHER), done])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "notify"])
        # A deleted session, or one over the limit, leaves no question open for ever.
        calls = self.run_plugin(self.other_too() + [self.asked("per_1", session=self.OTHER),
                                                    self.event("session.deleted", self.OTHER),
                                                    self.event("session.execution.succeeded", self.ROOT)])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "notify"])
        looked = [step for number in range(200) for step in (
            {"route": {"type": "session", "sessionID": f"ses_{number}"}}, self.event("session.status", f"ses_{number}"))]
        calls = self.run_plugin([self.asked("per_1")] + looked + [self.event("session.execution.succeeded", self.ROOT),
                                                                  self.event("session.execution.succeeded", "ses_199")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "notify"])

    def test_a_sender_that_hangs_holds_back_its_own_calls_and_nothing_else(self):
        events = [self.asked("per_1", "HANG"), self.asked("per_2"), self.replied("per_1"), self.replied("per_2"),
                  self.event("session.execution.succeeded", self.ROOT)] + \
                 [self.asked(f"per_n{number}") for number in range(300)]
        began = time.monotonic()
        calls = self.run_plugin(events, settle=False, abandon=True)
        took = time.monotonic() - began
        for call in calls:
            if call.startswith("pid "):
                os.kill(int(call.split()[1]), signal.SIGKILL)
        self.assertEqual(calls[0], "push|send|--kind|ask|opencode · weather|Needs permission: HANG")
        self.assertEqual(len(calls), 2, calls)
        # Every event was taken and the terminal went on; the sender hangs for 60 s.
        self.assertLess(took, 20)

    def test_a_failed_turn_is_told_once_and_not_as_finished_too(self):
        failed = self.event("session.execution.failed", self.ROOT, error={"type": "provider", "message": "No credit"})
        done, start = (self.event(f"session.execution.{kind}", self.ROOT) for kind in ("succeeded", "started"))
        calls = self.run_plugin([failed, failed, done, start, done, failed, start,
                                 self.event("session.execution.failed", self.ROOT, error={})])
        self.assertEqual(calls, ["push|notify|opencode · weather|Stopped: No credit",
                                 "push|clear|opencode · weather",
                                 "push|notify|opencode · weather|Finished and is waiting for you.",
                                 "push|clear|opencode · weather",
                                 "push|notify|opencode · weather|Stopped with an error."])
        # An interruption is not told at all; it takes the push of the turn off.
        calls = self.run_plugin([failed, self.event("session.execution.interrupted", self.ROOT, reason="user")])
        self.assertEqual([call.split("|")[1] for call in calls], ["notify", "clear"])

    def test_a_deleted_session_is_forgotten(self):
        gone = self.event("session.deleted", self.ROOT)
        away = {"route": {"type": "home"}}
        done = self.event("session.execution.succeeded", self.ROOT)
        # Its open question comes off the phones, and it is no longer this terminal's.
        calls = self.run_plugin([self.asked("per_1"), away, gone, done, self.asked("per_2")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear"])
        # A deleted subagent takes its own question along, not its parent's.
        calls = self.run_plugin([self.asked("per_1", session=self.KID), self.asked("per_2"),
                                 self.event("session.deleted", self.KID), self.replied("per_2")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "send", "clear"])
        # What is remembered of its turn goes too: the same session id on screen again starts afresh.
        failed = self.event("session.execution.failed", self.ROOT, error={"message": "No credit"})
        calls = self.run_plugin([failed, failed, gone, failed])
        self.assertEqual([call.split("|")[1] for call in calls], ["notify", "clear", "notify"])
        # The parent a `session.created` named is forgotten with the child.
        born = self.event("session.created", "ses_new", parentID=self.ROOT)
        calls = self.run_plugin([born, self.asked("per_1", session="ses_new"), self.replied("per_1"),
                                 self.event("session.deleted", "ses_new"), self.asked("per_2", session="ses_new")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear"])

    def test_what_a_terminal_remembers_has_a_limit(self):
        cap, home = 200, {"route": {"type": "home"}}
        done = self.event("session.execution.succeeded", self.ROOT)
        # Sessions that were on screen: the one looked at longest ago goes first.
        looked = [step for number in range(cap) for step in (
            {"route": {"type": "session", "sessionID": f"ses_{number}"}}, self.event("session.status", f"ses_{number}"))]
        calls = self.run_plugin(looked + [home, done, self.event("session.execution.succeeded", "ses_1")])
        self.assertEqual(calls, ["push|notify|opencode · weather|Finished and is waiting for you."])
        self.assertEqual(len(self.run_plugin(looked[:-2] + [home, done])), 1)
        # Parents told by `session.created`, and turns whose end was told.
        born = [self.event("session.created", f"ses_kid{number}", parentID=self.ROOT) for number in range(cap + 1)]
        calls = self.run_plugin([born[0], self.asked("per_1", session="ses_kid0"), self.replied("per_1")] + born[1:] +
                                [self.asked("per_2", session="ses_kid0")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear"])
        ends = [step for number in range(cap) for step in (
            {"route": {"type": "session", "sessionID": f"ses_{number}"}},
            self.event("session.execution.failed", f"ses_{number}", error={"message": f"e{number}"}))]
        failed = self.event("session.execution.failed", self.ROOT, error={"message": "SLOW"})
        back = {"route": {"type": "session", "sessionID": self.ROOT}}
        calls = self.run_plugin([failed] + ends + [back, self.event("session.execution.failed", self.ROOT,
                                                                    error={"message": "again"})], settle=False)
        self.assertEqual([call.split(" ")[-1] for call in calls], ["SLOW", "over", "again"])

    PHONE_AT_ONCE = PHONE.replace("sleep 0.3; ", "")

    def kinds(self, calls):
        return [call.split("|")[1] for call in calls]

    def test_a_subagents_question_ends_with_the_subagents_own_turn(self):
        """The end of a subagent's turn names the subagent, not the root."""
        done_other = self.event("session.execution.succeeded", self.OTHER)
        for end in ("succeeded", "failed", "interrupted"):
            with self.subTest(end):
                calls = self.run_plugin(self.other_too() + [
                    self.asked("per_1", session=self.KID), self.event(f"session.execution.{end}", self.KID),
                    done_other], baran=self.PHONE_AT_ONCE)
                # The question is off, and it no longer holds another session's "finished" back.
                self.assertEqual(self.kinds(calls), ["send", "clear", "notify"])
                self.assertEqual(self.on_the_phone(), "Finished and is waiting for you.")
        # The root's own turn ending says nothing of a subagent that still asks.
        for end in ("succeeded", "failed", "interrupted"):
            with self.subTest("root " + end):
                calls = self.run_plugin([self.asked("per_1", session=self.KID),
                                         self.event(f"session.execution.{end}", self.ROOT)],
                                        running=[self.KID], baran=self.PHONE_AT_ONCE)
                self.assertEqual(self.kinds(calls), ["send"])
                self.assertEqual(self.on_the_phone(), "Needs permission: shell")

    def test_a_permission_request_of_a_turn_cut_short_comes_off(self):
        """opencode sends no reply event for it: the end of the turn is all there is."""
        for session in (self.ROOT, self.KID):
            for end in ("interrupted", "failed"):
                with self.subTest(session=session, end=end):
                    calls = self.run_plugin([self.asked("per_1", session=session),
                                             self.event(f"session.execution.{end}", session, reason="user")],
                                            baran=self.PHONE_AT_ONCE)
                    self.assertEqual(self.kinds(calls)[:2], ["send", "clear"])
                    self.assertNotIn("Needs permission", self.on_the_phone())

    def test_however_many_questions_only_the_one_on_the_phone_is_cleared(self):
        asks = [self.asked(f"per_{number}", f"n{number}") for number in range(250)]
        # The newest is answered: it is the one on the phone.
        calls = self.run_plugin(asks + [self.replied("per_249")], settle=False, baran=self.PHONE)
        self.assertEqual(self.kinds(calls), ["send", "clear"])
        self.assertEqual(self.on_the_phone(), "")
        # Older ones are answered, the very first too: the newest stays, no clear goes out.
        for answered in (0, 1, 49, 50, 248):
            with self.subTest(answered=answered):
                calls = self.run_plugin(asks + [self.replied(f"per_{answered}")], settle=False, baran=self.PHONE)
                self.assertEqual(self.kinds(calls), ["send", "send"])
                self.assertEqual(self.on_the_phone(), "Needs permission: n249")
        calls = self.run_plugin(asks + [self.replied(f"per_{number}") for number in range(249)],
                                settle=False, baran=self.PHONE)
        self.assertEqual(self.on_the_phone(), "Needs permission: n249")

    def test_known_limit_the_newer_of_two_questions_answered_first_leaves_the_phone_empty(self):
        """Limit d1 (README): the older question still waits, and nothing says so
        on the phone. It was replaced there when the newer one was sent."""
        calls = self.run_plugin([self.asked("per_old", "old"), self.asked("per_new", "new"), self.replied("per_new")],
                                baran=self.PHONE_AT_ONCE)
        self.assertEqual(self.kinds(calls), ["send", "send", "clear"])
        self.assertEqual(self.on_the_phone(), "")
        # The older one's answer then takes nothing off: a newer push would stay.
        calls = self.run_plugin([self.asked("per_old", "old"), self.asked("per_new", "new"), self.replied("per_new"),
                                 self.event("session.execution.succeeded", self.ROOT), self.replied("per_old")],
                                baran=self.PHONE_AT_ONCE)
        self.assertEqual(self.kinds(calls), ["send", "send", "clear", "notify"])

    def test_every_step_from_what_the_phone_shows(self):
        """What is on the phone x the next event -> the calls made. A clear
        goes out only in the cells where the event ends what the phone shows;
        an empty cell leaves the phone as it was."""
        root, kid, other = self.ROOT, self.KID, self.OTHER
        error = {"message": "No credit"}
        states = {  # name: (the events that lead there, what the phone shows)
            "nothing": ([], ""),
            "root asks A": ([self.asked("A", "A")], "Needs permission: A"),
            "subagent asks K": ([self.asked("K", "K", kid)], "Needs permission: K"),
            "root finished": ([self.event("session.execution.succeeded", root)], "Finished and is waiting for you."),
        }
        table = [  # event, then the calls in each state, in the order of `states`
            (self.asked("O", "O", other), "send", "send", "send", "send"),
            (self.asked("N", "N", "ses_never_shown"), "", "", "", ""),
            (self.replied("A"), "", "clear", "", ""),
            (self.replied("K", kid), "", "", "clear", ""),
            (self.replied("older"), "", "", "", ""),
            (self.event("form.replied", root, id="A"), "", "", "", ""),
            (self.event("form.cancelled", kid, id="K"), "", "", "", ""),
            (self.event("session.execution.started", root), "", "", "", "clear"),
            (self.event("session.execution.succeeded", root), "notify", "clear notify", "", "notify"),
            (self.event("session.execution.failed", root, error=error), "notify", "clear notify", "", ""),
            (self.event("session.execution.interrupted", root), "", "clear", "", "clear"),
            (self.event("session.deleted", root), "", "clear", "", "clear"),
            (self.event("session.execution.started", kid), "", "", "", ""),
            (self.event("session.execution.succeeded", kid), "", "", "clear", ""),
            (self.event("session.execution.failed", kid, error=error), "", "", "clear", ""),
            (self.event("session.execution.interrupted", kid), "", "", "clear", ""),
            (self.event("session.deleted", kid), "", "", "clear", ""),
            (self.event("session.execution.started", other), "", "", "", ""),
            (self.event("session.execution.succeeded", other), "notify", "", "", "notify"),
            (self.event("session.execution.failed", other, error=error), "notify", "", "", "notify"),
            (self.event("session.execution.interrupted", other), "", "", "", ""),
            (self.event("session.deleted", other), "", "", "", ""),
        ]
        after = {"send": "Needs permission: O", "clear": ""}
        for event, *cells in table:
            for (name, (before, shown)), cell in zip(states.items(), cells):
                with self.subTest(state=name, event=event["type"], session=event["data"].get("sessionID")):
                    calls = self.run_plugin(self.other_too() + before + [event], baran=self.PHONE_AT_ONCE)
                    self.assertEqual(" ".join(self.kinds(calls)[len(before):]), cell)
                    last = cell.split(" ")[-1]
                    if last == "notify":
                        self.assertRegex(self.on_the_phone(), "^(Finished and is waiting for you.|Stopped: No credit)$")
                    else:
                        self.assertEqual(self.on_the_phone(), after.get(last, shown))

    def test_the_error_of_a_stopped_turn_is_one_short_line_without_secrets(self):
        home = os.path.expanduser("~")
        fixed = "Stopped with an error."
        long = "word " * 60
        cases = [
            ("No  credit\n left\t today", "Stopped: No credit left today"),
            (long, "Stopped: " + long[:120]),
            (f"cannot read {home}/notes.txt, nor {home}/a.md", "Stopped: cannot read ~/notes.txt, nor ~/a.md"),
            ("key " + "a1B2" * 5 + "abc refused", "Stopped: key " + "a1B2" * 5 + "abc refused"),
            ("key " + "a1B2" * 6 + " refused", fixed),
            ("key " + "a_B-c+D/e=" * 3 + " refused", fixed),
            ("key sk-ab12 refused", fixed),
            ("token ghp_ab12 expired", fixed),
            ("sent Authorization: Bearer ab12", fixed),
            ("bad key -----BEGIN PRIVATE KEY-----", fixed),
            # Looked for in the whole message, not only in the part that is sent.
            (long + "sk-ab12", fixed),
            # A long path reads like a credential too: the home folder is not what gives it away.
            (f"no such file {home}/a.md", "Stopped: no such file ~/a.md"),
            ("no such file /srv/projects/weather-station/src", fixed),
            ("", fixed),
        ]
        events = [step for message, _ in cases for step in (
            self.event("session.execution.failed", self.ROOT, error={"message": message}),
            self.event("session.execution.started", self.ROOT))]
        calls = self.run_plugin(events)
        self.assertEqual([call.split("|")[-1] for call in calls if "|notify|" in call], [body for _, body in cases])
        self.assertEqual(self.run_plugin([self.event("session.execution.failed", self.ROOT, error=None)]),
                         ["push|notify|opencode · weather|" + fixed])

    def test_an_error_inside_the_plugin_or_the_sender_does_not_reach_opencode(self):
        broken = {"id": "evt_x", "type": "form.created", "data": {"form": {"id": "frm_9", "sessionID": self.ROOT,
                                                                             "fields": "not a list", "title": 7}}}
        # A zero byte in an argument makes node refuse to start the call at all.
        calls = self.run_plugin([broken, {"type": "permission.asked"}, {"type": "session.execution.succeeded", "data": 5},
                                 self.asked("per_0", "zero\0byte"), self.replied("per_0"), self.asked("per_1")])
        # The call that could not start still counts as the newest question:
        # its answer clears (the known limit of two open questions).
        self.assertEqual([call.split("|")[-1] for call in calls],
                         ["Has a question for you.", "opencode · weather", "Needs permission: shell"])
        # A send that failed holds nothing back: not the clear, not the next question.
        calls = self.run_plugin([self.asked("per_1", "FAIL"), self.replied("per_1"), self.asked("per_2", "FAIL"),
                                 self.asked("per_3"), self.asked("per_1", "FAIL")])
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "send", "send", "send"])
        calls = self.run_plugin([self.asked("per_1", "FAIL"), self.replied("per_1"), self.asked("per_2")], settle=False)
        self.assertEqual([call.split("|")[1] for call in calls], ["send", "clear", "send"])
        # No baran at the path the plugin was installed with.
        self.assertEqual(self.run_plugin([self.asked("per_1"), self.replied("per_1")], baran=None), [])

    def test_every_push_has_its_id_and_its_clear_names_the_same(self):
        form = {"id": "frm_1", "sessionID": self.ROOT, "title": "Which?"}
        done = self.event("session.execution.succeeded", self.ROOT)
        failed = self.event("session.execution.failed", self.ROOT, error={"message": "x"})
        start = lambda: self.event("session.execution.started", self.ROOT)  # noqa: E731
        self.run_plugin([self.event("form.created", form=form), self.event("form.replied", self.ROOT, id="frm_1"),
                         self.asked("per_1"), self.replied("per_1"), done, start(), failed, start()])
        title = "opencode · weather"
        self.assertEqual(self.named, [
            f"push|send|--id|form:frm_1|--kind|ask|{title}|Asks: Which?", f"push|clear|--id|form:frm_1|{title}",
            f"push|send|--id|permission:per_1|--kind|ask|{title}|Needs permission: shell",
            f"push|clear|--id|permission:per_1|{title}",
            f"push|notify|--id|done:{done['id']}|{title}|Finished and is waiting for you.",
            f"push|clear|--id|done:{done['id']}|{title}",
            f"push|notify|--id|error:{failed['id']}|{title}|Stopped: x", f"push|clear|--id|error:{failed['id']}|{title}"])

    def test_an_id_baran_would_not_take_is_shortened_the_same_for_the_push_and_its_clear(self):
        import hashlib
        for name in ("per " + "x" * 80, "per/1", "p" * 54):
            self.run_plugin([self.asked(name), self.replied(name)])
            sent, cleared = (call.split("|") for call in self.named)
            short = "permission:" + hashlib.sha256(name.encode()).hexdigest()[:40]
            self.assertEqual((sent[2:4], cleared[1:4]), (["--id", short], ["clear", "--id", short]), name)
            self.assertIsNotNone(push.valid_id(short))
        # The longest that fits goes as it is; an event without an id names nothing.
        self.run_plugin([self.asked("p" * 53)])
        self.assertEqual(self.named[0].split("|")[3], "permission:" + "p" * 53)
        calls = self.run_plugin([{"type": "session.execution.succeeded", "data": {"sessionID": self.ROOT}},
                                 self.event("session.execution.started", self.ROOT)])
        self.assertEqual(self.named, calls)
        self.assertEqual([call.split("|")[1] for call in calls], ["notify", "clear"])

    def test_the_clear_names_the_push_that_ran_not_the_one_that_gave_way(self):
        # per_2's send gave way to the clear: per_1 is what the host has waiting.
        self.run_plugin([self.asked("per_1", "SLOW"), self.asked("per_2"), self.replied("per_2")], settle=False)
        self.assertEqual([call.split("|")[1:4] for call in self.named if call != "over"],
                         [["send", "--id", "permission:per_1"], ["clear", "--id", "permission:per_1"]])
        # After a send that failed nobody knows what waits: the clear names nothing.
        self.run_plugin([self.asked("per_1"), self.asked("per_2", "FAIL"), self.replied("per_2")])
        self.assertEqual(self.named[-1], "push|clear|opencode · weather")
        # With the real `baran push` behind it: the push that ran is taken off.
        calls = self.run_plugin([self.asked("per_1", "one"), {"settle": True}, self.asked("per_2", "two"),
                                 self.replied("per_2"), {"settle": True}, self.asked("per_3", "three"),
                                 self.replied("per_3")], baran=OPENCODE_HOST, settle=True)
        self.assertEqual([call.split("|")[0] for call in calls], ["sent", "sent", "cleared", "sent", "cleared"])

    def test_a_push_that_baran_held_back_is_not_what_the_clear_names(self):
        self.run_plugin([self.event("session.execution.succeeded", self.ROOT),
                         self.event("session.execution.started", self.ROOT)], baran=self.HOST_AT_THE_MAC)
        self.assertEqual([call.split("|")[:3] for call in self.named],
                         [["push", "notify", "--id"], ["push", "clear", "opencode · weather"]])


if __name__ == "__main__":
    unittest.main()
