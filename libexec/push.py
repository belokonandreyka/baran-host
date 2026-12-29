#!/usr/bin/env python3
"""Sends a push notification to the phones registered by the Mofuro app.

Phones registered through the push relay (baran.party) get the title and
text sealed with their own key (ChaCha20-Poly1305, seal.py): the relay holds
the APNs key and forwards the box, and only the phone can open it. Phones
from older app versions carry a raw APNs token instead; those are sent to
Apple directly and need the APNs key from the developer account here.

  baran push send "Title" "Body"    send to every registered phone
  baran push notify "Title" "Body"  same, but silent while the Mac is in use
  baran push send --kind ask ...    an agent waits on a question or a permission:
                                    the app lets it through Focus with its own sound
  baran push clear "Title"          the agent got its answer: phones take the
                                    notification off the screen (nothing is
                                    sent when no push is waiting from here)
  baran push send|notify --id ID .. the notification's own name (64 of A-Z a-z
  baran push clear --id ID "Title"  0-9 : . _ -): the clear takes off that one,
                                    and does nothing when a newer one waits
  baran push claude-hook            notify, fed by a Claude Code hook on stdin
  baran push codex-hook             the same for a Codex hook (Stop, PermissionRequest)
  baran push antigravity-hook       the same for an Antigravity CLI hook

Phones, ~/.config/baran/devices.json: written by the app over SSH.
Only for direct sending, ~/.config/baran/apns.json:
  {"team_id": "ABCDE12345", "key_id": "XYZ987ABCD", "key_path": "~/.config/baran/AuthKey_XYZ987ABCD.p8"}
Without phones the script does nothing and exits 0, so a hook never breaks
the agent.
"""
import base64
import json
import os
import re
import subprocess
import sys
import time

import hashlib
import settings

BASE = os.path.expanduser("~/.config/baran")
TOKEN_LIFETIME = 40 * 60  # Apple rejects tokens older than 1 h and ones renewed too often.
AWAY_AFTER = 180  # Seconds without keyboard or mouse before the owner counts as away.
HELD = 3  # Exit code of `send|notify --id` that sent nothing: held back, or no phone to send to.


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def raw_signature(der):
    """ECDSA signature: ASN.1 DER SEQUENCE{r, s} -> fixed 32+32 bytes, as JWT wants."""
    at = 2 + (der[1] & 0x7F if der[1] & 0x80 else 0)
    parts = []
    for _ in range(2):
        length = der[at + 1]
        number = der[at + 2:at + 2 + length]
        parts.append(number.lstrip(b"\x00").rjust(32, b"\x00"))
        at += 2 + length
    return b"".join(parts)


