"""What every cmux-utils command shares: paths, the agent adapters and the calls into cmux."""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
STATE = Path(
    os.environ.get("CMUX_UTILS_HOME")
    or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cmux-utils"
)
CONFIG = CONFIG_HOME / "cmux-utils/config.json"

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


def config() -> dict:
    return json.loads(CONFIG.read_text()) if CONFIG.exists() else {}


def agents() -> dict:
    """Built-in adapters, overridden per agent by the "agents" key of the config file."""
    merged = {name: dict(spec) for name, spec in AGENTS.items()}
    for name, spec in config().get("agents", {}).items():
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


def fill(template: str, values: dict) -> str:
    """Replace only our placeholders, so a shell snippet can keep its own braces (${var})."""
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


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
