"""What works on this host for the Mofuro app, and the hooks it can set up.

  baran doctor [--json]              checks, versions and integrations
  baran integrate claude|codex|hermes|pi|antigravity|opencode           install or update one integration
  baran integrate claude|codex|hermes|pi|antigravity|opencode --remove  take it out again
  baran fix herdr                                  install herdr with its own installer

opencode is not in the list of integrations that the app reads, so the app
draws no Install button for it and `baran doctor` does not show the plugin's
state; only `baran integrate opencode` prints it.

The app runs these over SSH; --json is what it reads.
"""
import filecmp
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import settings

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
BASE = os.path.expanduser("~/.config/baran")
CLAUDE_SETTINGS = os.path.expanduser("~/.claude/settings.json")
CODEX_HOOKS = os.path.expanduser("~/.codex/hooks.json")
ANTIGRAVITY_SETTINGS = os.path.expanduser("~/.gemini/antigravity-cli/settings.json")
ANTIGRAVITY_HOOKS = os.path.expanduser("~/.gemini/config/hooks.json")
ANTIGRAVITY_EVENTS = ("Stop", "PermissionRequest", "PreInvocation", "PostInvocation")
CODEX_CONFIG = os.path.expanduser("~/.codex/config.toml")
CODEX_EVENTS = ("Stop", "PermissionRequest")
CODEX_CLEAR_EVENTS = {"UserPromptSubmit": (0, 116, 0), "PostToolUse": (0, 117, 0)}
# Stop: the reply. The others: Claude waits for you (a permission, a
# question, a plan to approve).
# UserPromptSubmit and PostToolUse: you answered, so the phones drop the push.
CLAUDE_EVENTS = (("Stop", None), ("PermissionRequest", None), ("PreToolUse", "AskUserQuestion|ExitPlanMode"),
                 ("UserPromptSubmit", None), ("PostToolUse", None))
PI_EXTENSIONS = os.path.expanduser("~/.pi/agent/extensions")
BUNDLED_PI = os.path.join(ROOT, "extensions", "baran-push.ts")
BUNDLED_HERMES = os.path.join(ROOT, "extensions", "hermes", "baran-push")
HERMES_HOME = os.path.expanduser("~/.hermes")
HERMES_PLUGIN = os.path.join(HERMES_HOME, "plugins", "baran-push")
BUNDLED_OPENCODE = os.path.join(ROOT, "extensions", "opencode", "baran-push")
LATEST = "https://baran.party/latest"
HC_RECOMMENDED = "0.1.23"


def version():
    source = open(os.path.join(ROOT, "bin", "baran"), encoding="utf-8").read()
    return re.search(r'VERSION = "([^"]+)"', source).group(1)


def latest():
    """The version on the main branch; None when offline."""
    try:
        with urllib.request.urlopen(LATEST, timeout=4) as response:
            found = re.search(r'VERSION = "([^"]+)"', response.read().decode("utf-8", "replace"))
            return found.group(1) if found else None
    except Exception:
        return None


def newer_than(a, b):
    parts = lambda v: [int(x) if x.isdigit() else 0 for x in v.split(".")]
    return parts(a) > parts(b)


def command_path():
    """How hooks should call baran: the link the user runs, not the file behind it."""
    return os.environ.get("BARAN_BIN") or shutil.which("baran") or os.path.join(ROOT, "bin", "baran")


def install_kind():
    if "/Cellar/" in ROOT or "/homebrew/" in ROOT or "/linuxbrew/" in ROOT:
        return "brew"
    if ROOT.startswith(os.path.realpath(os.path.expanduser("~/.local/share")) + "/"):
        return "script"
    return "other"


def update_command():
    return {
        "brew": "brew update && brew upgrade belokonandreyka/baran/baran",
        "script": "curl -fsSL https://baran.party/install.sh | sh",
    }.get(install_kind())


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None


# Checks

def tool(name):
    return shutil.which(name) or next((p for p in (os.path.expanduser("~/.local/bin/" + name), "/opt/homebrew/bin/" + name)
                                      if os.path.exists(p)), None)


