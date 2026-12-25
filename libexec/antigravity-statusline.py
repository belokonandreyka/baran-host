#!/usr/bin/env python3
"""Antigravity CLI status line that also keeps the plan quota on disk.

Antigravity (`agy`) hands the plan quota (5 hours, a week) only to the status
line command, so this is where the phone app gets it from. Each redraw's
quota goes to ~/.gemini/antigravity-cli/usage-limits.json; the line printed
is the model, how full the conversation is and how much of each Gemini
window is used.

Set up by `baran integrate antigravity`, or by hand in
~/.gemini/antigravity-cli/settings.json:
{"statusLine": {"type": "command", "command": "baran statusline antigravity"}}
"""
import json
import os
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import time

SETTINGS = os.path.expanduser("~/.gemini/antigravity-cli/settings.json")
REFRESH_EVERY = 600
LIMITS = os.path.expanduser("~/.gemini/antigravity-cli/usage-limits.json")
# The windows of the Gemini models and of the others the plan carries.
WINDOWS = (("gemini-5h", "5h"), ("gemini-weekly", "7d"))
# How full each conversation is, for the phone app: one small file a
# conversation, <id>.json, with the two numbers and when they were seen.
CONTEXT = os.path.expanduser("~/.config/baran/agy-context")
CONTEXT_KEPT = 200
CONTEXT_DAYS = 30
UUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CONVERSATION = re.compile(UUID + r"\Z")
# The only names ever removed from the folder: a record, and this writer's
# own temporary file.
RECORD = re.compile(UUID + r"\.json\Z")
TEMPORARY = re.compile(r"\." + UUID + r"\.[0-9a-f]{16}\.tmp\Z")


def buckets(data):
    """The quota buckets worth keeping: name -> remaining fraction and reset."""
    kept = {}
    for name, bucket in (data.get("quota") or {}).items():
        if isinstance(bucket, dict) and isinstance(bucket.get("remaining_fraction"), (int, float)):
            kept[name] = {"remaining_fraction": bucket["remaining_fraction"],
                          "reset_time": bucket.get("reset_time")}
    return kept


def context(data):
    """How full the model's window is, as Antigravity reports it: "ctx 8%"."""
    window = data.get("context_window")
    if not isinstance(window, dict):
        return ""
    size = window.get("context_window_size")
    if not isinstance(size, (int, float)) or size <= 0:
        return ""                    # the first redraw, before a model is known
    # Antigravity's own share: it counts against 512k, not the 1M it names.
    # Seen on agy 1.6.1.
    used = window.get("used_percentage")
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        tokens = window.get("total_input_tokens")
        if not isinstance(tokens, (int, float)):
            return ""
        used = tokens / size * 100
    return f"ctx {round(used)}%"


def context_record(data, now):
    """What is kept of one redraw, or None when it names no conversation or
    its numbers are not ones to trust."""
    window = data.get("context_window")
    name = data.get("session_id")
    if not isinstance(window, dict) or not isinstance(name, str) or not CONVERSATION.match(name):
        return None
    used, size = window.get("used_percentage"), window.get("context_window_size")
    if type(used) not in (int, float) or not 0 <= used <= 100:    # no NaN passes this
        return None
    if type(size) is float and size.is_integer():
        size = int(size)
    if type(size) is not int or not 0 < size <= 10 ** 9:
        return None
    return {"v": 1, "id": name, "used_percentage": used, "context_window_size": size, "ts": round(now, 3)}


def temporary_name(name):
    return f".{name}.{os.urandom(8).hex()}.tmp"


def keep_context(data, folder=None, now=None):
    """Stores the conversation's share of its window and drops the records
    past their age or number. The status line never fails or speaks over it."""
    handle = temporary = None
    try:
        folder = folder or CONTEXT
        now = time.time() if now is None else now
        record = context_record(data, now)
        if record is None:
            return
        os.makedirs(folder, mode=0o700, exist_ok=True)
        # Everything below goes through this one descriptor, so the folder
        # that was checked is the folder that is written.
        handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if os.fstat(handle).st_mode & 0o077:
            os.fchmod(handle, 0o700)
        state = os.fstat(handle)
        if not stat.S_ISDIR(state.st_mode) or state.st_uid != os.geteuid() or state.st_mode & 0o077:
            return
        name = temporary_name(record["id"])
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=handle)
        temporary = name
        with open(out, "w") as stream:
            os.fchmod(out, 0o600)
            json.dump(record, stream)
        os.replace(temporary, record["id"] + ".json", src_dir_fd=handle, dst_dir_fd=handle)
        temporary = None
        kept = []
        for name in os.listdir(handle):
            ours = RECORD.match(name)
            # A temporary file left by a redraw that was killed half way.
            if not ours and not TEMPORARY.match(name):
                continue
            found = os.stat(name, dir_fd=handle, follow_symlinks=False)
            if not stat.S_ISREG(found.st_mode):
                continue
            if now - found.st_mtime > (CONTEXT_DAYS * 86400 if ours else 60):
                os.unlink(name, dir_fd=handle)
            elif ours:
                kept.append((found.st_mtime, name))
        for _, name in sorted(kept)[:-CONTEXT_KEPT]:
            os.unlink(name, dir_fd=handle)
    except Exception:
        pass
    finally:
        try:
            if temporary:
                os.unlink(temporary, dir_fd=handle)
        except OSError:
            pass
        if handle is not None:
            os.close(handle)