def provider_token(config):
    cache = os.path.join(BASE, "jwt-cache.json")
    try:
        saved = json.load(open(cache))
        if saved["key_id"] == config["key_id"] and time.time() - saved["iat"] < TOKEN_LIFETIME:
            return saved["jwt"]
    except Exception:
        pass
    issued = int(time.time())
    head = b64url(json.dumps({"alg": "ES256", "kid": config["key_id"]}).encode())
    claims = b64url(json.dumps({"iss": config["team_id"], "iat": issued}).encode())
    signing_input = f"{head}.{claims}".encode()
    der = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", os.path.expanduser(config["key_path"])],
        input=signing_input, capture_output=True, check=True).stdout
    jwt = f"{head}.{claims}.{b64url(raw_signature(der))}"
    try:
        with open(os.open(cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            json.dump({"key_id": config["key_id"], "iat": issued, "jwt": jwt}, out)
    except OSError:
        pass
    return jwt


def valid_id(value):
    """The notification id as the app takes it, or None: one that does not
    fit is left out, never an error."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9:._-]{1,64}", value) else None


def sealed_message(title, body, kind=None, host=None, ident=None):
    """What goes in the box: the relay never sees the kind either, and older
    apps skip the keys they do not know. Every push says where it came from
    (the app's id of this host, the herdr pane and socket the hook runs in):
    a tap opens that pane in its session, and a question's Allow / Deny
    buttons answer it there."""
    message = {"t": title, "b": body[:300]}
    if kind:
        message["k"] = kind
    if valid_id(ident):
        # The app takes off exactly this notification when a clear names it.
        message["n"] = ident
    pane = os.environ.get("HERDR_PANE_ID")
    # A herdr-core terminal: its address, and "hc" where the socket goes.
    core = None if pane else os.environ.get("HC_TERMINAL_ID")
    if host and (pane or core):
        message.update({"h": host, "p": pane or core})
        if core:
            message["s"] = "hc"
        elif os.environ.get("HERDR_SOCKET_PATH"):
            message["s"] = os.environ["HERDR_SOCKET_PATH"]
    return json.dumps(message, ensure_ascii=False)


def direct_payload(title, body, kind=None):
    """For phones on the old raw-token path, which have no box to read."""
    aps = {"alert": {"title": title, "body": body[:300]}, "sound": "default"}
    if kind == "ask":
        aps["interruption-level"] = "time-sensitive"
    return json.dumps({"aps": aps}, ensure_ascii=False)


def send_relayed(device, title, body, kind=None, ident=None):
    """(sent, gone): seals the text with the phone's key and hands it to the relay."""
    import seal
    key = base64.b64decode(device["key"])
    box = seal.seal(key, sealed_message(title, body, kind, device.get("host"), ident).encode())
    request = json.dumps({"sealed": base64.b64encode(box).decode()})
    result = subprocess.run(
        ["curl", "-sS", "--max-time", "15", "-o", "-", "-w", "\n%{http_code}",
         "-H", "content-type: application/json",
         "-H", f"authorization: Bearer {device['id']}.{device['secret']}",
         "--data-binary", "@-", device["relay"].rstrip("/") + "/v1/push"],
        input=request, capture_output=True, text=True)
    reply, _, status = result.stdout.rpartition("\n")
    if status == "200":
        return True, False
    print(f"{device.get('name', 'phone')}: relay {status} {reply.strip() or result.stderr.strip()}", file=sys.stderr)
    return False, status == "404"


# An agent's own process, by its command line: `claude`, `codex`, `pi`,
# `hermes`, `opencode`, or node/python running one of them.
AGENT = re.compile(r"(^|[\s/])(claude|codex|pi|hermes|opencode)(\s|$)")


def ancestors(pid=None):
    """Command lines from the parent process up to init."""
    lines, pid = [], pid or os.getppid()
    for _ in range(40):
        if pid <= 1:
            break
        result = subprocess.run(["ps", "-o", "ppid=", "-o", "args=", "-p", str(pid)],
                                capture_output=True, text=True)
        parent, _, args = result.stdout.strip().partition(" ")
        if result.returncode != 0 or not parent.isdigit():
            break
        lines.append(args.strip())
        pid = int(parent)
    return lines


def nested(lines=None):
    """True for an agent that another agent started: pi's collaborating
    subagents say so; for the rest, two agents in the process ancestry."""
    if int(os.environ.get("PI_COLLAB_SUBAGENT_DEPTH") or 0) > 0:
        return True
    lines = ancestors() if lines is None else lines
    return sum(1 for line in lines if AGENT.search(line)) >= 2


def quiet(kind):
    """The host settings hold back pushes that only say an agent finished;
    questions and permission requests always go out."""
    if kind == "ask":
        return False
    values = settings.load()
    inside = os.environ.get("HERDR_PANE_ID") or os.environ.get("HC_TERMINAL_ID")
    if values["quiet_outside_herdr"] and not inside:
        return True
    return values["quiet_subagents"] and nested()


def send(title, body, only_always=False, kind=None, tool=None, session_id=None, agent_id=None, ident=None):
    """`only_always`: just the phones that asked to hear even while the Mac is in use.
    `kind` "ask": the agent waits for an answer, not just finished.
    `tool`: the tool whose permission is asked for, for `clear`.
    `ident`: the notification id, for the phones and for `clear`."""
    ident = valid_id(ident)
    named = {"ident": ident} if ident else {}
    # Nothing went out and nothing failed: a caller that named its push is
    # told so and must not count it as waiting; one without an id gets 0
    # as ever.
    held = HELD if ident else 0
    if quiet(kind):
        return held
    try:
        devices = json.load(open(os.path.join(BASE, "devices.json")))
    except (OSError, ValueError):
        return held
    if only_always:
        devices = [d for d in devices if d.get("always")]
    if kind != "ask":
        # Phones that want only questions and permission requests.
        devices = [d for d in devices if not d.get("asks_only")]
    if not devices:
        return held
    gone, failed, reached = [], 0, []
    for device in [d for d in devices if d.get("relay")]:
        sent, lost = send_relayed(device, title, body, kind, **named)
        failed += not sent
        if sent:
            reached.append(device["id"])
        if lost:
            gone.append(device["id"])
    if reached:
        remember(title, tool, reached, session_id=session_id, agent_id=agent_id, **named)
    direct = [d for d in devices if d.get("token") and not d.get("relay")]
    try:
        config = json.load(open(os.path.join(BASE, "apns.json"))) if direct else None
    except (OSError, ValueError):
        config, direct = None, []
    jwt = provider_token(config) if direct else None
    payload = direct_payload(title, body, kind)
    for device in direct:
        host = "api.sandbox.push.apple.com" if device.get("env") == "sandbox" else "api.push.apple.com"
        result = subprocess.run(
            ["curl", "-sS", "--http2", "--max-time", "10", "-o", "-", "-w", "\n%{http_code}",
             "-H", f"authorization: bearer {jwt}",
             "-H", f"apns-topic: {device['bundle']}",
             "-H", "apns-push-type: alert",
             "-d", payload, f"https://{host}/3/device/{device['token']}"],
            capture_output=True, text=True)
        reply, _, status = result.stdout.rpartition("\n")
        if status == "200":
            continue
        failed += 1
        print(f"{device.get('name', 'phone')}: {status} {reply.strip() or result.stderr.strip()}", file=sys.stderr)
        if status == "410" or "BadDeviceToken" in reply:
            gone.append(device["token"])
    if gone:
        # Re-read: the filter above may have left phones out of `devices`.
        everyone = json.load(open(os.path.join(BASE, "devices.json")))
        with open(os.path.join(BASE, "devices.json"), "w") as out:
            json.dump([d for d in everyone if d.get("id") not in gone and d.get("token") not in gone],
                      out, indent=1)
    return 1 if failed else 0


def waiting_file(title, session_id=None):
    """One per place a push came from: the herdr pane or herdr-core terminal
    the hook runs in, else the title ("Claude · folder")."""
    place = os.environ.get("HERDR_PANE_ID") or os.environ.get("HC_TERMINAL_ID")
    key = f"{os.environ.get('HERDR_SOCKET_PATH', '')}|{place}" if place else f"title|{title}"
    if not place and session_id:
        key += f"|session|{session_id}"
    return os.path.join(BASE, "waiting", hashlib.sha256(key.encode()).hexdigest()[:24])


def remember(title, tool=None, devices=None, session_id=None, agent_id=None, ident=None):
    """A push from here is on the phones until `clear` takes it off.
    `devices`: the ids of the phones it reached; only they are told to drop
    it. iOS delivers few silent pushes an hour, and one spent on a phone
    that shows nothing is one a real question may then go without."""
    try:
        path = waiting_file(title, session_id)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            earlier = json.load(open(path)).get("devices") or []
        except (OSError, ValueError, AttributeError):
            earlier = []
        reached = sorted(set(earlier) | set(devices or []))
        with open(path, "w") as out:
            json.dump({"title": title, "tool": tool, "at": int(time.time()), "devices": reached,
                       "session_id": session_id, "agent_id": agent_id, **({"id": ident} if ident else {})}, out)
    except OSError:
        pass


def clear_relayed(device, title, ident=None):
    """Asks the relay for a silent push; a relay or phone that does not know
    it changes nothing here, and no phone is forgotten over it."""
    import seal
    key = base64.b64decode(device["key"])
    box = seal.seal(key, sealed_message(title, "", "clear", device.get("host"), ident).encode())
    subprocess.run(
        ["curl", "-sS", "--max-time", "10", "-o", os.devnull,
         "-H", "content-type: application/json",
         "-H", f"authorization: Bearer {device['id']}.{device['secret']}",
         "--data-binary", "@-", device["relay"].rstrip("/") + "/v1/clear"],
        input=json.dumps({"sealed": base64.b64encode(box).decode()}), capture_output=True, text=True)


def clear(title, tool=None, session_id=None, agent_id=None, match_agent=False, ident=None):
    """The agent that pushed from here has its answer (answered at the
    computer or from one of the phones): the phones drop the notification.
    `tool`: the tool that just ran; a push that waits on another tool's
    permission stays.
    `ident`: the notification that is over; a push with another id is a
    newer one and stays. A push kept without an id (another integration's,
    or a damaged note) is taken off the old way, by its pane alone."""
    ident = valid_id(ident)
    path = waiting_file(title, session_id)
    try:
        waiting = json.load(open(path))
    except (OSError, ValueError):
        if not session_id:
            return 0
        path = waiting_file(title)
        try:
            waiting = json.load(open(path))
        except (OSError, ValueError):
            return 0
        if not isinstance(waiting, dict) or waiting.get("session_id"):
            return 0
    if not isinstance(waiting, dict):
        return 0
    if match_agent and (waiting.get("agent_id") or None) != (agent_id or None):
        return 0
    if tool and waiting.get("tool") and waiting["tool"] != tool:
        return 0
    if not valid_id(waiting.get("id")):
        ident = None
    elif ident and waiting["id"] != ident:
        return 0
    try:
        os.remove(path)
    except OSError:
        pass
    try:
        devices = json.load(open(os.path.join(BASE, "devices.json")))
    except (OSError, ValueError):
        return 0
    # A marker from before 0.3.22 names no phones: all of them are told.
    reached = waiting.get("devices")
    for device in devices:
        if device.get("relay") and device.get("key") and (reached is None or device.get("id") in reached):
            clear_relayed(device, waiting.get("title") or title, **({"ident": ident} if ident else {}))
    return 0


def at_the_mac():
    """True while the keyboard or mouse was touched recently: the reply is on screen anyway."""
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=5).stdout
        idle = next(int(line.split("=")[-1]) for line in out.splitlines() if "HIDIdleTime" in line)
    except Exception:
        return False
    return idle / 1e9 < AWAY_AFTER


def notify(title, body, kind=None, ident=None):
    return send(title, body, only_always=at_the_mac(), kind=kind, **({"ident": ident} if ident else {}))


def excerpt(text, limit=160):
    """The opening words of a reply, on one line, without markdown marks."""
    text = " ".join(text.replace("**", "").replace("`", "").replace("#", "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def last_reply(event):
    """What Claude said last: from the hook input, else from the end of the transcript."""
    said = event.get("last_assistant_message")
    if isinstance(said, str) and said.strip():
        return said
    try:
        with open(event["transcript_path"], "rb") as transcript:
            transcript.seek(0, os.SEEK_END)
            transcript.seek(max(0, transcript.tell() - 400_000))
            lines = transcript.read().decode("utf-8", "replace").splitlines()
    except (KeyError, OSError):
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content") or []
        text = "\n".join(part.get("text", "") for part in content
                         if isinstance(part, dict) and part.get("type") == "text").strip()
        if text:
            return text
    return ""


def claude_hook():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    folder = os.path.basename(event.get("cwd") or "") or "Claude"
    name = event.get("hook_event_name")
    title = f"Claude · {folder}"
    # You answered, here or from a phone, and Claude went on.
    if name == "UserPromptSubmit":
        return clear(title)
    if name == "PostToolUse":
        return clear(title, tool=event.get("tool_name"))
    if name == "Stop":
        return notify(title, excerpt(last_reply(event)) or "Finished and is waiting for you.")
    # Claude stops and waits for you: these go out even while you are at the Mac.
    tool = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    if name == "PermissionRequest":
        what = tool.get("command") or tool.get("file_path") or tool.get("url") or ""
        detail = excerpt(f"{event.get('tool_name') or ''} {what}".strip(), 120)
        return send(title, "Needs permission" + (f": {detail}" if detail else ""), kind="ask",
                    tool=event.get("tool_name"))
    if name == "PreToolUse" and event.get("tool_name") == "AskUserQuestion":
        questions = tool.get("questions") or []
        asked = questions[0].get("question") if questions and isinstance(questions[0], dict) else ""
        return send(title, "Asks: " + excerpt(asked) if asked else "Has a question for you.", kind="ask")
    if name == "PreToolUse" and event.get("tool_name") == "ExitPlanMode":
        return send(title, "The plan is ready and waits for approval.", kind="ask")
    return notify(title, event.get("message") or "Needs your answer.")


def codex_hook():
    """Codex sends the reply itself on Stop; nothing is printed, so Codex
    reads no decision from this hook and carries on as it would."""
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(event, dict):
        return 0
    folder = os.path.basename(event.get("cwd") or "") or "Codex"
    title = f"Codex · {folder}"
    name = event.get("hook_event_name")
    session_id, agent_id = event.get("session_id"), event.get("agent_id")
    if name in ("UserPromptSubmit", "PostToolUse"):
        try:
            return clear(title, tool=event.get("tool_name") if name == "PostToolUse" else None,
                         session_id=session_id, agent_id=agent_id, match_agent=name == "PostToolUse")
        except Exception:
            return 0
    if name == "Stop":
        said = event.get("last_assistant_message")
        body = excerpt(said) if isinstance(said, str) and said.strip() else "Finished and is waiting for you."
        return send(title, body, only_always=at_the_mac(), session_id=session_id, agent_id=agent_id)
    if event.get("hook_event_name") == "PermissionRequest":
        tool = event.get("tool_input") or {}
        what = tool.get("command") if isinstance(tool, dict) else None
        if isinstance(what, list):
            what = " ".join(map(str, what))
        detail = excerpt(f"{event.get('tool_name') or ''} {what or ''}".strip(), 120)
        # It waits for an answer, so it goes out even while the Mac is in use (as Claude's does).
        return send(title, "Needs permission" + (f": {detail}" if detail else ""), kind="ask",
                    tool=event.get("tool_name"), session_id=session_id, agent_id=agent_id)
    return 0


def antigravity_asked(transcript):
    """(step, question) when the last thing in an Antigravity conversation
    is the agent asking the user: its `ask_question` call, with no result
    after it yet. None otherwise."""
    try:
        with open(transcript, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 200_000))
            lines = handle.read().decode("utf-8", "replace").strip().split("\n")
        last = json.loads(lines[-1])
    except (OSError, ValueError, IndexError):
        return None
    if not isinstance(last, dict) or last.get("type") != "PLANNER_RESPONSE":
        return None
    for call in last.get("tool_calls") or []:
        if not isinstance(call, dict) or str(call.get("name") or "").strip('"') != "ask_question":
            continue
        arguments = call.get("args")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        questions = (arguments or {}).get("questions") if isinstance(arguments, dict) else None
        first = questions[0] if isinstance(questions, list) and questions and isinstance(questions[0], dict) else {}
        return last.get("step_index"), str(first.get("question") or "")
    return None


def antigravity_marker(transcript):
    return os.path.join(BASE, "antigravity", hashlib.sha256(transcript.encode()).hexdigest()[:24])


def antigravity_watch(transcript, title, limit=1800, tick=1.0):
    """Antigravity runs no hook while it waits on a question, so from the
    start of a model call until its end (the marker the next hook leaves)
    the conversation file is watched for one."""
    marker = antigravity_marker(transcript)
    started = time.time()
    told = seen = None
    while time.time() - started < limit:
        time.sleep(tick)
        try:
            if os.path.getmtime(marker) >= started:
                return 0
        except OSError:
            pass
        asked = antigravity_asked(transcript)
        # Seen on two looks in a row: a call that is answered at once
        # (an automatic reply) is not a wait.
        if asked and asked[0] == seen and asked[0] != told:
            told = asked[0]
            send(title, "Asks: " + excerpt(asked[1]) if asked[1] else "Has a question for you.", kind="ask")
        seen = asked[0] if asked else None
    return 0


def antigravity_hook():
    """Antigravity CLI (`agy`) hooks: Stop when the turn is over, a
    permission it waits on, and PreInvocation when it goes on (you answered,
    so the phones drop the push). Nothing is printed: no decision is given."""
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(event, dict):
        return 0
    folder = os.path.basename(event.get("cwd") or "") or "Antigravity"
    title = f"Antigravity · {folder}"
    name = event.get("hookEventName")
    transcript = event.get("transcriptPath")
    if name in ("Stop", "PostInvocation") and isinstance(transcript, str):
        # The model call is over: whoever watches it for a question stops.
        marker = antigravity_marker(transcript)
        try:
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            with open(marker, "w"):
                pass
        except OSError:
            pass
    if name == "Stop":
        # Still going on by itself (a continuation, subagents): not yet yours.
        if event.get("continuationActive") or event.get("fullyIdle") is False:
            return 0
        return notify(title, "Finished and is waiting for you.")
    if name == "PermissionRequest":
        tool = event.get("toolName") or event.get("tool_name") or ""
        detail = excerpt(str(tool), 120) if tool else ""
        return send(title, "Needs permission" + (f": {detail}" if detail else ""), kind="ask")
    if name == "PreInvocation":
        result = clear(title)
        if isinstance(transcript, str):
            subprocess.Popen([sys.executable, os.path.realpath(__file__), "antigravity-watch", transcript, title],
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        return result
    return 0


def split_kind(args):
    """(kind, the rest) for `send|notify [--kind KIND] TITLE BODY`."""
    if len(args) >= 2 and args[0] == "--kind":
        return args[1], args[2:]
    return None, args


def split_options(args):
    """(kind, id, the rest) for `send|notify [--kind KIND] [--id ID] TITLE BODY`,
    the options in either order, each once. `--kind` is read as it always
    was; `--id` only while a title and a body are left after it, so every
    older call means, or fails, as it did."""
    kind = ident = None
    seen = set()
    while args and args[0] not in seen:
        if args[0] == "--kind" and len(args) >= 2:
            kind = args[1]
        elif args[0] == "--id" and len(args) >= 4:
            ident = args[1]
        else:
            break
        seen.add(args[0])
        args = args[2:]
    return kind, ident, args


def main(argv):
    kind, ident, rest = split_options(argv[2:])
    if argv[1:2] == ["send"] and len(rest) == 2:
        return send(rest[0], rest[1], kind=kind, ident=ident)
    if argv[1:2] == ["notify"] and len(rest) == 2:
        return notify(rest[0], excerpt(rest[1]), kind=kind, ident=ident)
    if argv[1:2] == ["clear"] and len(argv) == 3:
        return clear(argv[2])
    if argv[1:3] == ["clear", "--id"] and len(argv) == 5:
        return clear(argv[4], ident=argv[3])
    if argv[1:2] == ["claude-hook"]:
        return claude_hook()
    if argv[1:2] == ["antigravity-watch"] and len(argv) == 4:
        return antigravity_watch(argv[2], argv[3])
    if argv[1:2] == ["antigravity-hook"]:
        return antigravity_hook()
    if argv[1:2] == ["codex-hook"]:
        return codex_hook()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