def checks():
    found = []

    def check(key, title, ok, detail, fix=None):
        # `fix` names what the app can do about a failed check.
        found.append({"id": key, "title": title, "ok": bool(ok), "detail": detail, "fix": None if ok else fix})

    devices = read_json(os.path.join(BASE, "devices.json")) or []
    apns = read_json(os.path.join(BASE, "apns.json")) or {}
    key_file = os.path.expanduser(apns.get("key_path", "")) if apns else ""
    has_key = bool(key_file and os.path.exists(key_file))
    # Phones registered through the relay need no key here; only older, direct entries do.
    direct = [d for d in devices if d.get("token") and not d.get("relay")]
    if devices and not direct:
        check("apns", "Ключ сповіщень", True, "Не потрібен: пуші йдуть зашифрованими через релей baran.party")
    else:
        check("apns", "Ключ сповіщень", has_key,
              "~/.config/baran/apns.json і ключ .p8 на місці" if has_key
              else "Немає ~/.config/baran/apns.json або ключа .p8: пуші не підуть", fix="apns")

    check("devices", "Телефон", devices,
          f"Зареєстровано пристроїв: {len(devices)}" if devices
          else "Жоден телефон не зареєстрований: увімкніть сповіщення в застосунку", fix="devices")

    tools = [name for name in ("python3", "openssl", "curl") if not shutil.which(name)]
    http2 = bool(devices) and not direct  # the relay is plain HTTPS; HTTP/2 is only for talking to Apple
    if shutil.which("curl") and not http2:
        http2 = "HTTP2" in subprocess.run(["curl", "--version"], capture_output=True, text=True).stdout
    check("tools", "Інструменти для пушів", not tools and http2,
          "python3, openssl і curl з HTTP/2" if not tools and http2
          else "Бракує: " + ", ".join(tools + ([] if http2 else ["curl з HTTP/2"])))

    herdr, hc = tool("herdr"), tool("hc")
    # herdr-core (hc) serves the app the same way: sessions, sidebar and chat.
    # Released apps cannot use tmux; newer apps read `tmux_installed` instead.
    check("herdr", "herdr", herdr or hc,
          "Сесії, сайдбар і чат; herdr-core теж" if herdr and hc else "Сесії, сайдбар і чат" if herdr
          else "herdr-core: термінали, сайдбар і чат" if hc else "Не встановлено: лише звичайний термінал",
          fix="herdr")

    sftp = False
    try:
        sftp = any(re.match(r"\s*Subsystem\s+sftp\s", line, re.I) for line in open("/etc/ssh/sshd_config"))
        for name in os.listdir("/etc/ssh/sshd_config.d") if os.path.isdir("/etc/ssh/sshd_config.d") else []:
            sftp = sftp or any(re.match(r"\s*Subsystem\s+sftp\s", line, re.I)
                               for line in open(os.path.join("/etc/ssh/sshd_config.d", name), errors="replace"))
    except OSError:
        pass
    check("sftp", "Завантаження файлів", sftp, "SFTP увімкнений" if sftp else "SFTP не знайдено в sshd_config")
    return found


# Integrations

def claude_state():
    present = bool(shutil.which("claude")) or os.path.isdir(os.path.expanduser("~/.claude"))
    settings = read_json(CLAUDE_SETTINGS) or {}
    path = command_path()
    hooks = settings.get("hooks") or {}

    def commands(event):
        return [h.get("command", "") for entry in hooks.get(event) or [] for h in entry.get("hooks") or []]

    ours = [c for event in hooks for c in commands(event) if "baran push claude-hook" in c]
    line = (settings.get("statusLine") or {}).get("command", "")
    wraps_ours = calls_baran_statusline(line)
    placed = sorted(event for event in hooks if any("baran push claude-hook" in c for c in commands(event)))
    hooks_current = placed == sorted(e for e, _ in CLAUDE_EVENTS) and len(ours) == len(CLAUDE_EVENTS) \
        and all(c == f"{path} push claude-hook" for c in ours)
    if not ours and "baran statusline" not in line:
        state = "missing"
    elif hooks_current and (line == f"{path} statusline" or wraps_ours):
        state = "installed"
    elif hooks_current and "baran statusline" not in line:
        # Pushes work; another status line is kept, so limits do not refresh.
        state = "partial"
    else:
        state = "outdated"
    return {"id": "claude", "name": "Claude Code", "present": present, "state": state}


def calls_baran_statusline(command):
    """A status line of one's own that still feeds the limits: a script
    that runs `baran statusline` inside (its output may be thrown away)."""
    if not command or "baran statusline" in command:
        return False
    try:
        path = os.path.expanduser(command.strip().split()[0].strip("'\""))
        with open(path, encoding="utf-8", errors="replace") as script:
            return "baran statusline" in script.read(200_000)
    except (OSError, IndexError):
        return False


