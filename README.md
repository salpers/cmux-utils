# cmux-utils

[![CI](https://github.com/salpers/cmux-utils/actions/workflows/ci.yml/badge.svg)](https://github.com/salpers/cmux-utils/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Tools for coding-agent sessions in [cmux](https://cmux.com). One package, one command per tool:

- [`cmux-wake`](#cmux-wake): let a session wait for a time or an event, then wake it.
- [`cmux-park`](#cmux-park): stop an idle session to free its memory, keep its tab, resume it on a keypress.

Upgrading from `cmux-wake` 0.4: the package, the state and config folders and the panel file were renamed. Stop the ticker, then run

```console
uv tool uninstall cmux-wake && uv tool install git+https://github.com/salpers/cmux-utils
mv ~/.local/state/cmux-wake ~/.local/state/cmux-utils
mv ~/.config/cmux-wake ~/.config/cmux-utils      # only if you have a config.json
rm ~/.config/cmux/sidebars/cmux-wake.js
cmux-wake dock
```

## cmux-wake

Tell a coding agent in [cmux](https://cmux.com) to come back later, at a time or when something happens. `cmux-wake` wakes the session when the wait is over and lists every session that is waiting.

```console
$ cmux-wake add --at "2026-12-02 08:50" --note "revert" "Run revert.sql and report the row counts"
3f9a1c: waiting on Wed 02 Dec 08:50 (claude)

$ cmux-wake add --when "gh release view v2.4.0" --every 10m --note "v2.4.0" "v2.4.0 is out. Run the backfill."
b71e04: waiting on every 10m: gh release view v2.4.0 (claude)

$ cmux-wake list
ID      WAITING ON                                                                NOTE    WORKSPACE     AGENT
b71e04  every 10m: gh release view v2.4.0  [last check Mon 30 Nov 11:40: exit 1]  v2.4.0  Deletion      claude
3f9a1c  Wed 02 Dec 08:50                                                          revert  Feature flag  claude
```

Agents can already schedule themselves with `/loop` or a cron tool, but that schedule lives inside the session. You cannot see which sessions are waiting, a closed session never wakes, and waiting for an event means a polling loop that spends tokens on every check.

With `cmux-wake` the waits live outside the sessions. A condition is a shell command that a ticker runs, so the agent uses no tokens until it exits 0. A session that was closed in the meantime is resumed in a new tab of its workspace.

## Install

Needs macOS, cmux 0.65 or newer and Python 3.9 or newer (the system Python works).

```sh
uv tool install git+https://github.com/salpers/cmux-utils   # or pipx install, same URL
cmux-wake dock                                             # start the ticker and show the panel
```

Then teach your agents. In Claude Code:

```
/plugin marketplace add salpers/cmux-utils
/plugin install cmux-utils@cmux-utils
```

For any other agent, copy [`skills/cmux-wake/SKILL.md`](skills/cmux-wake/SKILL.md) into its skills folder or paste it into `AGENTS.md`.

## Use

You rarely type these yourself. You say "come back to this on Wednesday morning" or "pick this up once the release is out", and the agent runs `cmux-wake add` from its own terminal.

```sh
cmux-wake add --at 08:50 "<prompt>"                  # next 08:50, local time
cmux-wake add --at "2026-12-02 08:50" "<prompt>"
cmux-wake add --in 2h30m "<prompt>"
cmux-wake add --when "<command>" --every 10m "<prompt>"   # ends when the command exits 0
cmux-wake add --fresh --when "<command>" "<prompt>"       # hand it to a new session instead
cmux-wake add --surface <surface-id> --in 5m "<prompt>"   # wake the session in another surface
cmux-wake add --surface <surface-id> --session <session-id> --in 5m "<prompt>"   # and resume it if it has exited

cmux-wake list
cmux-wake rm <id>
```

The prompt is what the session receives when it wakes. `--note` sets a short label for the list and for the pill each wait gets in the cmux sidebar.

A `--when` command runs in the directory where the wait was added, at most once per `--every` (default `5m`), with a 60 second limit. Its output is passed on to the agent.

```sh
--when "gh pr view 123 --json state -q .state | grep -q MERGED"   # a PR was merged
--when "test -e /tmp/export-done"                                 # a file appeared
--when "curl -fsS https://example.com/health"                     # a service is up
```

`--surface <id>` adds the wait for the session in another cmux surface, for example from a script in the Dock. The wait then belongs to that session: its agent, session id, config directory, workspace and the directory it was started in (where it is resumed) come from `cmux sessions list --surface <id>`, and only what that surface has no record of falls back to the terminal that ran `add`. A `--when` command still runs where the wait was added.

When a Claude Code session exits cleanly, cmux forgets it, so `--surface` alone finds nothing to resume and the wait can only notify. If you know the session id, pass `--session <id>` as well. With no record for that surface, the wait resumes that session with `claude --resume` in the directory `add` ran in (so run it from the session's directory), with the `CLAUDE_CONFIG_DIR` and workspace of the terminal that ran `add`. If the surface does have a record and it names a different session, `add` refuses rather than wake the session that is there now. If it names the same session, `--session` changes nothing.

### Hand a wait to a fresh session

By default a wait wakes the session that added it, and that is what agents use unless told otherwise. With `--fresh` it starts a new session of the same agent instead, in a new tab of the same workspace, and leaves the session that added it alone. Use it to branch work off: "once review feedback lands on #123, have someone address it" while you carry on here, or when the follow-up has nothing to do with the session's own task, such as a scheduled sweep that filed an upstream issue.

```sh
cmux-wake add --fresh --when "gh pr view 123 --json reviews -q '.reviews | length' | grep -qv '^0$'" \
  "Review feedback landed on PR #123 in ~/git/app. Read every comment, fix what is right, push."
```

The new session starts with only the prompt, so write it for a reader who has no context. It keeps the config directory of the session that added it. `--surface` still works with `--fresh`: the new session then takes its agent, config directory and workspace from that surface.

### Keep watching

A wait fires once. To follow something over time, such as every new comment on an issue, the woken session adds the next wait itself before it finishes. The condition compares against the last value the session saw, so it fires on the next change and not on the one just handled:

```sh
# true once the issue was updated after 10:00, the last update this session handled
cmux-wake add --when "gh issue view 123 -R org/repo --json updatedAt -q .updatedAt | grep -qvx 2026-12-01T10:00:00Z" \
  --every 15m --note "org/repo#123" "<what to do, and to re-add this wait with the new updatedAt>"
```

Combined with `--fresh`, the first change starts a new session, and from then on that session re-adds plain waits and so wakes itself. The session that added the first wait is never woken. The chain ends when a session decides it is done (the issue is closed) and adds no further wait, and the panel then no longer lists it.

## The panel and the ticker

`cmux-wake dock` does two things. It starts the ticker, `cmux-wake watch`, in a cmux Dock terminal, where it checks the clock and the conditions every 30 seconds. And it shows the waiting sessions as a panel in the right sidebar (the Custom button), each with a countdown. Click a row to jump to its session.

The panel is a [cmux custom sidebar](https://cmux.com/docs/custom-sidebars), which is a beta feature of cmux. Such a sidebar cannot read files, so `cmux-wake` writes the waits into `~/.config/cmux/sidebars/cmux-utils.js` and rewrites that file whenever they change. The panel turns red when the ticker has stopped.

The ticker has to run inside cmux, because by default cmux only accepts commands from its own terminals. Nothing fires while it is not running, so `add` and `list` warn you when the last check is more than two minutes old. A wait that came due in the meantime fires on the next check and says how late it is.

## Agents

| Agent | Session is running | Session is gone | `--fresh` |
| --- | --- | --- | --- |
| Claude Code | `cmux agent message`, delivered through cmux's hooks without typing into the terminal | `claude --resume <id> "<prompt>"` in a new tab of the same workspace | `claude "<prompt>"` in a new tab |
| Codex | typed into the terminal, because its hooks cannot wake an idle session | `codex resume <id> "<prompt>"` in a new tab | `codex "<prompt>"` in a new tab |
| none (plain shell) | a cmux notification for you | the same | the same |

The agent, its session id and its config directory (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) come from `cmux sessions`, so a session with a non-default config directory resumes with the same one.

cmux wakes an idle Claude Code session through a hook that gives up after 24 hours, so a message to a session that has been idle longer stays queued until someone types there. When `cmux-wake` messages an idle session, it keeps the message id on the finished wait, and from 30 seconds after delivery each check looks it up in `cmux agent inbox`. If it is still queued and the same session is still alive and idle in that surface, it types one line into the terminal (`cmux send`) that tells the agent to read its inbox, and submitting that line delivers the message. A session that is working or waiting on input is left alone, because cmux delivers at its next step. A session that has exited or left that surface is never typed into, because the shell left there would run the line as a command. If `cmux send` refuses because someone is typing there or a dialog is open, it is not forced and the next check tries again. Each message is nudged at most once, each surface at most once per check, and a message that was delivered in the meantime is not nudged at all.

When a wait fires, the session is looked up by its id, so a session that was resumed in another tab in the meantime, by you or by an earlier wait, gets the message there and is not started a second time. It counts as gone only when cmux reports that its process has exited. If several waits for one closed session come due together, the first resumes it and the others wake it on the next check.

To start your agent through a wrapper, or to add another agent, override the adapter in `~/.config/cmux-utils/config.json`:

```json
{
  "agents": {
    "claude": { "resume": ["my-wrapper", "--resume", "{session}", "{prompt}"], "start": ["my-wrapper", "{prompt}"] },
    "myagent": { "deliver": "type", "resume": "myagent --profile \"$(basename {home})\" --continue {session} {prompt}" }
  }
}
```

`deliver` is `message` (cmux hooks) or `type` (keystrokes). `resume` continues a session and `start` opens a new one for `--fresh`; an agent you add needs `start` only if you use `--fresh` with it. Each is an argument list, or a string when you need a shell snippet. `{session}`, `{prompt}` and `{home}` (the config directory, empty for the default one) are filled in, already quoted in a string. Keys you leave out keep their defaults.

## Limits

- The Mac has to be awake and cmux has to be running. A wait that comes due while the lid is closed fires late.
- The ticker runs each `--when` command as you, with your credentials. Only add conditions you would run yourself.
- A condition that never becomes true waits until you `rm` it. The list shows its last exit code.
- Codex support is written from its documentation and has not been tested against a live Codex session.

Waits are plain JSON files in `~/.local/state/cmux-utils/waits/`, so you can read or delete one by hand.

## cmux-park

A long-running agent session holds a few hundred MB while it sits idle. `cmux-park` stops the agent's process and keeps its cmux tab. The tab shows the last screen of the session and a "parked" line, and its title gets a `⏸` in front. Scroll and read as long as you like. The first key you press resumes the session with its full history, and the title comes back.

```console
cmux-park now                      # park the session that runs this
cmux-park now <surface-id>         # park the session in another cmux surface; the 8 characters sweep prints are enough
cmux-park sweep --dry-run          # show which sessions have been idle long enough
cmux-park sweep                    # park them
cmux-park sweep --older 3d         # with another idle time than the configured one
cmux-park list                     # what is parked, with the command that resumes each by hand
cmux-park pin <surface-id>         # never park this one; unpin undoes it
```

In a Claude Code session inside cmux, type `/park`. The plugin's command runs without a model turn: it saves the screen, exits the session and leaves the tab parked. Install the plugin as shown under [Install](#install).

A session is not parked while it is working, waits for your input, has background work, has text in its prompt, or is pinned. `now --force` overrides that for one session. Idle time counts from the agent's last answer in its transcript, so sessions that cmux merely resumed after a restart still count as idle.

The session is resumed with the `resume` command of its agent, the same adapter `cmux-wake` uses (see [Agents](#agents)), so a wrapper you configured there is used here too. The idle time and the number of screen lines kept are set in `~/.config/cmux-utils/config.json`:

```json
{ "park": { "older": "12h", "lines": 100 } }
```

Limits:

- Claude Code only so far: the check for text in the prompt knows its prompt mark.
- The waiter lives in the tab's shell. If cmux or the Mac restarts, the tab comes back as a plain shell; `cmux-park list` still shows how to resume each session.
- `cmux-wake` does not know about parked tabs yet: a wait that fires for a parked session resumes it in a new tab.

## Development

The code is the [`cmux_utils`](cmux_utils) package, standard library only: `core.py` holds what the tools share (paths, agent adapters, calls into cmux), `wake.py` is `cmux-wake` and `park.py` is `cmux-park`.

```sh
python3 -m unittest
ruff check . && ruff format --check .
```

To release, bump the version in `pyproject.toml`, `cmux_utils/__init__.py` and `.claude-plugin/plugin.json`. Once that is on `main`, CI tags it and publishes the GitHub release.

## License

[MIT](LICENSE)
