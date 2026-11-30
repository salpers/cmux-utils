# cmux-wake

Tell a coding agent in [cmux](https://cmux.com) to come back later: at a time, or when something happens. `cmux-wake` wakes the session when the wait is over and shows every waiting session in one list.

```console
$ cmux-wake add --at "2026-12-02 08:50" --note "revert" "Run the revert in revert.sql and report the row counts"
3f9a1c: waiting on Wed 02 Dec 08:50 (claude)

$ cmux-wake add --when "gh release view v2.4.0" --every 10m "v2.4.0 is out. Run the backfill."
b71e04: waiting on every 10m: gh release view v2.4.0 (claude)

$ cmux-wake list
ID      WAITING ON                                                                NOTE                              WORKSPACE     AGENT
b71e04  every 10m: gh release view v2.4.0  [last check Mon 30 Nov 11:40: exit 1]  v2.4.0 is out. Run the backfill.  Deletion      claude
3f9a1c  Wed 02 Dec 08:50                                                          revert                            Feature flag  claude
```

## Why

Agents can already schedule themselves, with `/loop` or a cron tool inside the session. That schedule lives in the session. You cannot see from outside which sessions are waiting or on what, and a wait for an event is a polling loop that spends tokens on every check.

`cmux-wake` keeps the waits outside the sessions. `cmux-wake list` shows every waiting session and what it waits on, and each one gets a pill in the cmux sidebar.

A condition is a shell command that a ticker runs, so the agent uses no tokens until the command exits 0.

When a wait ends, a session that is still running is woken in place. A session that was closed, or lost in a crash or reboot, is resumed in a new tab of its workspace.

## Install

Needs macOS, cmux 0.65 or newer and Python 3.9 or newer (the system Python works).

```sh
uv tool install git+https://github.com/salpers/cmux-wake   # or pipx install, same URL
cmux-wake dock                                             # start the ticker in the cmux Dock
```

Then tell your agents about it. For Claude Code:

```
/plugin marketplace add salpers/cmux-wake
/plugin install cmux-wake@cmux-wake
```

For any other agent, copy [`skills/cmux-wake/SKILL.md`](skills/cmux-wake/SKILL.md) into its skills folder, or paste its body into `AGENTS.md`.

## Use

You rarely type these yourself. You say "come back to this on Wednesday morning" or "pick this up once the release is out", and the agent runs `cmux-wake add` from its own terminal.

```sh
cmux-wake add --at 08:50 "…"                 # next 08:50, local time
cmux-wake add --at "2026-12-02 08:50" "…"
cmux-wake add --in 2h30m "…"
cmux-wake add --when "<command>" --every 10m "…"   # ends when the command exits 0

cmux-wake list          # or: ls, --json
cmux-wake rm <id>
```

The last argument is the prompt the session receives when it wakes, so it should say what to do then. `--note` sets a shorter label for the list and the pill.

A `--when` command runs in the directory where the wait was added, at most once per `--every` (default `5m`), with a 60 second limit. Its output is passed on to the agent. Some examples:

```sh
--when "gh release view v2.4.0"                                  # a release exists
--when "gh pr view 123 --json state -q .state | grep -q MERGED"  # a PR was merged
--when "test -e /tmp/export-done"                                # a file appeared
--when "curl -fsS https://example.com/health"                    # a service is up
```

## The ticker

Something has to check the clock and run the conditions. That is `cmux-wake watch`: it checks every 30 seconds and prints the list. `cmux-wake dock` opens it as a terminal in the cmux Dock, so the list of waiting sessions stays visible in the right sidebar.

The ticker has to run inside cmux, because by default cmux only accepts commands from its own terminals. Nothing fires while it is not running, so `add` and `list` warn you when the last check is more than two minutes old. A wait whose time passed while the ticker was down fires on the next check and says how late it is.

## Agents

How a session is woken depends on the agent:

| Agent | Session is running | Session is gone |
| --- | --- | --- |
| Claude Code | `cmux agent message`: delivered through cmux's hooks, nothing is typed into the terminal | `claude --resume <id> "<prompt>"` in a new tab of the same workspace |
| Codex | typed into the terminal (its hooks cannot wake an idle session) | `codex resume <id> "<prompt>"` in a new tab |
| none (plain shell) | a cmux notification for you | the same |

The agent, its session id and its config directory (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) come from `cmux sessions`, so a session with a non-default config directory resumes with the same one.

If you start your agent through a wrapper, or use an agent that is not listed, override the adapter in `~/.config/cmux-wake/config.json`:

```json
{
  "agents": {
    "claude": { "resume": ["my-claude-wrapper", "--resume", "{session}", "{prompt}"] },
    "myagent": { "deliver": "type", "resume": "myagent --profile \"$(basename {home})\" --continue {session} {prompt}" }
  }
}
```

`deliver` is `message` (cmux hooks) or `type` (keystrokes). Keys you leave out keep their defaults.

`resume` is an argument list, or a string when you need a shell snippet. `{session}`, `{prompt}` and `{home}` (the agent's config directory, empty for the default one) are filled in, and in a string they arrive already quoted for the shell. With a list, the config directory is passed through the agent's environment variable; a string gets no such prefix, so use `{home}` yourself.

## Limits

- The Mac has to be awake and cmux has to be running. A wait that comes due while the lid is closed fires late, once the ticker is back.
- A `--when` command is run as you, with your credentials, by the ticker. Only add conditions you would run yourself.
- A condition that never becomes true waits forever. It stays in the list with its last exit code until you `rm` it.
- Codex support is written from its documentation and has not been tested against a live Codex session.

## Files

Waits are JSON files in `~/.local/state/cmux-wake/waits/`; finished ones move to `done/`. They are plain files, so you can read, edit or delete a wait by hand.

## Development

```sh
python3 -m unittest
ruff check . && ruff format --check .
```

The whole tool is [`cmux_wake.py`](cmux_wake.py), which uses only the standard library.

## License

MIT
