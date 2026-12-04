#!/usr/bin/env python3
"""Claude Code status line that also keeps ~/.claude/usage-limits.json fresh.

Claude Code hands the plan limits (5 hours, 7 days) only to the status line
command, so this is where the phone app gets them from. Sessions without plan
limits (API key, gateway) leave the file alone.

Install: copy to ~/.claude/ and point "statusLine" in ~/.claude/settings.json
at it: {"type": "command", "command": "python3 ~/.claude/claude-statusline.py"}
"""
import datetime
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

SCOPED = os.path.expanduser("~/.claude/usage-scoped.json")
REFRESH_EVERY = 300
# After a refusal (429 above all) the next try waits 5, 10, 20, 40, then 60
# minutes, or longer when the server says so: asking on every look keeps the
# limit tripped for days.
BACKOFF_MAX = 3600
PLAN_WINDOWS = {"session": "five_hour", "weekly_all": "seven_day"}


def save(path, value):
    try:
        with open(path + ".tmp", "w") as out:
            json.dump(value, out)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def token():
    """Claude Code's login: the Keychain on macOS, a file elsewhere."""
    try:
        try:
            raw = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                                 capture_output=True, text=True, timeout=10).stdout
        except OSError:
            raw = ""
        if not raw.strip():
            raw = open(os.path.expanduser("~/.claude/.credentials.json")).read()
        return json.loads(raw)["claudeAiOauth"]["accessToken"]
    except Exception:
        return None


def read_scoped():
    try:
        with open(SCOPED) as handle:
            stored = json.load(handle)
        return stored if isinstance(stored, dict) else {}
    except (OSError, ValueError):
        return {}


def user_agent():
    """The endpoint refuses unknown clients with a lasting 429 while Claude
    Code's own requests pass, so the request names the installed Claude Code."""
    version = "2.1.337"
    try:
        out = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=10).stdout.split()
        if out and out[0][:1].isdigit():
            version = out[0]
    except (OSError, subprocess.SubprocessError):
        pass
    return "claude-cli/%s (external, cli)" % version


def fetch():
    access = token()
    if not access:
        return None
    request = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
        "Authorization": "Bearer " + access, "anthropic-beta": "oauth-2025-04-20", "User-Agent": user_agent()})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def retry_after(error):
    try:
        return max(0, float(error.headers.get("Retry-After")))
    except (AttributeError, TypeError, ValueError):
        return 0


def note_failure(error, now=None):
    """Keeps the old numbers and says when to ask again."""
    now = now or time.time()
    stored = read_scoped()
    failures = int(stored.get("failures") or 0) + 1
    wait = min(BACKOFF_MAX, REFRESH_EVERY * 2 ** (failures - 1))
    stored.update(failures=failures, retry_at=now + max(wait, retry_after(error)))
    save(SCOPED, stored)


def may_ask(now=None):
    now = now or time.time()
    stored = read_scoped()
    return now >= (stored.get("retry_at") or 0) and now - (stored.get("tried") or 0) >= REFRESH_EVERY


def refresh(now=None):
    """Fetches the per-model weekly limits. Returns what it stored, or None."""
    now = now or time.time()
    try:
        usage = fetch()
    except Exception as error:
        note_failure(error, now)
        raise
    if usage is None:
        return None
    stored = {"scoped": [], "ts": now, "tried": now}
    for limit in usage.get("limits") or []:
        if limit.get("percent") is None:
            continue
        resets = limit.get("resets_at")
        window = {"used_percentage": limit["percent"],
                  "resets_at": datetime.datetime.fromisoformat(resets).timestamp() if resets else None}
        name = ((limit.get("scope") or {}).get("model") or {}).get("display_name")
        if limit.get("kind") == "weekly_scoped" and name:
            stored["scoped"].append({"name": name, **window})
        # Claude Code leaves a window out of the status line hand-off at times.
        elif limit.get("kind") in PLAN_WINDOWS:
            stored[PLAN_WINDOWS[limit["kind"]]] = window
    save(SCOPED, stored)
    return stored


def refresh_in_gui():
    """Over SSH on a Mac the shell sits in the Background session, where the
    Keychain answers errSecInteractionNotAllowed; a one-shot launchd job in
    gui/<uid> runs in the login (Aqua) session and can read it."""
    label = "local.baran.usage-refresh"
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
    before = stored_at()
    subprocess.run(["launchctl", "bootstrap", domain, plist], capture_output=True)
    for _ in range(40):
        time.sleep(0.5)
        if stored_at() > before:
            break
    subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)


def stored_at():
    return read_scoped().get("ts") or 0


def mark_tried(now=None):
    """Marked before asking: a refusal is not asked again on every look."""
    stored = read_scoped()
    stored["tried"] = now or time.time()
    save(SCOPED, stored)


def refresh_if_stale(now=None):
    """For the phone and Mac apps, which read the files and want them fresh
    even when no Claude Code status line has run for hours."""
    now = now or time.time()
    if now - stored_at() <= REFRESH_EVERY or not may_ask(now):
        return
    mark_tried(now)
    manager = ""
    if sys.platform == "darwin":
        manager = subprocess.run(["launchctl", "managername"], capture_output=True, text=True).stdout.strip()
    try:
        if sys.platform == "darwin" and manager != "Aqua":
            refresh_in_gui()
        else:
            refresh(now)
    except Exception as error:
        print(f"refresh failed: {error}", file=sys.stderr)


def main():
    if sys.argv[1:2] == ["--refresh-if-stale"]:
        refresh_if_stale()
        sys.exit(0)
    if sys.argv[1:2] == ["--refresh"]:
        try:
            print(json.dumps(refresh()))
        except Exception as error:
            print(f"refresh failed: {error}", file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    statusline()


def statusline():
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}

    limits = data.get("rate_limits") or {}
    windows = {k: limits.get(k) for k in ("five_hour", "seven_day") if limits.get(k)}
    if windows:
        save(os.path.expanduser("~/.claude/usage-limits.json"), {**windows, "ts": time.time()})
        try:
            stale = time.time() - os.path.getmtime(SCOPED) > REFRESH_EVERY
        except OSError:
            stale = True
        if stale and may_ask():
            # Touch first, so that a failing refresh is not retried on every redraw.
            try:
                os.utime(SCOPED) if os.path.exists(SCOPED) else save(SCOPED, {"scoped": [], "ts": 0})
                subprocess.Popen([sys.executable, os.path.realpath(__file__), "--refresh"], start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    parts = [(data.get("model") or {}).get("display_name") or ""]
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        used = (windows.get(key) or {}).get("used_percentage")
        if used is not None:
            parts.append(f"{label} {round(used)}%")
    print(" · ".join(p for p in parts if p))


if __name__ == "__main__":
    main()