def codex_hooks_enabled():
    """Codex runs hooks.json only with `hooks = true` under [features]."""
    try:
        section = None
        for line in open(CODEX_CONFIG, encoding="utf-8"):
            stripped = line.strip()
            if stripped.startswith("["):
                section = stripped
            elif section == "[features]" and re.match(r"hooks\s*=\s*true\b", stripped):
                return True
    except OSError:
        pass
    return False


def codex_events():
    """Unknown versions preserve clear events already installed on this host."""
    events = list(CODEX_EVENTS)
    hooks = (read_json(CODEX_HOOKS) or {}).get("hooks") or {}
    existing = [event for event in CODEX_CLEAR_EVENTS if any(
        "baran push codex-hook" in h.get("command", "")
        for entry in hooks.get(event) or [] for h in entry.get("hooks") or [])]
    cli = tool("codex")
    if not cli:
        return events + existing
    try:
        done = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=3)
        found = re.fullmatch(r"codex-cli (\d+)\.(\d+)\.(\d+)\s*", done.stdout or "")
        if done.returncode == 0 and found:
            version = tuple(map(int, found.groups()))
            return events + [event for event, minimum in CODEX_CLEAR_EVENTS.items() if version >= minimum]
    except (OSError, subprocess.SubprocessError):
        pass
    return events + existing


def codex_state():
    present = bool(tool("codex")) or os.path.isdir(os.path.expanduser("~/.codex"))
    hooks = (read_json(CODEX_HOOKS) or {}).get("hooks") or {}
    path = command_path()
    events = codex_events()
    ours = [(event, h.get("command", "")) for event in hooks for entry in hooks.get(event) or []
            for h in entry.get("hooks") or [] if "baran push codex-hook" in h.get("command", "")]
    if not ours:
        state = "missing"
    elif sorted(e for e, _ in ours) == sorted(events) and all(c == f"{path} push codex-hook" for _, c in ours):
        # Hooks in the file do nothing until the feature is on.
        state = "installed" if codex_hooks_enabled() else "partial"
    else:
        state = "outdated"
    return {"id": "codex", "name": "Codex", "present": present, "state": state}


def enable_codex_hooks():
    """Puts `hooks = true` under [features] in ~/.codex/config.toml."""
    try:
        lines = open(CODEX_CONFIG, encoding="utf-8").read().splitlines()
        shutil.copy(CODEX_CONFIG, CODEX_CONFIG + ".bak-baran")
    except OSError:
        lines = []
    start = next((i for i, line in enumerate(lines) if line.strip() == "[features]"), None)
    if start is None:
        lines += ["", "[features]", "hooks = true"]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
        found = next((i for i in range(start + 1, end) if re.match(r"\s*hooks\s*=", lines[i])), None)
        if found is None:
            lines.insert(start + 1, "hooks = true")
        else:
            lines[found] = "hooks = true"
    os.makedirs(os.path.dirname(CODEX_CONFIG), exist_ok=True)
    with open(CODEX_CONFIG, "w", encoding="utf-8") as out:
        out.write("\n".join(lines).lstrip("\n") + "\n")


def atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=os.path.dirname(path), delete=False) as out:
            temporary = out.name
            out.write(text)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def integrate_codex(remove):
    data = read_json(CODEX_HOOKS)
    if data is None:
        if os.path.exists(CODEX_HOOKS):
            sys.exit("~/.codex/hooks.json is not valid JSON; not touching it")
        data = {}
    else:
        shutil.copy(CODEX_HOOKS, CODEX_HOOKS + ".bak-baran")
    hooks = data.setdefault("hooks", {})
    supported = codex_events() if not remove else []
    for event in (*CODEX_EVENTS, *CODEX_CLEAR_EVENTS):
        # Codex trust includes entry positions, so update existing commands in place.
        entries, installed = [], False
        for entry in hooks.get(event) or []:
            kept = []
            for hook in entry.get("hooks") or []:
                if "baran push codex-hook" not in hook.get("command", ""):
                    kept.append(hook)
                elif event in supported and not installed:
                    kept.append({**hook, "command": f"{command_path()} push codex-hook", "timeout": 15})
                    installed = True
            if kept or not entry.get("hooks"):
                entries.append({**entry, "hooks": kept})
        if event in supported and not installed:
            entries.append({"hooks": [{"type": "command", "command": f"{command_path()} push codex-hook", "timeout": 15}]})
        if entries:
            hooks[event] = entries
        else:
            hooks.pop(event, None)
    atomic_write(CODEX_HOOKS, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    if not remove and not codex_hooks_enabled():
        enable_codex_hooks()


def hermes_cli():
    return shutil.which("hermes") or next(
        (p for p in (os.path.expanduser("~/.local/bin/hermes"),) if os.path.exists(p)), None)


def hermes_files():
    """The plugin as it should be on this host, with the baran path filled in."""
    files = {}
    for name in sorted(os.listdir(BUNDLED_HERMES)):
        if name.endswith((".py", ".yaml")):
            text = open(os.path.join(BUNDLED_HERMES, name), encoding="utf-8").read()
            files[name] = text.replace("@BARAN@", command_path())
    return files


def hermes_enabled():
    """Listed under plugins.enabled in ~/.hermes/config.yaml."""
    try:
        inside = False
        for line in open(os.path.join(HERMES_HOME, "config.yaml"), encoding="utf-8"):
            if re.match(r"\s*enabled:\s*$", line):
                inside = True
            elif inside and re.match(r"\s*-\s*baran-push\s*$", line):
                return True
            elif inside and not re.match(r"\s*-", line):
                inside = False
    except OSError:
        pass
    return False


def hermes_state():
    # ~/.hermes alone proves nothing: other tools create it on machines
    # without Hermes.
    present = bool(hermes_cli())
    if not os.path.isdir(HERMES_PLUGIN):
        state = "missing"
    else:
        current = all(open(os.path.join(HERMES_PLUGIN, name), encoding="utf-8").read() == text
                      for name, text in hermes_files().items() if os.path.exists(os.path.join(HERMES_PLUGIN, name)))
        complete = all(os.path.exists(os.path.join(HERMES_PLUGIN, name)) for name in hermes_files())
        if not (current and complete):
            state = "outdated"
        else:
            state = "installed" if hermes_enabled() else "partial"
    return {"id": "hermes", "name": "Hermes", "present": present, "state": state}


def integrate_hermes(remove):
    cli = hermes_cli()
    if remove:
        if cli:
            subprocess.run([cli, "plugins", "disable", "baran-push"], capture_output=True, timeout=60)
        shutil.rmtree(HERMES_PLUGIN, ignore_errors=True)
        return
    if not cli:
        sys.exit("Hermes is not installed on this host")
    os.makedirs(HERMES_PLUGIN, exist_ok=True)
    for name, text in hermes_files().items():
        atomic_write(os.path.join(HERMES_PLUGIN, name), text)
    if not hermes_enabled():
        done = subprocess.run([cli, "plugins", "enable", "baran-push"], capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            sys.exit((done.stderr or done.stdout).strip() or "hermes plugins enable failed")


def opencode_config():
    """opencode's own config folder, found the way opencode 2.x finds it."""
    return os.environ.get("OPENCODE_CONFIG_DIR") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "opencode")


def opencode_cli():
    return tool("opencode") or next(
        (p for p in (os.path.expanduser("~/.opencode/bin/opencode"),) if os.path.exists(p)), None)


def opencode_version():
    """`opencode --version` prints the version and exits; it starts no service."""
    cli = opencode_cli()
    if not cli:
        return None
    try:
        done = subprocess.run([cli, "--version"], capture_output=True, text=True, errors="replace",
                              timeout=5, stdin=subprocess.DEVNULL)
        found = re.fullmatch(r"(?:opencode\s+)?v?(\d+\.\d+\.\d+[0-9A-Za-z.+-]*)\s*", done.stdout or "")
        return found.group(1) if done.returncode == 0 and found else None
    except (OSError, subprocess.SubprocessError):
        return None


def opencode_service():
    """(state, version) of opencode's background service, from the file it
    registers itself in. Only the version and the pid are taken from it: the
    password in the same file is never kept, and nothing is asked of the
    service, so nothing can start it.
    none: no file. running: 2.x and its process lives. stale: the process is
    gone. unsupported: 1.x, another major version or a file that names none."""
    path = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                        "opencode", "service.json")
    if not os.path.exists(path):
        return "none", None
    info = read_json(path)
    info = info if isinstance(info, dict) else {}
    version, pid = info.get("version"), info.get("pid")
    # Only something shaped like a version is repeated: the file also holds the password.
    version = version.lstrip("v") if isinstance(version, str) and re.fullmatch(
        r"v?\d{1,9}(\.\d{1,9}){1,2}([-+.][0-9A-Za-z.]{1,20})?", version) else None
    major = re.match(r"(\d+)\.", version or "")
    if not major or int(major.group(1)) != 2 or type(pid) is not int or pid <= 1:
        return "unsupported", version or None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "stale", version
    except OverflowError:
        return "unsupported", version
    except OSError:
        pass  # someone else's process: it lives
    return "running", version