def line(data, quota):
    parts = [(data.get("model") or {}).get("display_name") or "", context(data)]
    for name, label in WINDOWS:
        if name in quota:
            parts.append(f"{label} {round((1 - quota[name]['remaining_fraction']) * 100)}%")
    return " · ".join(p for p in parts if p)


def main(wrapped=None):
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    quota = buckets(data)
    if quota:
        try:
            with open(LIMITS + ".tmp", "w") as out:
                json.dump({"quota": quota, "plan": data.get("plan_tier"), "ts": time.time()}, out)
            os.replace(LIMITS + ".tmp", LIMITS)
        except OSError:
            pass
    keep_context(data)
    if wrapped:
        # The user's own status line: it gets what Antigravity sent and
        # its output is the line.
        try:
            done = subprocess.run(wrapped, shell=True, input=raw, capture_output=True, text=True, timeout=8)
            sys.stdout.write(done.stdout)
            return
        except (OSError, subprocess.SubprocessError):
            pass
    print(line(data, quota))


def read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def stored_at():
    return read(LIMITS).get("ts") or 0


def agy():
    return shutil.which("agy", path=os.environ.get("PATH", "") + os.pathsep + os.path.expanduser("~/.local/bin"))


def ours():
    """Only where `baran integrate antigravity` put this status line: taking
    the integration out also stops the refreshes."""
    line = (read(SETTINGS).get("statusLine") or {}).get("command", "")
    return "baran statusline antigravity" in line


def refresh(wait=25):
    """Antigravity gives the quota to its status line alone, so it is opened
    in a terminal of its own, with nothing typed and no model asked, until
    the status line has run once; then it is closed."""
    binary = agy()
    if not binary:
        return
    before = stored_at()
    # A folder Antigravity already trusts: elsewhere it stops to ask first.
    trusted = [d for d in read(SETTINGS).get("trustedWorkspaces") or [] if isinstance(d, str) and os.path.isdir(d)]
    pid, terminal = pty.fork()
    if pid == 0:
        try:
            os.chdir(trusted[0] if trusted else os.path.expanduser("~"))
            os.environ["TERM"] = "xterm-256color"
            os.execv(binary, [binary])
        finally:
            os._exit(127)
    deadline = time.time() + wait
    try:
        while time.time() < deadline and stored_at() <= before:
            # Read and dropped, or a full terminal would stall it.
            ready, _, _ = select.select([terminal], [], [], 0.5)
            if ready:
                try:
                    if not os.read(terminal, 65536):
                        break
                except OSError:
                    break
    finally:
        for sign in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(pid, sign)
                for _ in range(20):
                    if os.waitpid(pid, os.WNOHANG)[0]:
                        break
                    time.sleep(0.1)
                else:
                    continue
                break
            except (ProcessLookupError, ChildProcessError):
                break
        os.close(terminal)


def refresh_in_gui():
    """Over SSH on a Mac the shell sits in the Background session, where the
    Keychain that holds Antigravity's login does not answer; a one-shot
    launchd job in gui/<uid> runs in the login session."""
    label = "local.baran.antigravity-refresh"
    plist = os.path.join(os.environ.get("TMPDIR", "/tmp"), label + ".plist")
    with open(plist, "w") as out:
        out.write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key><array>
    <string>{sys.executable}</string><string>{os.path.realpath(__file__)}</string><string>--refresh</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict></plist>
""")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, plist], capture_output=True)


def refresh_if_stale():
    """For the phone app. Returns at once: Antigravity takes seconds to
    start, so the fresh numbers are there on the app's next look."""
    stored = read(LIMITS)
    now = time.time()
    if not ours() or not agy() or now - max(stored.get("ts") or 0, stored.get("tried") or 0) < REFRESH_EVERY:
        return
    stored["tried"] = now
    try:
        os.makedirs(os.path.dirname(LIMITS), exist_ok=True)
        with open(LIMITS + ".tmp", "w") as out:
            json.dump(stored, out)
        os.replace(LIMITS + ".tmp", LIMITS)
    except OSError:
        return
    manager = ""
    if sys.platform == "darwin":
        manager = subprocess.run(["launchctl", "managername"], capture_output=True, text=True).stdout.strip()
    if sys.platform == "darwin" and manager != "Aqua":
        refresh_in_gui()
    else:
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "--refresh"], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--refresh"]:
        refresh()
    elif sys.argv[1:2] == ["--refresh-if-stale"]:
        refresh_if_stale()
    elif sys.argv[1:2] == ["--wrap"] and len(sys.argv) == 3:
        main(sys.argv[2])
    else:
        main()
