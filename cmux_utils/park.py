#!/usr/bin/env python3
"""cmux-park: stop an idle coding-agent session, keep its tab, resume it on the first keypress."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import termios
import time
import tty
from datetime import datetime

from . import __version__, core

PARKED = core.STATE / "parked"  # one <session>.json record and one <session>.txt capture per parked session
PINS = core.STATE / "pins.json"  # surface ids that are never parked
MARK = "⏸ "
DEFAULTS = {"older": "12h", "lines": 100}  # overridden by the "park" key of the config file


def settings() -> dict:
    return {**DEFAULTS, **core.config().get("park", {})}


def pins() -> list[str]:
    return json.loads(PINS.read_text()) if PINS.exists() else []


def records() -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(PARKED.glob("*.json"))]


def resume_command(session: dict) -> str:
    """The agent's "resume" adapter without a prompt, as a shell line."""
    spec = core.agents()[session["agent"]]
    template, home = spec["resume"], session.get("session_home") or ""
    values = {"session": shlex.quote(session["session_id"]), "home": shlex.quote(home), "prompt": ""}
    if isinstance(template, str):
        return core.fill(template, values).strip()
    command = " ".join(
        core.fill(a, values) if a in ("{session}", "{home}") else shlex.quote(a) for a in template if a != "{prompt}"
    )
    return f"{spec['home_env']}={values['home']} {command}" if home and spec.get("home_env") else command


def live_sessions() -> list[dict]:
    """Every agent session that runs in a surface right now and has an adapter."""
    sessions = (core.cmux_json("sessions", "list") or {}).get("sessions", [])
    known = core.agents()
    return [
        s for s in sessions
        if s.get("active_for_surface") and s.get("stored_pid_exists") is True
        and s.get("pid") and s.get("agent") in known
    ]  # fmt: skip


def last_worked(session: dict) -> float:
    """When the agent last answered, from its transcript. cmux's updated_at and the file's mtime both move
    when a session is merely resumed, for example by cmux after a restart.
    ponytail: reads Claude Code's JSONL; any other transcript falls back to cmux's updated_at."""
    with contextlib.suppress(OSError, TypeError):
        with open(session.get("transcript_path"), "rb") as file:
            file.seek(max(0, os.path.getsize(file.name) - 500_000))
            lines = file.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            with contextlib.suppress(ValueError, AttributeError, TypeError):
                entry = json.loads(line)
                if entry.get("type") == "assistant":
                    return datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
    return session.get("updated_at_unix", 0)


def prompt_is_empty(surface: str) -> bool:
    """True only if the last prompt line on screen holds no typed text.
    ponytail: knows Claude Code's prompt mark; make it an adapter key when a second agent is parked."""
    screen = core.cmux("read-screen", "--surface", surface, "--lines", "12").stdout
    prompts = [line for line in screen.splitlines() if line.lstrip().startswith("❯")]
    return bool(prompts) and prompts[-1].strip() == "❯"


def refusal(session: dict, older: int = 0, now: float | None = None) -> str:
    """Why this session must not be parked, or "" if it may be.
    ponytail: trusts cmux's lifecycle for background work (backgroundWorkPending) instead of reading the
    process tree, where an idle session's MCP servers look like work."""
    if session["surface_id"] in pins():
        return "pinned"
    if session.get("agent_lifecycle") != "idle":
        return session.get("agent_lifecycle") or "unknown state"
    if older and (now or time.time()) - last_worked(session) < older:
        return "recently used"
    if not prompt_is_empty(session["surface_id"]):
        return "text in the prompt"
    return ""


def tab_title(surface: str) -> str:
    def find(node):
        if isinstance(node, dict):
            if node.get("id") == surface and "title" in node:
                return node["title"]
            node = list(node.values())
        if isinstance(node, list):
            return next((t for t in map(find, node) if t), "")
        return ""

    return find(core.cmux_json("tree", "--all", "--id-format", "both"))