def opencode_herdr_plugin():
    """herdr's own plugin (`herdr integration install opencode`) tells herdr
    which opencode session a pane shows. For opencode 2.x it is the folder
    herdr-opencode, named in cli.json; installed before opencode 2.x first
    ran, herdr sets up the 1.x files only: "outdated"."""
    folder = opencode_config()
    try:
        listed = "herdr-opencode" in open(os.path.join(folder, "cli.json"), encoding="utf-8",
                                           errors="replace").read()
    except OSError:
        listed = False
    if listed and os.path.exists(os.path.join(folder, "herdr-opencode", "tui.js")):
        return "installed"
    older = (os.path.join(folder, "plugins", "herdr-agent-state.js"), os.path.join(folder, "herdr-tui-session.js"),
             os.path.join(folder, "herdr-opencode", "tui.js"))
    return "outdated" if any(os.path.exists(path) for path in older) else "missing"


def opencode_status():
    state, version = opencode_service()
    return {"opencode_version": opencode_version(), "opencode_service": state,
            "opencode_service_version": version, "opencode_herdr_plugin": opencode_herdr_plugin()}


def opencode_plugin():
    # opencode 2.x loads every folder under plugins/ by its tui.js; no config file names it.
    return os.path.join(opencode_config(), "plugins", "baran-push")


def opencode_files():
    """The plugin as it should be on this host, with the baran path filled in."""
    files = {}
    for name in sorted(os.listdir(BUNDLED_OPENCODE)):
        if name.endswith(".js"):
            with open(os.path.join(BUNDLED_OPENCODE, name), encoding="utf-8") as source:
                files[name] = source.read().replace(
                    "@BARAN@", command_path().replace("\\", "\\\\").replace('"', '\\"'))
    return files


def opencode_present():
    return bool(opencode_cli()) or os.path.isdir(opencode_config())


def opencode_state():
    """Not among the report's integrations: the app offers no button for it,
    the pushes are set up by `baran integrate opencode` alone."""
    target = opencode_plugin()
    if not os.path.isdir(target):
        state = "missing"
    else:
        def same(name, text):
            try:
                with open(os.path.join(target, name), encoding="utf-8") as installed:
                    return installed.read() == text
            except (OSError, ValueError):
                return False
        state = "installed" if all(same(name, text) for name, text in opencode_files().items()) else "outdated"
    return {"id": "opencode", "name": "opencode", "present": opencode_present(), "state": state}


def integrate_opencode(remove):
    target = opencode_plugin()
    if remove:
        shutil.rmtree(target, ignore_errors=True)
        return
    if not opencode_present():
        sys.exit("opencode is not installed on this host")
    version = opencode_version()
    if version and not version.startswith("2."):
        sys.exit(f"opencode {version} is installed; the pushes need opencode 2.x")
    for name, text in opencode_files().items():
        atomic_write(os.path.join(target, name), text)


def pi_state():
    present = bool(shutil.which("pi")) or os.path.isdir(os.path.expanduser("~/.pi"))
    target = os.path.join(PI_EXTENSIONS, "baran-push.ts")
    if not os.path.exists(target):
        state = "missing"
    else:
        state = "installed" if filecmp.cmp(target, BUNDLED_PI, shallow=False) else "outdated"
    return {"id": "pi", "name": "pi", "present": present, "state": state}


def integrate_claude(remove):
    settings = read_json(CLAUDE_SETTINGS)
    if settings is None:
        if os.path.exists(CLAUDE_SETTINGS):
            sys.exit("~/.claude/settings.json is not valid JSON; not touching it")
        settings = {}
    else:
        shutil.copy(CLAUDE_SETTINGS, CLAUDE_SETTINGS + ".bak-baran")
    path = command_path()
    hooks = settings.setdefault("hooks", {})
    wanted = dict(CLAUDE_EVENTS)
    # Older versions hooked Notification; every event is cleaned of ours first.
    for event in list(hooks) + [e for e in wanted if e not in hooks]:
        entries = []
        for entry in hooks.get(event) or []:
            kept = [h for h in entry.get("hooks") or [] if "baran push claude-hook" not in h.get("command", "")]
            if kept:
                entries.append({**entry, "hooks": kept})
        matcher = wanted.get(event)
        if not remove and event in wanted:
            entry = {"hooks": [{"type": "command", "command": f"{path} push claude-hook"}]}
            if matcher:
                entry = {"matcher": matcher, **entry}
            entries.append(entry)
        if entries:
            hooks[event] = entries
        else:
            hooks.pop(event, None)
    if not hooks:
        settings.pop("hooks", None)
    line = (settings.get("statusLine") or {}).get("command", "")
    if remove:
        if "baran statusline" in line:
            settings.pop("statusLine")
    elif not line or "baran statusline" in line:
        # Someone else's status line stays; the limits then just do not refresh.
        settings["statusLine"] = {"type": "command", "command": f"{path} statusline"}
    os.makedirs(os.path.dirname(CLAUDE_SETTINGS), exist_ok=True)
    with open(CLAUDE_SETTINGS, "w", encoding="utf-8") as out:
        json.dump(settings, out, indent=2, ensure_ascii=False)
        out.write("\n")


