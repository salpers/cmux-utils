#!/usr/bin/env python3
"""cmux-wake: let coding agents in cmux wait for a time or an event, then wake them."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

__version__ = "0.4.0"

STATE = Path(
    os.environ.get("CMUX_WAKE_HOME")
    or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cmux-wake"
)
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "cmux-wake/config.json"
WAITS, DONE, HEARTBEAT = STATE / "waits", STATE / "done", STATE / "heartbeat"
PANEL = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "cmux/sidebars/cmux-wake.js"

CHECK_TIMEOUT = 60  # seconds one --when command may run
RETRY_AFTER = 300  # seconds before a failed delivery is tried again
STALE_AFTER = 120  # seconds without a tick before `list` warns
NUDGE_AFTER = 30  # seconds a message may stay queued for an idle session before it is nudged
NUDGE = "[cmux-wake] A cmux message is waiting for you. Read your cmux inbox and act on it."

# How to reach each agent. "message" uses cmux's hook-based delivery, which wakes an idle
# session without typing. "type" types into the terminal, for agents whose hooks cannot wake.
# {session}, {prompt} and {home} (the agent's config dir) are filled in. "resume" continues a
# session, "start" opens a new one for a --fresh wait. Each is an argv list, or a string for a
# shell snippet; with a list, home_env carries the config dir.
AGENTS = {
    "claude": {
        "deliver": "message",
        "resume": ["claude", "--resume", "{session}", "{prompt}"],
        "start": ["claude", "{prompt}"],
        "home_env": "CLAUDE_CONFIG_DIR",
    },
    "codex": {
        "deliver": "type",
        "resume": ["codex", "resume", "{session}", "{prompt}"],
        "start": ["codex", "{prompt}"],
        "home_env": "CODEX_HOME",
    },
}


def agents() -> dict:
    """Built-in adapters, overridden per agent by the "agents" key of the config file."""
    merged = {name: dict(spec) for name, spec in AGENTS.items()}
    if CONFIG.exists():
        for name, spec in json.loads(CONFIG.read_text()).get("agents", {}).items():
            merged.setdefault(name, {}).update(spec)
    return merged


def cmux(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, CMUX_QUIET="1")
    return subprocess.run(["cmux", *args], capture_output=True, text=True, env=env)


def cmux_json(*args: str):
    result = cmux(*args, "--json")
    try:
        return json.loads(result.stdout) if result.returncode == 0 else None
    except ValueError:
        return None


# --- parsing ---------------------------------------------------------------------------------


def parse_duration(text: str) -> int:
    """'90s', '5m', '2h30m', '1d' -> seconds."""
    parts = re.findall(r"(\d+)([smhd])", text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"not a duration: {text!r} (use e.g. 90s, 5m, 2h30m, 1d)")
    return sum(int(n) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[u] for n, u in parts)


def parse_at(text: str, now: datetime) -> datetime:
    """'08:50' (next occurrence) or an ISO date-time such as '2026-12-02 08:50', local time."""
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        hour, minute = map(int, text.split(":"))
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return at if at > now else at + timedelta(days=1)
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"not a time: {text!r} (use HH:MM or YYYY-MM-DD HH:MM)") from None


# --- storage ---------------------------------------------------------------------------------


def save(wait: dict, folder: Path | None = None) -> None:
    folder = folder or WAITS
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{wait['id']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(wait, indent=2))
    tmp.replace(path)


def load_all() -> list[dict]:
    waits = [json.loads(p.read_text()) for p in sorted(WAITS.glob("*.json"))]
    return sorted(waits, key=lambda w: w.get("at") or w["created"])


def finish(wait: dict) -> None:
    DONE.mkdir(parents=True, exist_ok=True)
    (WAITS / f"{wait['id']}.json").replace(DONE / f"{wait['id']}.json")
    cmux("clear-status", f"wake-{wait['id']}", "--workspace", wait["workspace"])


# --- describing a wait -----------------------------------------------------------------------


def fmt_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%a %d %b %H:%M")


def waiting_on(wait: dict) -> str:
    if wait.get("at"):
        return fmt_time(wait["at"])
    text = f"every {wait['every'] // 60}m: {wait['when']}"
    return text if len(text) <= 60 else text[:59] + "…"


def set_pill(wait: dict) -> None:
    label = fmt_time(wait["at"]) if wait.get("at") else "event"
    cmux(
        "set-status", f"wake-{wait['id']}", f"{label} · {wait['note']}",
        "--icon", "alarm", "--color", "#ff9500", "--workspace", wait["workspace"],
    )  # fmt: skip


# --- the panel -------------------------------------------------------------------------------

# A cmux custom sidebar cannot read files or run commands, but it reloads when its file is saved.
# So the waits are written into the file, and the file is rewritten whenever they change.
PANEL_JS = """\
// Generated by cmux-wake. Do not edit: it is rewritten whenever a wait changes.
const WAITS = __WAITS__;
const TICKED = __TICKED__;
const now = () => (data.clock() ?? {}).epoch ?? 0;
const title = (id) => ((data.workspaces() ?? []).find((w) => w.id === id) ?? {}).title ?? "(closed)";
const left = (w) => {
  if (w.state) return w.state;
  const s = w.at - now();
  if (!(s > 0)) return "due";
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h >= 24 ? `in ${Math.floor(h / 24)}d ${h % 24}h` : h ? `in ${h}h ${m}m` : `in ${m}m`;
};
const stopped = () => now() - TICKED > __STALE__;
const open = (w) => {
  cmux("workspace.select", { workspace_id: w.workspace });
  cmux("surface.focus", { surface_id: w.surface, workspace_id: w.workspace });
};
sidebar(() =>
  VStack({ spacing: 6 }, [
    Text(WAITS.length ? `Waiting sessions (${WAITS.length})` : "Nothing is waiting").font("headline"),
    Text(() => (stopped() ? "The ticker is not running, so nothing will fire. Run: cmux-wake dock" : "ticker running"))
      .font("caption").color(() => (stopped() ? "red" : "secondary")),
    Divider(),
    ForEach({ items: () => WAITS, key: (w) => w.id }, (w) =>
      VStack({ spacing: 2 }, [
        HStack({ spacing: 8 }, [
          Text(() => w().note).bold().lineLimit(1),
          Spacer(),
          Text(() => left(w())).color(() => (w().state === "failed" ? "red" : "secondary")).fixedSize(),
        ]),
        Text(() => w().on).font("caption").secondary().lineLimit(2),
        Text(() => `${title(w().workspace)} · ${w().agent}`).font("caption").secondary().lineLimit(1),
      ])
        .padding(6).hoverBackground("#FFFFFF14").cornerRadius(6).cursor("pointer")
        .onTap(() => open(w()))
    ),
  ]).padding(8)
);
"""


def panel_rows(waits: list[dict]) -> list[dict]:
    rows = []
    for w in waits:
        on, state = waiting_on(w), "" if w.get("at") else "event"
        if w.get("error"):
            on, state = f"delivery failed: {w['error']}", "failed"
        elif "last_exit" in w:
            on += f" (last check {fmt_time(w['last_check'])}: exit {w['last_exit']})"
        row = {k: w[k] for k in ("id", "note", "workspace", "surface")}
        rows.append({**row, "at": w.get("at", 0), "on": on, "state": state, "agent": w["agent"] or "-"})
    return rows


def write_panel(now: float | None = None) -> None:
    """Rewrite the panel if it would differ. The tick time moves once a minute, to keep reloads rare."""
    now = now or time.time()
    values = {"__WAITS__": json.dumps(panel_rows(load_all()), indent=2), "__TICKED__": str(int(now - now % 60))}
    text = PANEL_JS.replace("__STALE__", str(STALE_AFTER + 60))
    for key, value in values.items():
        text = text.replace(key, value)
    if not PANEL.exists() or PANEL.read_text() != text:
        PANEL.parent.mkdir(parents=True, exist_ok=True)
        tmp = PANEL.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(PANEL)


# --- firing ----------------------------------------------------------------------------------


def live_session(wait: dict) -> dict:
    """The record of the wait's session where it runs now (surface_id, agent_lifecycle), or {} if it runs nowhere.

    Found by session, not by the wait's surface, so a session resumed in another tab is not resumed twice.
    It must be the surface's active session, or a message would wake whichever one runs there now. cmux 0.65.2
    reports stored_pid_exists null for some live sessions, so only false counts as gone.
    """
    data = cmux_json("sessions", "list", "--session", wait["session"]) or {}
    running = (
        s for s in data.get("sessions", [])
        if s.get("session_id") == wait["session"] and s.get("active_for_surface")
        and s.get("stored_pid_exists") is not False
    )  # fmt: skip
    return next(running, {})


def fill(template: str, values: dict) -> str:
    """Replace only our placeholders, so a shell snippet can keep its own braces (${var})."""
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


def launch_command(wait: dict, message: str) -> str:
    """The command cmux types into the new terminal: "start" for a --fresh wait, else "resume".
    The prompt goes through a file: a terminal takes at most 1024 bytes of typed input per line,
    and a longer command is cut off mid-quote."""
    spec = agents()[wait["agent"]]
    template = spec["start"] if wait.get("fresh") else spec["resume"]
    path = STATE / "prompts" / f"{wait['id']}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(message)
    values = {"session": shlex.quote(wait["session"]), "home": shlex.quote(wait.get("home", ""))}
    values["prompt"] = f'"$(cat {shlex.quote(str(path))})"'
    if isinstance(template, str):  # a shell snippet: values are quoted, the rest is yours
        return fill(template, values)
    command = " ".join(
        fill(a, values) if a in ("{session}", "{prompt}", "{home}") else shlex.quote(a) for a in template
    )
    if wait.get("home") and spec.get("home_env"):
        command = f"{spec['home_env']}={values['home']} {command}"
    return command


def deliver(wait: dict, message: str) -> str | None:
    """Wake the waiting session. Returns None on success, or what went wrong."""
    spec = agents().get(wait["agent"])
    if not spec:  # a plain shell, or an agent without an adapter: tell the human
        result = cmux("notify", "--title", "cmux-wake", "--body", message, "--surface", wait["surface"])
        return None if result.returncode == 0 else result.stderr.strip()

    session = {} if wait.get("fresh") else live_session(wait)  # --fresh never wakes its author
    surface = session.get("surface_id")
    if surface:
        if spec["deliver"] == "message":
            result = cmux("agent", "message", surface, "--from", "cmux-wake", "--json", "--", message)
            # Kept so the ticker can nudge an idle session. A busy one reads it at its next step or turn end.
            if session.get("agent_lifecycle") == "idle":
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    wait["message"] = {"id": json.loads(result.stdout)["id"], "surface": surface}
        else:
            result = cmux("send", "--surface", surface, "--", message + "\n")
        return None if result.returncode == 0 else result.stderr.strip() or result.stdout.strip()

    # A --fresh wait, or the session is gone (closed tab, crash, reboot): start or resume it where
    # the wait was added, or in a new workspace if that one is closed too.
    command = launch_command(wait, message)
    workspaces = (cmux_json("workspace", "list") or {}).get("workspaces", [])
    if any(w.get("id") == wait["workspace"] for w in workspaces):
        result = cmux(
            "new-surface", "--workspace", wait["workspace"],
            "--working-directory", wait["cwd"], "--command", command, "--focus", "false",
        )  # fmt: skip
    else:
        result = cmux(
            "new-workspace", "--name", wait["note"], "--cwd", wait["cwd"], "--command", command, "--focus", "false"
        )
    return None if result.returncode == 0 else result.stderr.strip() or result.stdout.strip()


def fire(wait: dict, reason: str, now: float) -> bool:
    asked = "Another session left this for you" if wait.get("fresh") else "You asked to be woken for"
    message = f"[cmux-wake] {reason}. {asked}: {wait['prompt']}"
    try:
        error = deliver(wait, message)
    except Exception as exc:  # one broken wait or adapter must not stop the ticker
        error = f"{type(exc).__name__}: {exc}"
    if error:
        wait.update(error=error, retry_at=now + RETRY_AFTER)
        save(wait)
        return False
    wait.pop("error", None)
    wait.update(fired=now, reason=reason)
    save(wait)
    finish(wait)
    return True


def check(wait: dict, now: float) -> str | None:
    """Returns why the wait is due, or None if it keeps waiting."""
    if wait.get("retry_at", 0) > now:
        return None
    if wait.get("at"):
        if now < wait["at"]:
            return None
        late = int(now - wait["at"])
        return "The time is up" + (f" ({late // 60} min late, the ticker was not running)" if late > 300 else "")
    if now < wait.get("next_check", 0):
        return None
    try:
        cwd = wait.get("when_cwd") or wait["cwd"]  # when_cwd: added for another session, from elsewhere
        result = subprocess.run(
            wait["when"], shell=True, cwd=cwd, capture_output=True, text=True, timeout=CHECK_TIMEOUT
        )
        code, output = result.returncode, (result.stdout + result.stderr).strip()
    except subprocess.TimeoutExpired:
        code, output = -1, f"timed out after {CHECK_TIMEOUT}s"
    except OSError as exc:  # e.g. the working directory was deleted
        code, output = -1, str(exc)
    wait.update(next_check=now + wait["every"], last_check=now, last_exit=code, last_output=output[-300:])
    save(wait)
    if code != 0:
        return None
    return f"The condition `{wait['when']}` is now true" + (f" (output: {output[-300:]})" if output else "")


def nudge(done: dict, now: float) -> bool:
    """Type a nudge into an idle session whose wake message is still queued. Returns whether it typed.

    cmux wakes an idle Claude session through a hook that gives up after 24 hours, so a message to a
    session idle longer stays queued until someone types. Typing a prompt delivers it.
    """
    if now - done["fired"] < NUDGE_AFTER:
        return False
    message, typed = done["message"], False
    queued = cmux_json("agent", "inbox", "--surface", message["surface"], "--state", "queued")
    if queued is not None and any(m.get("id") == message["id"] for m in queued.get("messages", [])):
        # Only into the wake's own session, still alive in that surface. cmux keeps an exited session listed as
        # active and idle, and the plain shell left there would run the line as a command; an unknown pid is gone too.
        session = live_session(done)
        if session.get("surface_id") == message["surface"] and session.get("stored_pid_exists") is True:
            if session.get("agent_lifecycle") != "idle":
                return False  # running or needs input: cmux delivers the message at its next step
            # cmux refuses while someone is typing there or a dialog is open: never --force, try next tick.
            if cmux("send", "--surface", message["surface"], "--", NUDGE + "\n").returncode != 0:
                return False
            done["nudged"], typed = now, True
    # ponytail: an unreadable inbox (surface closed) or a session that left ends the nudging, like a delivery.
    done.pop("message")
    save(done, DONE)
    return typed


def tick(now: float | None = None) -> int:
    now = now or time.time()
    STATE.mkdir(parents=True, exist_ok=True)
    HEARTBEAT.write_text(str(now))
    fired, woken = 0, set()
    for wait in load_all():
        # One wake per session per tick: a session resumed just now is not running yet and would be resumed twice.
        # ponytail: assumes a resumed session registers within one tick (30s); hold its waits longer if not.
        if wait.get("session") in woken:
            continue
        reason = check(wait, now)
        if reason and fire(wait, reason, now):
            fired += 1
            if wait.get("session"):
                woken.add(wait["session"])
    # ponytail: reads every done wait each tick; prune done/ or index pending nudges if it grows large.
    typed = set()  # one nudge per surface per tick: after the first, that session is busy
    for path in sorted(DONE.glob("*.json")):
        with contextlib.suppress(Exception):  # a nudge must never stop the ticker; the next tick retries
            done = json.loads(path.read_text())
            surface = done.get("message", {}).get("surface")
            if surface and surface not in typed and nudge(done, now):
                typed.add(surface)
    write_panel(now)
    return fired


# --- commands --------------------------------------------------------------------------------


def cmd_add(args) -> int:
    now = datetime.now()
    surface = args.surface or os.environ.get("CMUX_SURFACE_ID")
    workspace = os.environ.get("CMUX_WORKSPACE_ID", "")
    if not surface:
        sys.exit("cmux-wake: not inside a cmux terminal (CMUX_SURFACE_ID is unset); pass --surface")

    sessions = (cmux_json("sessions", "list", "--surface", surface) or {}).get("sessions", [])
    session = next((s for s in sessions if s.get("active_for_surface")), {})
    if args.session and args.fresh:  # --fresh starts a new session, so a named one would be dropped
        sys.exit("cmux-wake: --session resumes a session and --fresh starts a new one; pass one of them")
    if args.session and session and session.get("session_id") != args.session:
        # Never let a named session hijack a different one that now lives in that surface.
        sys.exit(f"cmux-wake: surface {surface} has session {session.get('session_id')!r}, not {args.session!r}")
    if args.session and not session:  # the agent exited cleanly and cmux dropped its record
        # ponytail: Claude only; add --agent when a caller names another agent's session.
        home_env = agents()["claude"].get("home_env")
        session = {"session_id": args.session, "agent": "claude", "session_home": os.environ.get(home_env or "", "")}
    here = os.getcwd()
    # Another session resumes where it was started, which is where its agent keeps it, not where it is now.
    started_in = args.surface and (session.get("launch_working_directory") or session.get("cwd"))
    wait = {
        "id": uuid.uuid4().hex[:6],
        "created": time.time(),
        "prompt": args.prompt,
        "note": args.note or (args.prompt if len(args.prompt) <= 40 else args.prompt[:39] + "…"),
        "surface": surface,
        "workspace": session.get("workspace_id") or workspace,
        "cwd": started_in or here,  # where a closed session is resumed
        "agent": session.get("agent", ""),
        "session": session.get("session_id", ""),
        "home": session.get("session_home") or "",
    }
    if args.fresh:  # keep the agent and config dir, but start a new session instead of this one
        wait.update(fresh=True, session="")
    try:
        if args.when:
            wait.update(when=args.when, every=parse_duration(args.every))
            if here != wait["cwd"]:  # the condition runs where the wait was added
                wait["when_cwd"] = here
        elif args.at:
            wait["at"] = parse_at(args.at, now).timestamp()
        else:
            wait["at"] = now.timestamp() + parse_duration(args.in_)
    except ValueError as exc:
        sys.exit(f"cmux-wake: {exc}")

    save(wait)
    set_pill(wait)
    write_panel(float(HEARTBEAT.read_text()) if HEARTBEAT.exists() else 0)
    who = wait["agent"] or "no agent found here, so you get a notification"
    if wait.get("fresh") and wait["agent"]:
        who += ", in a fresh session"
    print(f"{wait['id']}: waiting on {waiting_on(wait)} ({who})")
    warn_if_no_ticker()
    return 0


def ticker_running() -> bool:
    return HEARTBEAT.exists() and time.time() - HEARTBEAT.stat().st_mtime <= STALE_AFTER


def warn_if_no_ticker() -> None:
    if not ticker_running():
        print("warning: no ticker is running, so nothing will fire. Run `cmux-wake dock` once.", file=sys.stderr)


def cmd_list(args) -> int:
    waits = load_all()
    if args.json:
        print(json.dumps(waits, indent=2))
        return 0
    if not waits:
        print("Nothing is waiting.")
    titles = {w["id"]: w["title"] for w in (cmux_json("workspace", "list") or {}).get("workspaces", [])}
    rows = [("ID", "WAITING ON", "NOTE", "WORKSPACE", "AGENT")] if waits else []
    for w in waits:
        status = waiting_on(w)
        if w.get("error"):
            status += f"  [delivery failed: {w['error']}]"
        elif "last_exit" in w:
            status += f"  [last check {fmt_time(w['last_check'])}: exit {w['last_exit']}]"
        rows.append((w["id"], status, w["note"], titles.get(w["workspace"], "(closed)"), w["agent"] or "-"))
    widths = [max(len(r[i]) for r in rows) for i in range(5)] if rows else []
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    warn_if_no_ticker()
    return 0


def cmd_rm(args) -> int:
    for wait in load_all():
        if wait["id"] == args.id:
            finish(wait)
            write_panel(float(HEARTBEAT.read_text()) if HEARTBEAT.exists() else 0)
            print(f"removed {args.id}")
            return 0
    sys.exit(f"cmux-wake: no wait with id {args.id}")


def cmd_tick(args) -> int:
    print(f"{tick()} fired")
    return 0


def cmd_watch(args) -> int:
    interval = parse_duration(args.interval)
    while True:
        tick()
        print("\033[2J\033[H", end="")  # clear the screen
        print(f"cmux-wake ticker · checked {datetime.now():%H:%M:%S} · every {args.interval}")
        print(f"{len(load_all())} waiting, shown in the right sidebar (Custom)", flush=True)
        time.sleep(interval)


def cmd_dock(args) -> int:
    write_panel()
    result = subprocess.CompletedProcess([], 0, "", "")
    if not ticker_running():  # a second ticker would wake every session twice
        result = cmux("new-pane", "--placement", "dock", "--command", "cmux-wake watch", "--focus", "false")
    if result.returncode == 0:  # the Dock keeps ticking behind the panel
        result = cmux("right-sidebar", "set", "custom", PANEL.stem, "--no-focus")
    print(result.stdout.strip() or result.stderr.strip())
    return result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmux-wake", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="wait for a time or an event, then wake this session")
    trigger = add.add_mutually_exclusive_group(required=True)
    trigger.add_argument("--at", help="HH:MM (next occurrence) or 'YYYY-MM-DD HH:MM', local time")
    trigger.add_argument("--in", dest="in_", metavar="DURATION", help="e.g. 45m, 2h30m, 1d")
    trigger.add_argument("--when", metavar="COMMAND", help="shell command; the wait ends when it exits 0")
    add.add_argument("--every", default="5m", help="how often to run --when (default: 5m)")
    add.add_argument("--note", help="short label for the list and the sidebar pill")
    add.add_argument("--surface", help="wake the session in this cmux surface instead of the calling one")
    add.add_argument("--session", help="the Claude session to resume if the surface has no record of it")
    add.add_argument("--fresh", action="store_true", help="start a new agent session instead of waking this one")
    add.add_argument("prompt", help="what the session should do when woken")
    add.set_defaults(func=cmd_add)

    ls = sub.add_parser("list", aliases=["ls"], help="show everything that is waiting")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_list)

    rm = sub.add_parser("rm", help="cancel a wait")
    rm.add_argument("id")
    rm.set_defaults(func=cmd_rm)

    sub.add_parser("tick", help="check every wait once").set_defaults(func=cmd_tick)

    watch = sub.add_parser("watch", help="check on a loop (the ticker)")
    watch.add_argument("--interval", default="30s")
    watch.set_defaults(func=cmd_watch)

    sub.add_parser("dock", help="start the ticker in the cmux Dock and show the panel").set_defaults(func=cmd_dock)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