def is_agent(pid: int, agent: str) -> bool:
    """Guards against a pid that was reused since cmux recorded it."""
    command = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True).stdout
    return os.path.basename(command.strip()) == agent


def gone(pid: int, seconds: float) -> bool:
    for _ in range(int(seconds * 4)):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.25)
    return False


def background() -> None:
    """Go on in a process of our own, so the agent that started us can exit without taking us along."""
    if os.fork():
        sys.exit(0)
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)


def park(session: dict, on_exit: bool = False) -> str:
    """Stop the session's process and leave the waiter in its tab. Returns what happened.

    on_exit: the agent exits by itself (the /park command), so wait for that in the background instead of stopping it.
    """
    sid, surface, pid = session["session_id"], session["surface_id"], session["pid"]
    if not is_agent(pid, session["agent"]):
        return f"pid {pid} is not {session['agent']}, left alone"
    PARKED.mkdir(parents=True, exist_ok=True)
    # Taken before the agent exits: Claude Code clears the screen when it does.
    capture = core.cmux("read-screen", "--surface", surface, "--lines", str(settings()["lines"])).stdout
    (PARKED / f"{sid}.txt").write_text(capture.rstrip() + "\n")
    title = tab_title(surface)
    resume = resume_command(session)
    record = {
        "session": sid, "surface": surface, "workspace": session.get("workspace_id", ""), "agent": session["agent"],
        "title": title, "cwd": session.get("launch_working_directory") or session.get("cwd", ""),
        "resume": resume, "parked": time.time(),
    }  # fmt: skip
    (PARKED / f"{sid}.json").write_text(json.dumps(record, indent=2))

    if on_exit:
        print("parking once the session has exited", flush=True)
        background()
    else:
        os.kill(pid, signal.SIGTERM)  # the agent exits cleanly on TERM; its transcript is already on disk
    if not gone(pid, 60 if on_exit else 10):
        forget(sid)
        return "still running, left alone"
    time.sleep(1)  # let the shell draw its prompt
    # The shell runs the resume command, not the waiter, so it may be a shell function or snippet.
    line = f" cmux-park wait {shlex.quote(sid)} && {resume}\n"
    if core.cmux("send", "--surface", surface, "--", line).returncode != 0:
        return f"stopped, but the tab did not take the waiter. Resume with: {resume}"
    core.cmux("rename-tab", "--surface", surface, "--", MARK + title)
    return "parked"


def forget(sid: str) -> None:
    for suffix in (".json", ".txt"):
        (PARKED / f"{sid}{suffix}").unlink(missing_ok=True)


def read_key() -> None:
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        os.read(fd, 1)
        termios.tcflush(fd, termios.TCIFLUSH)  # the rest of a pasted line must not reach the agent's prompt
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


# --- commands --------------------------------------------------------------------------------


def detach_until_idle(surface: str) -> None:
    """Parking the session that called us: return to it now, and go on in the background once its turn has ended."""
    if os.fork():
        print("Parking this session once this turn has ended. End the turn now.")
        sys.exit(0)
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    for _ in range(120):  # ponytail: gives up after 10 min of a turn that does not end
        time.sleep(5)
        session = next((s for s in live_sessions() if s["surface_id"] == surface), None)
        if not session or session.get("agent_lifecycle") == "idle":
            return
    sys.exit(1)


def runs_under(pid: int) -> bool:
    """Whether this process was started by the given one, directly or not."""
    table = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
    parent = dict(map(int, line.split()) for line in table.splitlines())
    here = os.getpid()
    while here in parent and here != pid:
        here = parent[here]
    return here == pid


