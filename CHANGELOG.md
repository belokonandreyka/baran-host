# Changelog

The Mofuro app shows the entries newer than the installed version next to its
update button. One version per `## ` heading, one change per `- ` line.

## 0.3.33

- The app is now called Mofuro. The command `mofuro` works beside `baran`; nothing changes for an existing setup, and `baran` stays.

## 0.3.32

- opencode 2.x agents can notify your phone: run `baran integrate opencode` once and restart opencode. You get a push when the agent asks a question, asks for permission, finishes its turn or stops with an error; the push of a question or permission goes away after you answer
- A push now carries its own id, so the answer to one question removes only that notification and not a newer one from the same terminal. Older versions of the app keep working as before

## 0.3.31

- The Antigravity (`agy`) status line keeps each conversation's context share for the Baran app, so an `agy` chat can show the exact percentage instead of tokens: only the share, the window size and the time are kept, in `~/.config/baran/agy-context/`, readable by you alone, at most 200 conversations and 30 days
- `baran doctor` names opencode on a host that has it: its version, its service and herdr's plugin for it

## 0.3.30

- The Antigravity (`agy`) status line shows how full the conversation is, as `agy` counts it: `Gemini Neon (High) · ctx 15% · 5h 3% · 7d 1%`. the share is `agy`'s own, which it counts against 512k tokens rather than the 1M window it names

## 0.3.29

- The Copilot quota shows the premium requests of the Copilot that pi uses: on a Mac the host now asks with the token pi keeps in the Keychain (`github-copilot-token`) and falls back to the GitHub CLI's login

## 0.3.28

- The Claude limits, the per-model weekly one (Fable) included, update again: the usage request names the installed Claude Code, whose own requests Anthropic answers while it kept refusing the host's

## 0.3.27

- The Claude limits catch up again after Anthropic refuses with "Too Many Requests": the host no longer asks on every look but waits 5, 10, 20, 40 minutes, then hourly (longer if the server says so), and keeps the last numbers meanwhile
- The Copilot quotas of the month (chat, completions, premium requests) are recorded for the apps, with the GitHub CLI's login, at most every five minutes
- A Codex or Hermes notification comes off the phones once you answer at the computer. Run `baran integrate codex` (or `hermes`) once more, or tap Update in the app
- `baran doctor` shows the herdr-core (`hc`) version, warns when it is older than 0.1.23, and reports tmux

## 0.3.26

- Your own Antigravity status line no longer hides the Gemini quota from the app: `baran integrate antigravity` now keeps it and runs it inside ours, so the line looks the same and the quota is recorded. `--remove` puts your command back. Run the command once more, or tap Update in the app
- `baran doctor` in a terminal is in English

## 0.3.25

- A push when the Antigravity CLI (`agy`) asks a question: it runs no hook while a question waits, so the host now watches the conversation during a turn. Run `baran integrate antigravity` once more, or take the update the app offers

## 0.3.24

- Pushes from the Antigravity CLI (`agy`): when it finishes a turn or waits on a permission, and the push comes off the phones when it goes on. `baran integrate antigravity` now adds its hooks as well; the app offers the update

## 0.3.23

- The Gemini quota of the Antigravity CLI (`agy`) in the app's usage, next to Claude and Codex: `baran integrate antigravity` sets a status line that records it (needs Baran 1.0.8 build 27 on the phone)
- The Codex and Gemini limits no longer stand still while their CLIs are not used: when the app looks, the host asks ChatGPT with Codex's own login (only read, never renewed) and opens Antigravity for a few seconds with nothing typed, each at most every 5 to 10 minutes

## 0.3.22

- `baran push clear` tells only the phones the push reached: a phone set to "questions and permissions only" was sent a silent push after every turn it never heard about, and iOS delivers so few silent pushes an hour that the ones that mattered could be dropped

## 0.3.21

- A question you answered at the computer or on another phone comes off the phones' screens: `baran push clear`, sent by the Claude Code hooks and the pi extension (needs Baran 1.0.6 build 22 on the phone)
- Claude Code gets two more hooks for this; the app offers to update them

## 0.3.20

- The stock phrases in pushes ("Asks: …", "Needs permission", "Finished and is waiting for you.") are in English; the app shows them in the phone's language

## 0.3.19

- `baran pair` on a Mac puts its Bonjour name (`Name.local`) into the code, so the saved host survives a new address from the router

## 0.3.18

- `baran stats`: CPU, memory, network, disk and the busiest processes, for the app's server view
- `baran ports`: dev servers your processes listen on, with the page title, ready to open from the phone
- Pushes and quiet mode recognise herdr-core terminals

## 0.3.17

- Phones can ask for questions and permission requests only

## 0.3.16

- Host settings the app changes: quiet nested agents, quiet outside herdr, background git fetch
- pi subagents follow the quiet nested agents setting

## 0.3.15

- Every push names its pane
- pi subagents no longer send "finished" pushes

## 0.3.14

- A Codex permission request reaches the phone even while you use the Mac

## 0.3.13

- Questions and permission requests arrive as their own, louder kind of push and say where they were asked
- A status line script that runs `baran statusline` counts as installed

## 0.3.10

- `baran pair` uses the LAN address, not a VPN or proxy tunnel's
- The installer links into Homebrew's bin on a Mac

## 0.3.9

- `baran attach` starts a stopped herdr server in the GUI session first

## 0.3.8

- Pushes go through the baran.party relay, sealed on the host with a key only your phone has
