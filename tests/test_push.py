"""python3 -m unittest discover -s tests"""
import io
import json
import os
import sys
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


if __name__ == "__main__":
    unittest.main()
