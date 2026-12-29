# baran-host

Host-side companion of **Mofuro**, an iOS SSH terminal for people who run coding
agents (pi, Claude Code, Codex) on their own machines. It runs on the machine
you connect to and does three things:

- `baran pair` shows a QR code in the terminal; the app scans it and gets the
  address, user, port and a freshly authorized SSH key (`--text` prints the same
  as one line to paste, for when the code cannot be scanned, e.g. `baran pair`
  runs in Mofuro's own terminal on the phone).
- `baran push` sends a push notification to your phone when an agent is waiting
  for you. The text is sealed on this machine with a key only your phone has,
  and goes through the push relay at baran.party, which holds the APNs key and
  cannot read it.
- `baran statusline` is a Claude Code status line that also records your plan
  limits, so the app can show them. Every five minutes it also asks Anthropic
  for the per-model weekly limits (Fable), using Claude Code's own login.
- `baran statusline antigravity` does the same for the Antigravity CLI
  (`agy`): a status line that records the Gemini quota of your plan and shows
  the model, how full the conversation is (`ctx`, as `agy` counts it) and the
  quota used (`baran integrate antigravity` sets it up).
- When the app looks at the usage, the host brings the numbers up to date
  without the CLIs running: it asks ChatGPT for the Codex limits with the
  login Codex keeps in `~/.codex/auth.json` (only read, never renewed), and
  opens `agy` for a few seconds with nothing typed so that its status line
  runs once. Each at most every 5 to 10 minutes; taking the Antigravity
  integration out stops its refreshes. Where the GitHub CLI is logged in, it
  also asks GitHub for the Copilot quotas of the month (chat, completions,
  premium requests), on a Mac with the token pi keeps in the Keychain
  (service `github-copilot-token`) if there is one, else with
  `gh auth token`, and keeps them in `~/.copilot/usage-limits.json`.

Needs Python 3 and nothing else. macOS and Linux.

## Install

```sh
curl -fsSL https://baran.party/install.sh | sh
```

That unpacks the tools into `~/.local/share/baran` and links `~/.local/bin/baran`
(on a Mac also into the Homebrew bin, so `baran` is on the PATH at once); run it
again to update. It needs curl, tar and python3. With Homebrew instead:

```sh
brew install belokonandreyka/baran/baran
```

The script also links the same tool as `mofuro`, after the app's name; both
names run the same commands, and hooks are always written with `baran`.

## Pair a machine

```sh
baran pair                    # new key for the phone + QR with everything
baran pair --no-key           # address only; choose the key in the app
baran pair --host 10.0.0.5 --port 2222 --name NAS
baran pair --text             # one line to paste instead of the QR (+ → Paste code)
```

By default this creates an ed25519 key, appends its public half to
`~/.ssh/authorized_keys` (comment `baran <date>`) and puts the private half
into the QR code only. Whoever photographs the code can log in as you: show it
to your own phone, then press Enter to wipe it from the screen.

## Notifications

Turn notifications on in the app: it registers the phone with the relay
(baran.party) and writes `~/.config/baran/devices.json` on every host over SSH,
with the relay address, the phone's id and secret, and the key that seals the
text (ChaCha20-Poly1305, `libexec/seal.py`). Apple and the relay see only
"new message" and the sealed box; the phone's notification extension opens it.
No APNs key is needed on the host.

Phones registered by older app versions carry a raw APNs token instead; those
are sent to Apple directly and need the key from the Apple developer account:

```
~/.config/baran/apns.json     {"team_id": "...", "key_id": "...", "key_path": "~/.config/baran/AuthKey_XXXX.p8"}
```

Without phones it does nothing and exits 0, so a hook never breaks an agent.

```sh
baran push send "Title" "Body"      # always
baran push send --kind ask "Title" "Body"  # a question or permission the agent waits on:
                                    # newer apps let it through Focus with its own sound
baran push notify "Title" "Body"    # silent while this Mac's keyboard or mouse is in use,
                                    # except for phones set to "even when I'm at the Mac"
```

### Claude Code

In `~/.claude/settings.json`:

```json
{
  "statusLine": {"type": "command", "command": "baran statusline"},
  "hooks": {
    "Stop": [{"hooks": [{"type": "command", "command": "baran push claude-hook"}]}],
    "PermissionRequest": [{"hooks": [{"type": "command", "command": "baran push claude-hook"}]}],
    "PreToolUse": [{"matcher": "AskUserQuestion|ExitPlanMode", "hooks": [{"type": "command", "command": "baran push claude-hook"}]}]
  }
}
```

The notification body is the opening of Claude's last reply. Through the relay
it travels sealed; only for direct (older) entries does it pass through Apple's
push service as plain text.

### Codex

`baran integrate codex` adds `baran push codex-hook` for Stop and
PermissionRequest to `~/.codex/hooks.json`. New entries go after existing hooks;
re-installing updates baran's entries in place, preserving hook trust positions.
Each baran command has a 15-second timeout.
It also clears delivered notifications on UserPromptSubmit (Codex 0.116.0+)
and PostToolUse (0.117.0+), using the same pane or terminal as the send hook.
Outside herdr, the notification title and Codex `session_id` identify it instead;
notifications left by older baran versions still clear through their title key. Only phones that
received the notification are told to clear it; older direct-APNs phones do
not support clearing. Setup checks `codex --version` and quietly omits the new
events on older versions. If the version is unknown, existing clear hooks are
preserved and accepted by doctor instead of being removed. Run `baran integrate codex` again
after upgrading; doctor marks an older hook setup as outdated.
Codex runs hooks only with `hooks = true` under `[features]` in
`~/.codex/config.toml`, and may ask to trust new ones.

The event contracts come from Codex's tagged sources:
[UserPromptSubmit in 0.116.0](https://github.com/openai/codex/blob/rust-v0.116.0/codex-rs/hooks/src/events/user_prompt_submit.rs)
reads JSON on stdin with `hook_event_name`, `cwd`, `session_id`, `prompt` and
other session metadata;
[PostToolUse in 0.117.0](https://github.com/openai/codex/blob/rust-v0.117.0/codex-rs/hooks/src/events/post_tool_use.rs)
also supplies `tool_name`, `tool_input`, `tool_response` and `tool_use_id`.
The preceding release schemas lack each event. A completed tool clears only
its own pending permission, with matching `agent_id` when present on either
side, while a new prompt clears any notification from
that pane. Codex 0.117.0's PostToolUse covers shell tools; later releases
support more tools.

`baran integrate antigravity` adds `baran push antigravity-hook` for Stop,
PermissionRequest, PreInvocation and PostInvocation as its own group `baran`
in `~/.gemini/config/hooks.json`, beside the groups of other tools, and sets
the status line that records the Gemini quota. A status line of your own stays:
ours runs it, prints what it prints and only reads the quota on the way, and
`--remove` puts your command back. `agy` runs no hook while a
question of its waits, so during a turn a small watcher reads the
conversation's transcript and sends the push once a question stands there.

### Hermes

`baran integrate hermes` installs the `baran-push` plugin into
`~/.hermes/plugins` and enables it. It pushes only from interactive (cli)
sessions: the reply, an approval request, a clarifying question. It clears the
notification at the next turn start (`pre_llm_call`), on the next API request
after a pending `clarify` is answered (`pre_api_request`), and after an approval decision (`post_approval_response`,
including denial). Send and clear commands run in order so a fast answer
cannot clear before the notification is sent. The pane/terminal (or title
outside herdr) identifies the notification, as for Codex. Gateway and scripted
sessions do not clear interactive notifications.

These hooks are documented in Hermes's
[tagged hook guide at v2026.4.30](https://github.com/NousResearch/hermes-agent/blob/v2026.4.30/website/docs/user-guide/features/hooks.md).
`pre_llm_call` supplies `session_id` and `platform` once per user turn;
`pre_tool_call` sends the `clarify` notification; the next `pre_api_request`
supplies `session_id` and `platform` and clears it (Hermes handles `clarify`
directly, without `post_tool_call`);
`post_approval_response` supplies `surface`, `session_key` and `choice`.
The turn/tool hook names already exist in the
[v2026.3.17 hook registry](https://github.com/NousResearch/hermes-agent/blob/v2026.3.17/hermes_cli/plugins.py).
`pre_api_request` is present by v2026.4.23; older tool payloads lack
`session_id`, so they may only clear at the next turn. The approval-response hook first appears in the v2026.4.30 tagged
registry (absent in v2026.4.23); v2026.4.30 is the verified baseline for all
three clearing paths. On older Hermes builds, optional
answer hooks are registered only if listed in `VALID_HOOKS`; otherwise clear
falls back to the existing turn-start hook. Re-run `baran integrate hermes`
to update the plugin; doctor reports old plugin files as outdated. Restart
Hermes sessions and the gateway to load it.

### pi

Copy `extensions/baran-push.ts` to `~/.pi/agent/extensions/`.

### opencode

`baran integrate opencode` puts the `baran-push` plugin into
`~/.config/opencode/plugins/baran-push/` (`$OPENCODE_CONFIG_DIR` or
`$XDG_CONFIG_HOME/opencode` when set). opencode 2.x loads every folder there
as a terminal plugin by its `tui.js`, in running terminals too, so no config
file of yours is touched; `--remove` deletes that folder and nothing else.
opencode 1.x is not supported. opencode is not in the list of integrations
that the app reads, so the app draws no Install button for it and
`baran doctor` does not show the plugin's state; only
`baran integrate opencode` prints it.

The plugin runs in the opencode terminal, not in the background service, so
it knows the herdr pane it is in. It pushes four events: a question form
(`form.created`), a permission request (`permission.asked`), the opening of
the reply when a turn finishes (`session.execution.succeeded`), and a turn
that stops with an error (`session.execution.failed`: `Stopped: ...`, once,
and no "finished" push for that turn). An interruption is not told. Every
push carries its own id (`baran push send|notify --id ID`: `form:<id>`,
`permission:<id>`, `done:<event id>`, `error:<event id>`), and its clear
(`baran push clear --id ID TITLE`) names the same one, so the app takes off
exactly that notification. A clear that names another id than the push
waiting from that pane does nothing: a newer push is on the phone; when
that push has no id (another integration sent it) the clear takes it off
as one without `--id` does. A `send|notify --id` that sent nothing (the Mac
in use, the quiet settings, no phone to send to) exits 3, so its sender
does not name it in a later clear; without `--id` the exit code is 0 as
before. The
service tells every terminal about every session. A push names the pane of
the terminal that sends it, so a terminal pushes only for the sessions that
were on its screen; a session that no terminal has shown (one made through
the API alone) sends nothing. A subagent (a session with a `parentID`) sends
no "finished" and no "stopped" push, and neither does a parent's turn that
only waits for a running subagent. A subagent's question or permission
request does go out, from its parent's terminal, whose screen shows it too.
A turn's error message is sent as one line of at most 120 characters with
your home folder written as `~`; a message that contains something that
looks like a credential (24 or more letters, digits or `_-+/=` in a row,
which includes a long path, or `sk-`, `ghp_`, `Bearer `, `-----BEGIN`) is
sent as `Stopped with an error.` instead. `opencode run` and `opencode mini`
load no terminal plugins and send nothing.

A phone shows one notification per pane, and every push replaces it. The
plugin remembers only that one: the last question or permission request it
sent, or the session whose "finished" or "stopped" push was last. It takes
the push off the phones (`baran push clear`) when that one is over: the
question is answered or cancelled, or the turn of the session that asked
ends, fails or is interrupted (a permission request of an interrupted turn
gets no answer event), or the session is deleted; for a "finished" push,
when its session goes on, is interrupted or is deleted. While the last push
is a question that is still open, no "finished" or "stopped" push is sent:
it would take the question's place on the phone. It is not sent later either. Within
one terminal at most one `baran push` runs, and at most one clear and one
send wait for it, the clear first; a newer send takes the place of the send
that waits and a newer clear the place of both. Nothing you would see is
lost by that: a phone shows only the newest notification of a pane.
A `baran push` that hangs holds back only the calls behind it, never the
terminal. The plugin remembers at most 200 sessions and forgets a session
when it is deleted.

Known limits:

- If two questions are open in one terminal and the newer one is answered
  first, the phone shows nothing while the older one still waits; opening
  the app shows the pane's state. The same happens when the newer question's
  push could not be sent.

- Two terminals on one session give two notifications: every terminal that
  has shown the session sends its own.
- Outside herdr, terminals with the same title (`opencode · folder`) share
  one notification on the phone and one "waiting" note on the host: the
  newest push replaces the other terminal's, and an answer in one terminal
  takes off a question that is still open in the other. In herdr every pane
  has its own.
- A notification is not cleared if the terminal that sent it was closed, or
  the plugin was reloaded, before the answer.
- A send that failed is not retried; the next event is sent as usual.

The events are those of the terminal plugin API at opencode's tag
[v2.6.7](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/plugin/src/tui/context.ts)
(`data.listen`), the same ones its own
[notification plugin](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/tui/src/feature-plugins/system/notifications.ts)
uses; folders under `plugins/` are found by
[discovery.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/tui/src/plugin/discovery.ts).

## Host status

`baran doctor` lists what works on this host (APNs key, registered phone, push
tools, herdr, tmux, SFTP), its version against the newest one, and the agent hooks.
A tmux-only host supports terminal sessions without herdr or herdr-core. Doctor
reports the raw `tmux -V` version and warns below the supported floor of 3.2,
including release candidates; `openbsd-X.Y` versions get no warning because their
version numbers do not map directly to upstream tmux. Newer tmux features are
optional. It checks only the default socket (`$TMUX_TMPDIR/tmux-UID/default`, or
`/tmp/tmux-UID/default`) of the SSH environment, which may differ from the user's
interactive shell, even when run inside another tmux server. It never starts a
server or creates sessions, but the probe may create the `tmux-UID` directory.
No custom socket option or socket scanning is provided. JSON adds `tmux_installed`
(boolean), `tmux_version` and `tmux_warning` (string or null),
`tmux_server_running` (boolean or null), and `tmux_session_count` (integer or null).
No server means false and zero sessions; a failed probe means null for both.

On a host with opencode, doctor names its version (`opencode --version`), the
state of its background service and whether herdr's own plugin for opencode
is set up (`herdr integration install opencode`; it tells herdr which session
a pane shows). The service state comes from the file the service registers
itself in (`~/.local/state/opencode/service.json`): only the version and the
pid are read, the password in that file is never printed, and nothing is
asked of the service, so doctor cannot start it. JSON adds `opencode_version`
(string or null), `opencode_service` (`none`: no file; `running`: 2.x and its
process lives; `stale`: the process is gone; `unsupported`: 1.x, another major
version or an unreadable file), `opencode_service_version` (string or null)
and `opencode_herdr_plugin` (`installed`, `outdated`: set up for opencode 1.x
only, or `missing`).

`baran integrate claude|codex|hermes|pi|antigravity|opencode` sets the hooks up and `--remove` takes them out;
`~/.claude/settings.json` is backed up to `settings.json.bak-baran` first, and
another Claude Code status line is left alone. The app runs both over SSH (long-press a
connection → Host status).

## Server view

`baran stats --json` reports CPU (each core over a quarter second), memory,
swap, network counters, disk, uptime and your user's busiest programs, one
line per program name. `baran ports --json` lists the TCP ports your
processes listen on, whether each answers HTTP and its page title. The app's
Usage sheet reads both every 2 seconds while its Servers tab is open; a dev
server that listens on 0.0.0.0 opens on the phone by the host's address.
See [CHANGELOG.md](CHANGELOG.md) for what each version brought.

## Attaching from the app

The app opens a herdr session with `baran attach SESSION`. On a Mac reached
over SSH that matters: a herdr server started from the SSH shell lives in a
Background session, and Keychain reads in its panes fail (Claude Code says
"Not logged in", token helpers return nothing). When the session's server is
not running yet, `baran attach` starts it as a launchd job in the GUI session
first, then attaches. On Linux it is plain `herdr --session SESSION`.

## Files the app and the host share

| File | Written by | Read by |
|---|---|---|
| QR payload: `{"herdr":1,"n":name,"h":host,"p":port,"u":user,"c":command,"s":ed25519 seed}`; with `--text`, `baran:` + its base64url | `baran pair` | app |
| `~/.config/baran/devices.json` (relay id, secret and seal key per phone; mode 600) | app | `baran push` |
| `~/.claude/usage-limits.json` | `baran statusline` | app |
| `~/.claude/usage-scoped.json` | `baran statusline` | app |
| `~/.codex/usage-limits.json` | `baran statusline --refresh-if-stale` | app |
| `~/.gemini/antigravity-cli/usage-limits.json` | `baran statusline antigravity` | app |

## License

MIT
