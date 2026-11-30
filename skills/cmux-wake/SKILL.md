---
name: cmux-wake
description: Schedule this session to be woken later, at a time or when an event happens (a release, a merged PR, a finished job). Use when the user says "come back to this", "pick this up when…", "remind me", "wait until…", or when work is blocked on something that will take longer than this sitting.
---

# cmux-wake

Use `cmux-wake` to wait for a time or an event. It wakes this session when the wait is over, even if the session was closed in between, and the user sees every waiting session in a panel in the cmux sidebar.

Prefer it over `/loop`, cron tools, `sleep` and polling loops for any wait longer than a few minutes. Those live inside this session where the user cannot see them, and a polling loop spends tokens on every check.

## Add a wait

Run it from your own terminal; it finds this session by itself.

```sh
cmux-wake add --at "2026-12-02 08:50" --note "revert" "Run revert.sql on preview and report the row counts"
cmux-wake add --in 2h "Check whether the import finished and summarise the errors"
cmux-wake add --when "gh release view v2.4.0" --every 10m --note "v2.4.0" "v2.4.0 is out. Run the backfill."
```

- `--at` takes `HH:MM` (next occurrence) or `YYYY-MM-DD HH:MM`, local time. Work out the date yourself; weekday names are not parsed.
- `--when` takes a shell command. The wait ends when it exits 0. It runs in your current directory, outside this session, so it must not depend on shell state you set up here.
- The last argument is the prompt you will receive when woken. You may have lost context by then, so write it for a reader who has none: what to do, where, and what to check first.
- `--note` is a short label the user sees in the list.
- `--surface <id>` wakes the session in another cmux surface instead of this one. Its own session, workspace and directory are used.
- `--fresh` hands the wait to a new session of the same agent, in a new tab of this workspace, instead of waking you. See below for when.

Write a condition that is true only when the event has happened. Test it once before adding it: it should exit non-zero now.

## Who gets woken

Wake yourself; that is the default. Add `--fresh` only when:

- the user asks for it ("have a fresh session pick this up", "branch this off"), or
- the follow-up is unrelated to your own task. Example: you are a scheduled Renovate sweep, you filed an upstream bug, and someone should handle activity on that issue. Waking the sweep for it would mix two jobs.

A fresh session has none of your context, so the prompt must carry everything: repo path, issue or PR, what was done so far, what to do, and the re-watch instruction below if it should keep watching.

## Keep watching

A wait fires once. To follow something over time (every new comment on an issue, every new review), compare against the last value you saw, and after each wake add the next wait yourself with the new value before ending your turn:

```sh
cmux-wake add --when "gh issue view 123 -R org/repo --json updatedAt -q .updatedAt | grep -qvx 2026-12-01T10:00:00Z" \
  --every 15m --note "org/repo#123" "New activity on org/repo#123 (upstream bug in X, filed by the Renovate sweep). Read it and act. Then re-add this wait with the new updatedAt, unless the issue is closed."
```

With `--fresh` on the first wait, the fresh session that wakes adds plain waits from then on, so later activity wakes it and not the session that started the chain. Stop by not re-adding, once the thing is done.

## After adding

Tell the user what you are waiting on and the id that `add` printed, then end your turn. Do not also keep a loop or a timer running.

If `add` warns that no ticker is running, tell the user to run `cmux-wake dock` once; nothing fires without it.

## Other commands

```sh
cmux-wake list      # everything that is waiting, across all sessions
cmux-wake rm <id>   # cancel a wait
```
