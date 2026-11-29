#!/usr/bin/env python3
"""Keeps ~/.codex/usage-limits.json fresh for the phone app.

Codex writes its plan limits into the session files of the CLI, so they
stand still while the CLI is not used. `--refresh-if-stale` asks ChatGPT for
them with the login Codex keeps in ~/.codex/auth.json, at most every five
minutes. The login is only read: when it has run out, Codex renews it the
next time it starts, and until then the limits stay as they were.
"""
import json
import os
import sys
import time
import urllib.request

AUTH = os.path.expanduser("~/.codex/auth.json")
LIMITS = os.path.expanduser("~/.codex/usage-limits.json")
URL = "https://chatgpt.com/backend-api/wham/usage"
REFRESH_EVERY = 300


def read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save(value):
    try:
        with open(LIMITS + ".tmp", "w") as out:
            json.dump(value, out)
        os.replace(LIMITS + ".tmp", LIMITS)
    except OSError:
        pass


def windows(usage):
    """The plan's windows as the app reads Codex's own: percent used, length
    in minutes, when it starts again."""
    found = []
    limit = usage.get("rate_limit") or {}
    for key in ("primary_window", "secondary_window"):
        window = limit.get(key)
        if not isinstance(window, dict) or window.get("used_percent") is None:
            continue
        seconds = window.get("limit_window_seconds") or 0
        found.append({"used_percent": window["used_percent"], "window_minutes": int(seconds // 60),
                      "resets_at": window.get("reset_at")})
    return found


def fetch():
    tokens = read(AUTH).get("tokens") or {}
    access = tokens.get("access_token")
    if not access:
        return None
    request = urllib.request.Request(URL, headers={
        "Authorization": "Bearer " + access, "chatgpt-account-id": tokens.get("account_id") or "",
        "User-Agent": "baran-host"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def refresh_if_stale(now=None):
    now = now or time.time()
    stored = read(LIMITS)
    if now - (stored.get("tried") or 0) < REFRESH_EVERY:
        return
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
        save({"windows": found, "plan": (usage or {}).get("plan_type"), "ts": now, "tried": now})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--refresh-if-stale"]:
        refresh_if_stale()