def antigravity_hooks(path):
    """Our group in Antigravity's hooks file: one command per event."""
    return {**{event: [{"command": f"{path} push antigravity-hook", "timeout": 10, "type": "command"}]
               for event in ANTIGRAVITY_EVENTS}, "enabled": True}


def antigravity_line(path, line):
    """The status line command to set, or None to leave it alone. Someone
    else's line is kept: ours runs it and prints what it prints, and only
    reads the quota on the way."""
    plain = f"{path} statusline antigravity"
    if not line:
        return plain
    if "baran statusline antigravity" in line:
        wrapped = antigravity_wrapped(line)
        return plain + " --wrap " + shlex.quote(wrapped) if wrapped else plain
    return plain + " --wrap " + shlex.quote(line)


def antigravity_wrapped(line):
    """The user's own command inside our wrapping one, or None."""
    try:
        words = shlex.split(line)
    except ValueError:
        return None
    return words[-1] if len(words) >= 2 and words[-2] == "--wrap" else None


def antigravity_state():
    """Antigravity has two things to set up: the hooks that send pushes and
    the status line that records the plan quota. Someone else's status line
    not yet wrapped (set up before 0.3.26) is "partial": pushes, no quota."""
    present = bool(shutil.which("agy")) or os.path.isdir(os.path.dirname(ANTIGRAVITY_SETTINGS))
    path = command_path()
    line = ((read_json(ANTIGRAVITY_SETTINGS) or {}).get("statusLine") or {}).get("command", "")
    hooks = (read_json(ANTIGRAVITY_HOOKS) or {}).get("baran")
    line_ours = "baran statusline antigravity" in line
    if not hooks and not line_ours:
        state = "missing"
    elif hooks == antigravity_hooks(path) and line_ours and line == antigravity_line(path, line):
        state = "installed"
    elif hooks == antigravity_hooks(path) and line and not line_ours:
        state = "partial"
    else:
        state = "outdated"
    return {"id": "antigravity", "name": "Antigravity", "present": present, "state": state}


def write_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as out:
        json.dump(value, out, indent=2, ensure_ascii=False)
        out.write("\n")


def integrate_antigravity(remove):
    hooks = read_json(ANTIGRAVITY_HOOKS)
    if hooks is None and os.path.exists(ANTIGRAVITY_HOOKS) and os.path.getsize(ANTIGRAVITY_HOOKS):
        sys.exit("~/.gemini/config/hooks.json is not valid JSON; not touching it")
    hooks = hooks or {}
    if remove:
        if hooks.pop("baran", None) is not None:
            write_json(ANTIGRAVITY_HOOKS, hooks)
    else:
        hooks["baran"] = antigravity_hooks(command_path())
        write_json(ANTIGRAVITY_HOOKS, hooks)
    settings = read_json(ANTIGRAVITY_SETTINGS) or {}
    line = (settings.get("statusLine") or {}).get("command", "")
    if remove:
        if "baran statusline antigravity" not in line:
            return
        wrapped = antigravity_wrapped(line)
        if wrapped:
            settings["statusLine"]["command"] = wrapped
        else:
            settings.pop("statusLine")
    elif not line:
        # Antigravity's own line stays above ours.
        settings["statusLine"] = {"type": "command", "command": antigravity_line(command_path(), line),
                                  "stack_with_default": True}
    else:
        settings["statusLine"]["command"] = antigravity_line(command_path(), line)
    write_json(ANTIGRAVITY_SETTINGS, settings)


def integrate_pi(remove):
    target = os.path.join(PI_EXTENSIONS, "baran-push.ts")
    if remove:
        if os.path.exists(target):
            os.remove(target)
        return
    os.makedirs(PI_EXTENSIONS, exist_ok=True)
    shutil.copy(BUNDLED_PI, target)