def cmd_now(args) -> int:
    surface = args.surface or os.environ.get("CMUX_SURFACE_ID")
    if not surface:
        sys.exit("cmux-park: not inside a cmux terminal (CMUX_SURFACE_ID is unset); pass a surface id")

    def find():
        # A surface id may be shortened to any unique beginning, such as the 8 characters `sweep` prints.
        found = [s for s in live_sessions() if s["surface_id"].lower().startswith(surface.lower())]
        if len(found) > 1:
            sys.exit(f"cmux-park: {surface} matches {len(found)} sessions; give more of the surface id")
        return found[0] if found else None

    session = find()
    if session and not args.on_exit and runs_under(session["pid"]):
        surface = session["surface_id"]
        detach_until_idle(surface)
        session = find()
    if not session:
        sys.exit(f"cmux-park: no running agent session in surface {surface}")
    why = "" if args.force or args.on_exit else refusal(session)
    if why:
        sys.exit(f"cmux-park: not parked: {why} (--force parks anyway)")
    print(park(session, on_exit=args.on_exit))
    return 0


def cmd_sweep(args) -> int:
    older, now = core.parse_duration(args.older or settings()["older"]), time.time()
    for s in sorted(live_sessions(), key=last_worked):
        why = refusal(s, older, now)
        result = f"skip: {why}" if why else "would park" if args.dry_run else park(s)
        idle = (now - last_worked(s)) / 3600
        print(f"{idle:6.1f} h  {os.path.basename(s.get('cwd', ''))[:28]:28}  {s['surface_id'][:8]}  {result}")
    return 0


def cmd_list(args) -> int:
    parked = records()
    if args.json:
        print(json.dumps(parked, indent=2))
        return 0
    if not parked:
        print("Nothing is parked.")
    for r in parked:
        print(f"{datetime.fromtimestamp(r['parked']):%a %d %b %H:%M}  {r['title'] or r['session']}")
        print(f"    cd {shlex.quote(r['cwd'])} && {r['resume']}")
    return 0


def cmd_pin(args) -> int:
    pinned = set(pins())
    (pinned.discard if args.command == "unpin" else pinned.add)(args.surface)
    PINS.parent.mkdir(parents=True, exist_ok=True)
    PINS.write_text(json.dumps(sorted(pinned)))
    print(f"{args.command}ned {args.surface}")
    return 0


def cmd_wait(args) -> int:
    """Runs in the parked tab: show the last screen, wait for a key, then let the shell resume the session."""
    record_path = PARKED / f"{args.session}.json"
    record = json.loads(record_path.read_text()) if record_path.exists() else {}
    with contextlib.suppress(OSError):
        sys.stdout.write((PARKED / f"{args.session}.txt").read_text())
    when = f" since {datetime.fromtimestamp(record['parked']):%a %d %b %H:%M}" if record else ""
    print(f"\n{MARK}parked{when} · press any key to resume", flush=True)
    read_key()
    if record:
        # ponytail: the old title comes back as a fixed name; use clear-name if tabs should follow the agent again.
        core.cmux("rename-tab", "--surface", record["surface"], "--", record["title"])
    forget(args.session)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmux-park", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    now = sub.add_parser("now", help="park one session now (default: the one that runs this)")
    now.add_argument("surface", nargs="?", help="cmux surface id of the session to park")
    now.add_argument("--force", action="store_true", help="park even if it is busy, pinned or has text in its prompt")
    now.add_argument(
        "--on-exit", action="store_true", help="do not stop the agent: it is exiting by itself (the /park command)"
    )
    now.set_defaults(func=cmd_now)

    sweep = sub.add_parser("sweep", help="park every session that has been idle long enough")
    sweep.add_argument("--older", metavar="DURATION", help="minimum idle time, e.g. 12h (default: from config, 12h)")
    sweep.add_argument("--dry-run", action="store_true", help="only show what would be parked")
    sweep.set_defaults(func=cmd_sweep)

    ls = sub.add_parser("list", aliases=["ls"], help="show parked sessions and how to resume each by hand")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_list)

    for name in ("pin", "unpin"):
        pin = sub.add_parser(name, help=f"{name} a surface: a pinned one is never parked")
        pin.add_argument("surface")
        pin.set_defaults(func=cmd_pin)

    wait = sub.add_parser("wait", help="(run by cmux-park in a parked tab) wait for a key")
    wait.add_argument("session")
    wait.set_defaults(func=cmd_wait)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
