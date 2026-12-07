---
name: park
description: Park this session — stop its process to free memory while its cmux tab stays, with the last screen visible and a keypress resuming it. Use when the user says "/park", "park this session", "idle this session" or "I'm done here for now".
---

# park

Run `cmux-park now` as the last action of the turn, then end the turn with one short line. Do not run anything after it.

`cmux-park` waits until the turn has ended, stops this session's process and leaves a waiter in the tab. The tab shows the last screen and resumes the session, with its full history, on the first keypress.

- To park another session, pass its cmux surface id: `cmux-park now <surface-id>`. It refuses a session that is busy, pinned or has text in its prompt; do not add `--force` unless the user asks.
- `cmux-park list` shows what is parked. `cmux-park pin <surface-id>` keeps a session from ever being parked.
- If the command is not found, say so; do not stop the session another way.