def hc_version():
    path = tool("hc")
    if not path:
        return None
    try:
        result = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=3)
        if result.returncode != 0:
            return None
        tokens = result.stdout.split()
        if len(tokens) < 2 or tokens[0] != "hc":
            return None
        found = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)", tokens[1])
        return ".".join(str(int(part)) for part in found.groups()) if found else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def tmux_status():
    path = tool("tmux")
    status = {"tmux_installed": bool(path), "tmux_version": None, "tmux_warning": None,
              "tmux_server_running": False, "tmux_session_count": 0}
    if not path:
        return status
    try:
        result = subprocess.run([path, "-V"], capture_output=True, text=True, timeout=3)
        if result.returncode == 0:
            status["tmux_version"] = result.stdout.strip() or None
            found = re.fullmatch(r"tmux (?:next-)?(\d+)\.(\d+)[a-z]?(?:-rc\d*)?", result.stdout.strip())
            if found and tuple(map(int, found.groups())) < (3, 2):
                status["tmux_warning"] = "tmux 3.2 or newer is required for Mofuro terminal sessions"
    except subprocess.TimeoutExpired:
        status["tmux_server_running"] = None
        status["tmux_session_count"] = None
        return status
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        # -L overrides an inherited TMUX socket; list-sessions never starts a server.
        result = subprocess.run([path, "-L", "default", "list-sessions", "-F", "#{session_id}"],
                                capture_output=True, text=True, timeout=3)
        if result.returncode == 0:
            status["tmux_server_running"] = True
            status["tmux_session_count"] = len(result.stdout.splitlines())
        elif not any(text in result.stderr for text in ("no server running", "No such file or directory")):
            status["tmux_server_running"] = None
            status["tmux_session_count"] = None
    except (OSError, subprocess.SubprocessError):
        status["tmux_server_running"] = None
        status["tmux_session_count"] = None
    return status


def report():
    current = version()
    newest = latest()
    return {
        "version": current,
        "hc_version": hc_version(),
        **tmux_status(),
        **opencode_status(),
        "latest": newest,
        "install": install_kind(),
        "update_command": update_command(),
        "checks": checks(),
        "integrations": [claude_state(), codex_state(), hermes_state(), pi_state(), antigravity_state()],
        "settings": settings.load(),
    }


# The app shows the checks in its own language and looks the texts up by
# the Ukrainian originals, so those stay in --json; the terminal gets English.
ENGLISH = {
    "Ключ сповіщень": "Notification key",
    "Не потрібен: пуші йдуть зашифрованими через релей baran.party":
        "Not needed: pushes go encrypted through the baran.party relay",
    "~/.config/baran/apns.json і ключ .p8 на місці": "~/.config/baran/apns.json and the .p8 key are in place",
    "Немає ~/.config/baran/apns.json або ключа .p8: пуші не підуть":
        "No ~/.config/baran/apns.json or .p8 key: pushes will not go out",
    "Телефон": "Phone",
    "Зареєстровано пристроїв": "Devices registered",
    "Жоден телефон не зареєстрований: увімкніть сповіщення в застосунку":
        "No phone is registered: turn notifications on in the app",
    "Інструменти для пушів": "Tools for pushes",
    "python3, openssl і curl з HTTP/2": "python3, openssl and curl with HTTP/2",
    "Бракує": "Missing",
    "curl з HTTP/2": "curl with HTTP/2",
    "Сесії, сайдбар і чат; herdr-core теж": "Sessions, sidebar and chat; herdr-core too",
    "Сесії, сайдбар і чат": "Sessions, sidebar and chat",
    "herdr-core: термінали, сайдбар і чат": "herdr-core: terminals, sidebar and chat",
    "Не встановлено: лише звичайний термінал": "Not installed: a plain terminal only",
    "Завантаження файлів": "File upload",
    "SFTP увімкнений": "SFTP is on",
    "SFTP не знайдено в sshd_config": "SFTP not found in sshd_config",
}


def english(text):
    if text in ENGLISH:
        return ENGLISH[text]
    head, colon, tail = text.partition(": ")
    if colon and head in ENGLISH:
        return ENGLISH[head] + ": " + ", ".join(ENGLISH.get(part, part) for part in tail.split(", "))
    return text


