#!/usr/bin/env python3
"""Keeps ~/.copilot/usage-limits.json fresh for the phone and menu bar apps.

GitHub Copilot keeps the plan's monthly quotas (chat, completions, premium
requests) on GitHub alone. `--refresh-if-stale` asks GitHub for them, the
way the editors do, at most every five minutes. On a Mac it first uses the
token pi's Copilot footer keeps in the Keychain (service
`github-copilot-token`), which belongs to the account whose Copilot pi
actually uses; otherwise the login the GitHub CLI already has
(`gh auth token`). Either is only read. Without either, or without Copilot
on the account, the file gets no numbers.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

LIMITS = os.path.expanduser("~/.copilot/usage-limits.json")
URL = "https://api.github.com/copilot_internal/user"
REFRESH_EVERY = 300
KEYCHAIN_SERVICE = "github-copilot-token"


def read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save(value):
    try:
        os.makedirs(os.path.dirname(LIMITS), exist_ok=True)
        with open(LIMITS + ".tmp", "w") as out:
            json.dump(value, out)
        os.replace(LIMITS + ".tmp", LIMITS)
    except OSError:
        pass


def gh():
    return shutil.which("gh", path=os.pathsep.join(
        [os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin")]))


def keychain(reveal=False):
    """pi's Copilot token in the macOS Keychain: whether it is there, or with
    `reveal` its value. False/None elsewhere or when it is missing."""
    if sys.platform != "darwin":
        return None if reveal else False
    command = ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE] + (["-w"] if reveal else [])
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None if reveal else False
    if reveal:
        return (done.stdout.strip() or None) if done.returncode == 0 else None
    return done.returncode == 0


def token():
    """pi's Copilot token from the Keychain, else the GitHub CLI's login for
    github.com, or None."""
    found = keychain(reveal=True)
    if found:
        return found
    binary = gh()
    if not binary:
        return None
    try:
        done = subprocess.run([binary, "auth", "token", "--hostname", "github.com"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def windows(usage):
    """The quotas that have a limit: name, percent used, what is left of how
    many, when the month starts again."""
    resets = None
    try:
        resets = datetime.datetime.fromisoformat(usage["quota_reset_date_utc"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        pass
    found = []
    quotas = usage.get("quota_snapshots")
    for name, quota in (quotas if isinstance(quotas, dict) else {}).items():
        if not isinstance(quota, dict) or quota.get("unlimited") or quota.get("has_quota") is False:
            continue
        left = quota.get("percent_remaining")
        if not isinstance(left, (int, float)) or isinstance(left, bool):
            continue
        found.append({"name": name, "used_percent": round(min(100.0, max(0.0, 100 - left)), 2),
                      "remaining": quota.get("remaining"), "entitlement": quota.get("entitlement"),
                      "resets_at": resets})
    return sorted(found, key=lambda window: window["name"])


def fetch():
    access = token()
    if not access:
        return None
    request = urllib.request.Request(URL, headers={
        "Authorization": "token " + access, "Accept": "application/json", "User-Agent": "baran-host"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def refresh(now=None):
    """Asks once. A failure keeps the numbers that were there."""
    now = now or time.time()
    stored = read(LIMITS)
    # Marked first: a login that ran out is not asked about on every look.
    stored["tried"] = now
    save(stored)
    try:
        usage = fetch()
    except Exception as error:
        print(f"refresh failed: {error}", file=sys.stderr)
        return
    found = windows(usage or {})
    if found:
        save({"windows": found, "plan": (usage or {}).get("copilot_plan"), "ts": now, "tried": now})


def refresh_in_gui():
    """Over SSH on a Mac the shell sits in the Background session, where the
    Keychain that holds gh's login does not answer; a one-shot launchd job
    in gui/<uid> runs in the login session."""
    label = "local.baran.copilot-refresh"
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


def refresh_if_stale(now=None):
    now = now or time.time()
    if now - (read(LIMITS).get("tried") or 0) < REFRESH_EVERY or not (gh() or keychain()):
        return
    manager = ""
    if sys.platform == "darwin":
        manager = subprocess.run(["launchctl", "managername"], capture_output=True, text=True).stdout.strip()
    if sys.platform == "darwin" and manager != "Aqua":
        # The job marks the attempt itself; mark it here too, so that a job
        # that never starts is not set up again on every look.
        stored = read(LIMITS)
        stored["tried"] = now
        save(stored)
        refresh_in_gui()
    else:
        refresh(now)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--refresh"]:
        refresh()
    elif sys.argv[1:2] == ["--refresh-if-stale"]:
        refresh_if_stale()