def opencode_lines(data):
    """The terminal's lines about opencode; none on a host without it."""
    version, service = data.get("opencode_version"), data.get("opencode_service")
    plugin = data.get("opencode_herdr_plugin")
    if not version and service in (None, "none") and plugin in (None, "missing") and not opencode_cli():
        return []
    lines = [f"opencode {version}" if version else "opencode version unknown"]
    if version and not version.startswith("2."):
        lines.append("  warning: opencode 2.x is required for the Mofuro chat")
    named = f" ({data['opencode_service_version']})" if data.get("opencode_service_version") else ""
    lines.append("  opencode service: " + {
        "none": "no service file; opencode 2.x starts it when it runs",
        "running": "running" + named,
        "stale": "not running; the service file is left from a stopped one" + named,
        "unsupported": "version 1.x or unknown" + named + "; opencode 2.x is required",
    }.get(service, "status unknown"))
    lines.append("  herdr plugin for opencode: " + {
        "installed": "installed",
        "outdated": "set up for opencode 1.x only; run `herdr integration install opencode` again",
        "missing": "not installed; run `herdr integration install opencode`" if tool("herdr")
        else "not installed (no herdr here)",
    }.get(plugin, "status unknown"))
    return lines


def doctor(arguments):
    data = report()
    if "--json" in arguments:
        print(json.dumps(data, ensure_ascii=False))
        return 0
    newer = data["latest"] and newer_than(data["latest"], data["version"])
    print(f"baran {data['version']}" + (f" (newest {data['latest']})" if newer else ""))
    core_version = data.get("hc_version")
    if tool("hc"):
        print(f"hc {core_version}" if core_version else "hc version unknown")
    if core_version and newer_than(HC_RECOMMENDED, core_version):
        print(f"  warning: hc {HC_RECOMMENDED} is recommended for all features")
    if data.get("tmux_installed"):
        print(data.get("tmux_version") or "tmux version unknown")
        if data.get("tmux_warning"):
            print("  warning: " + data["tmux_warning"])
        running = data.get("tmux_server_running")
        detail = (f"running, sessions: {data['tmux_session_count']}" if running
                  else "not running, sessions: 0" if running is False else "status unknown")
        print("  tmux default server: " + detail)
    for line in opencode_lines(data):
        print(line)
    backends = [title for name, title in (("herdr", "herdr"), ("hc", "herdr-core")) if tool(name)]
    if data.get("tmux_installed"):
        backends.append("tmux")
    print("Terminal sessions: " + ("available (" + ", ".join(backends) + ")" if backends
                                   else "plain terminal only; install herdr, herdr-core or tmux for sessions"))
    for item in data["checks"]:
        detail = ("Not installed: tmux sessions only"
                  if item["id"] == "herdr" and not item["ok"] and data.get("tmux_installed")
                  else english(item["detail"]))
        print(("  ok   " if item["ok"] else "  --   ") + f"{english(item['title'])}: {detail}")
    for item in data["integrations"]:
        print(f"  {item['state']:9} {item['name']}" + ("" if item["present"] else " (not found here)"))
    return 0


def integrate(arguments):
    names = [a for a in arguments if not a.startswith("-")]
    actions = {"claude": (integrate_claude, claude_state), "codex": (integrate_codex, codex_state),
               "hermes": (integrate_hermes, hermes_state), "pi": (integrate_pi, pi_state),
               "antigravity": (integrate_antigravity, antigravity_state),
               "opencode": (integrate_opencode, opencode_state)}
    if len(names) != 1 or names[0] not in actions:
        print("usage: baran integrate claude|codex|hermes|pi|antigravity|opencode [--remove]", file=sys.stderr)
        return 2
    change, state = actions[names[0]]
    change("--remove" in arguments)
    print(f"{names[0]}: {state()['state']}")
    if names[0] == "hermes" and "--remove" not in arguments:
        print("Hermes loads plugins when it starts: restart running hermes sessions and the gateway.")
    if names[0] == "codex" and "--remove" not in arguments:
        print("If Codex asks on its next start, trust the new hooks.")
    return 0


def fix(arguments):
    if arguments == ["herdr"]:
        # herdr's own installer; it puts the binary on PATH (~/.local/bin).
        return subprocess.run("curl -fsSL https://herdr.dev/install.sh | sh", shell=True).returncode
    print("usage: baran fix herdr", file=sys.stderr)
    return 2


if __name__ == "__main__":
    mode, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("doctor", [])
    if "--help" in rest or "-h" in rest:
        print(__doc__.strip())
        sys.exit(0)
    sys.exit(integrate(rest) if mode == "integrate" else fix(rest) if mode == "fix" else doctor(rest))
