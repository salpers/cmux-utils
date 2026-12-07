"""Run with: python3 -m unittest"""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import cmux_utils.wake as cw
from cmux_utils import core


def ok(stdout=""):
    return subprocess.CompletedProcess([], 0, stdout, "")


def command_of(call):
    return call[call.index("--command") + 1]


class Parsing(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(cw.parse_duration("90s"), 90)
        self.assertEqual(cw.parse_duration("2h30m"), 9000)
        for bad in ("", "5", "5 m", "soon"):
            with self.assertRaises(ValueError):
                cw.parse_duration(bad)

    def test_clock_time_rolls_to_tomorrow_once_passed(self):
        now = datetime(2026, 11, 30, 10, 0)
        self.assertEqual(cw.parse_at("10:30", now), datetime(2026, 11, 30, 10, 30))
        self.assertEqual(cw.parse_at("08:50", now), datetime(2026, 12, 1, 8, 50))
        self.assertEqual(cw.parse_at("2026-12-02 08:50", now), datetime(2026, 12, 2, 8, 50))
        with self.assertRaises(ValueError):
            cw.parse_at("Wednesday", now)


class Version(unittest.TestCase):
    def test_the_three_places_that_state_the_version_agree(self):
        root = Path(__file__).parent
        self.assertIn(f'version = "{cw.__version__}"', (root / "pyproject.toml").read_text())
        self.assertEqual(json.loads((root / ".claude-plugin/plugin.json").read_text())["version"], cw.__version__)


class Ticking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for name, path in (("STATE", home), ("WAITS", home / "waits"), ("DONE", home / "done")):
            self.enterContext(mock.patch.object(cw, name, path))
        self.enterContext(mock.patch.object(cw, "HEARTBEAT", home / "heartbeat"))
        self.enterContext(mock.patch.object(core, "CONFIG", home / "config.json"))
        self.enterContext(mock.patch.object(cw, "PANEL", home / "sidebars" / "cmux-utils.js"))
        self.calls = []
        self.alive = True
        self.active = True
        self.live_in = "surf1"
        self.has_session = True
        self.launch_dir = "/target"
        self.lifecycle = "idle"
        self.session_id = "s1"
        self.queued = ["m1"]  # ids `agent inbox --state queued` lists
        self.send_refused = False
        self.enterContext(mock.patch.object(core, "cmux", self.fake_cmux))

    if not hasattr(unittest.TestCase, "enterContext"):  # Python < 3.11

        def enterContext(self, cm):
            value = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
            return value

    def fake_cmux(self, *args):
        self.calls.append(args)
        if args[:2] == ("sessions", "list"):
            session = {
                "session_id": self.session_id, "stored_pid_exists": self.alive, "active_for_surface": self.active,
                "agent": "claude", "session_home": "/Users/me/.claude-work", "surface_id": self.live_in,
                "workspace_id": "ws2", "launch_working_directory": self.launch_dir, "cwd": "/target/worktree",
                "agent_lifecycle": self.lifecycle,
            }  # fmt: skip
            wanted = {"--surface": session["surface_id"], "--session": session["session_id"]}  # exact filters
            found = self.has_session and all(wanted.get(flag) == value for flag, value in zip(args[2::2], args[3::2]))
            return ok(json.dumps({"sessions": [session] if found else []}))
        if args[:2] == ("workspace", "list"):
            return ok(json.dumps({"workspaces": [{"id": "ws1", "title": "Work"}]}))
        if args[:2] == ("agent", "message"):
            return ok(json.dumps({"id": "m1", "state": "queued"}))
        if args[:2] == ("agent", "inbox"):
            return ok(json.dumps({"messages": [{"id": i, "state": "queued"} for i in self.queued]}))
        if args[0] == "send" and self.send_refused:
            return subprocess.CompletedProcess([], 1, "", "Error: the prompt holds a draft")
        return ok()

    def wait(self, **extra):
        wait = {
            "id": "abc123", "created": 0, "prompt": "run the revert", "note": "revert",
            "surface": "surf1", "workspace": "ws1", "cwd": "/tmp", "agent": "claude",
            "session": "s1", "home": "", **extra,
        }  # fmt: skip
        cw.save(wait)
        return wait

    def sent(self, *prefix):
        return [c for c in self.calls if c[: len(prefix)] == prefix]

    def test_timer_fires_only_once_due_and_is_then_done(self):
        self.wait(at=1000)
        self.assertEqual(cw.tick(now=999), 0)
        self.assertEqual(cw.tick(now=1000), 1)
        (message,) = self.sent("agent", "message")
        self.assertEqual(message[2], "surf1")
        self.assertIn("run the revert", message[-1])
        self.assertEqual(cw.load_all(), [])
        self.assertTrue((cw.DONE / "abc123.json").exists())
        self.assertEqual(cw.tick(now=2000), 0)

    def test_event_fires_when_the_command_succeeds_and_is_polled_at_its_interval(self):
        flag = cw.STATE / "released"
        self.wait(when=f"test -e {flag}", every=300)
        self.assertEqual(cw.tick(now=1000), 0)
        flag.touch()
        self.assertEqual(cw.tick(now=1100), 0, "not polled again before the interval has passed")
        self.assertEqual(cw.tick(now=1300), 1)

    def test_dead_session_is_resumed_in_its_workspace_with_its_config_dir(self):
        self.alive = False
        self.wait(at=1000, home="/Users/me/.claude-work")
        self.assertEqual(cw.tick(now=1000), 1)
        (call,) = self.sent("new-surface")
        self.assertIn("ws1", call)
        self.assertTrue(command_of(call).startswith("CLAUDE_CONFIG_DIR=/Users/me/.claude-work claude --resume s1 "))
        self.assertEqual(self.sent("agent", "message"), [])

    def test_fresh_wait_starts_a_new_session_even_while_its_author_is_running(self):
        self.wait(at=1000, fresh=True, session="", home="/Users/me/.claude-work")
        self.assertEqual(cw.tick(now=1000), 1)
        self.assertEqual(self.sent("agent", "message"), [], "the session that added it is left alone")
        (call,) = self.sent("new-surface")
        self.assertIn("ws1", call)
        command = command_of(call)
        self.assertTrue(command.startswith('CLAUDE_CONFIG_DIR=/Users/me/.claude-work claude "$(cat '))
        self.assertNotIn("--resume", command)
        prompt = (cw.STATE / "prompts" / "abc123.txt").read_text()
        self.assertEqual(prompt, "[cmux-wake] The time is up. Another session left this for you: run the revert")

    def test_add_fresh_keeps_the_agent_but_not_the_session(self):
        sessions = {"sessions": [{"session_id": "s1", "active_for_surface": True, "agent": "claude",
                                  "workspace_id": "ws1", "session_home": "/Users/me/.claude-work"}]}  # fmt: skip
        self.fake_cmux = lambda *a: ok(json.dumps(sessions)) if a[:2] == ("sessions", "list") else ok()
        with mock.patch.object(core, "cmux", self.fake_cmux), mock.patch.dict("os.environ", CMUX_SURFACE_ID="surf1"):
            cw.main(["add", "--in", "1h", "--fresh", "check on review feedback"])
        (wait,) = cw.load_all()
        self.assertEqual((wait["fresh"], wait["session"], wait["agent"]), (True, "", "claude"))
        self.assertEqual(wait["home"], "/Users/me/.claude-work")

    def test_a_live_session_that_cmux_reports_without_a_pid_is_messaged_not_started_again(self):
        self.alive = None  # cmux 0.65.2 reports stored_pid_exists null for some live sessions
        self.wait(at=1000)
        self.assertEqual(cw.tick(now=1000), 1)
        self.assertEqual(len(self.sent("agent", "message")), 1)
        self.assertEqual(self.sent("new-surface"), [])

    def test_a_session_resumed_in_another_tab_is_woken_there_not_started_again(self):
        self.live_in = "surf2"  # e.g. an earlier wait resumed it in a new tab
        self.wait(at=1000)
        cw.tick(now=1000)
        (message,) = self.sent("agent", "message")
        self.assertEqual(message[2], "surf2")
        self.assertEqual(self.sent("new-surface"), [])

    def test_a_session_no_longer_active_in_its_surface_is_resumed_not_messaged_there(self):
        self.active = False  # another session runs in that surface now; a message would reach it
        self.wait(at=1000)
        cw.tick(now=1000)
        self.assertEqual(self.sent("agent", "message"), [])
        self.assertEqual(len(self.sent("new-surface")), 1)

    def test_two_waits_for_one_closed_session_resume_it_once(self):
        self.alive = False
        self.wait(at=1000)
        self.wait(id="def456", at=1000)
        self.assertEqual(cw.tick(now=1000), 1)
        self.assertEqual(len(self.sent("new-surface")), 1)
        self.alive, self.live_in = True, "surf9"  # by the next tick it runs in its new tab
        self.assertEqual(cw.tick(now=1030), 1)
        self.assertEqual(self.sent("agent", "message")[0][2], "surf9")
        self.assertEqual(len(self.sent("new-surface")), 1)

    def test_config_swaps_the_resume_command(self):
        core.CONFIG.write_text(json.dumps({"agents": {"claude": {"resume": ["cc", "-r", "{session}", "{prompt}"]}}}))
        self.alive = False
        self.wait(at=1000)
        cw.tick(now=1000)
        self.assertTrue(command_of(self.sent("new-surface")[0]).startswith("cc -r s1 "))

    def test_resume_can_be_a_shell_snippet_that_receives_the_config_dir(self):
        snippet = "s={home}; SEAT=${s##*/} wrapper -r {session} {prompt}"
        core.CONFIG.write_text(json.dumps({"agents": {"claude": {"resume": snippet}}}))
        self.alive = False
        self.wait(at=1000, home="/Users/me/.claude work")
        cw.tick(now=1000)
        command = command_of(self.sent("new-surface")[0])
        self.assertTrue(command.startswith("s='/Users/me/.claude work'; SEAT=${s##*/} wrapper -r s1 \"$(cat "))

    def test_a_long_prompt_still_resumes_with_a_command_short_enough_to_type(self):
        self.alive = False
        self.wait(at=1000, prompt="Azure's meter; " * 200)
        cw.tick(now=1000)
        command = command_of(self.sent("new-surface")[0])
        self.assertLess(len(command.encode()), 1024, "a terminal cuts a typed line at 1024 bytes")
        argv = subprocess.run(
            ["sh", "-c", command.replace("claude", "printf '%s\\n'", 1)], capture_output=True, text=True
        )
        self.assertEqual(
            argv.stdout.splitlines()[-1],
            "[cmux-wake] The time is up. You asked to be woken for: " + ("Azure's meter; " * 200).rstrip("\n"),
        )

    def test_a_broken_adapter_fails_that_wait_without_stopping_the_ticker(self):
        core.CONFIG.write_text(json.dumps({"agents": {"claude": {"resume": 42}}}))
        self.alive = False
        self.wait(at=1000)
        self.assertEqual(cw.tick(now=1000), 0)
        self.assertIn("TypeError", cw.load_all()[0]["error"])

    def test_codex_is_typed_to_because_its_hooks_cannot_wake(self):
        self.wait(at=1000, agent="codex")
        cw.tick(now=1000)
        self.assertEqual(len(self.sent("send")), 1)

    def test_no_agent_means_a_notification(self):
        self.wait(at=1000, agent="", session="")
        cw.tick(now=1000)
        self.assertEqual(len(self.sent("notify")), 1)

    def test_failed_delivery_is_kept_and_retried_later(self):
        self.wait(at=1000)
        failing = subprocess.CompletedProcess([], 1, "", "socket closed")
        with mock.patch.object(cw, "deliver", return_value=failing.stderr):
            self.assertEqual(cw.tick(now=1000), 0)
        (kept,) = cw.load_all()
        self.assertEqual(kept["error"], "socket closed")
        self.assertEqual(cw.tick(now=1001), 0, "backs off instead of retrying every tick")
        self.assertEqual(cw.tick(now=1000 + cw.RETRY_AFTER + 1000), 1)

    def test_panel_lists_the_waits_and_is_only_rewritten_when_they_change(self):
        self.wait(at=5000)
        self.wait(id="ev1", when="false", every=300, note="release")
        cw.tick(now=1000)
        text = cw.PANEL.read_text()
        rows = json.loads(text.split("const WAITS = ")[1].split(";\nconst TICKED")[0])
        self.assertEqual(
            [(r["id"], r["state"], r["surface"]) for r in rows], [("ev1", "event", "surf1"), ("abc123", "", "surf1")]
        )
        self.assertIn("exit 1", rows[0]["on"])
        self.assertNotIn("__", text)
        before = cw.PANEL.stat().st_mtime_ns
        cw.tick(now=1010)
        self.assertEqual(cw.PANEL.stat().st_mtime_ns, before)
        cw.tick(now=5000)
        self.assertNotIn("abc123", cw.PANEL.read_text())

    # --- nudging a message that stays queued ------------------------------------------------

    def nudges(self):
        return self.sent("send", "--surface", "surf1", "--", cw.NUDGE + "\n")

    def test_a_message_still_queued_for_an_idle_session_is_nudged_once_on_a_later_tick(self):
        self.wait(at=1000)
        cw.tick(now=1000)
        self.assertEqual(self.nudges(), [], "not in the tick that sent it")
        cw.tick(now=1010)
        self.assertEqual(self.nudges(), [], "not before NUDGE_AFTER")
        cw.tick(now=1030)
        self.assertEqual(len(self.nudges()), 1)
        cw.tick(now=1060)
        self.assertEqual(len(self.nudges()), 1, "at most once per message")
        done = json.loads((cw.DONE / "abc123.json").read_text())
        self.assertEqual((done.get("message"), done["nudged"]), (None, 1030))

    def test_a_refused_nudge_is_retried_on_the_next_tick_without_force(self):
        self.wait(at=1000)
        cw.tick(now=1000)
        self.send_refused = True  # someone is typing in that prompt, or a dialog is open
        cw.tick(now=1030)
        self.assertEqual(len(self.nudges()), 1)
        self.send_refused = False
        cw.tick(now=1060)
        self.assertEqual(len(self.nudges()), 2)
        self.assertEqual([c for c in self.sent("send") if "--force" in c], [])

    def test_a_running_session_is_never_nudged(self):
        self.wait(at=1000)
        cw.tick(now=1000)
        for lifecycle in ("running", "needsInput"):
            self.lifecycle = lifecycle
            cw.tick(now=1030)
        self.assertEqual(self.sent("send"), [])
        self.assertIn("message", json.loads((cw.DONE / "abc123.json").read_text()), "still watched")

    def test_a_session_busy_when_woken_is_left_to_cmux(self):
        self.lifecycle = "running"  # cmux delivers at its next step, so a nudge could only race that
        self.wait(at=1000)
        cw.tick(now=1000)
        self.lifecycle = "idle"
        cw.tick(now=1030)
        self.assertEqual(self.sent("send"), [])

    def test_only_the_wakes_own_live_session_in_that_surface_is_nudged(self):
        # cmux keeps an exited session listed as idle, and the plain shell left there would run the nudge.
        for knob, gone in (("alive", False), ("alive", None), ("session_id", "s2"), ("live_in", "surf2")):
            with self.subTest(**{knob: gone}):
                self.alive, self.session_id, self.live_in = True, "s1", "surf1"
                self.wait(id=f"{knob}{gone}", at=1000)
                cw.tick(now=1000)
                setattr(self, knob, gone)
                cw.tick(now=1030)
                self.assertEqual(self.sent("send"), [])
                self.assertNotIn("message", json.loads((cw.DONE / f"{knob}{gone}.json").read_text()))

    def test_one_nudge_per_surface_per_tick(self):
        self.wait(at=1000)
        self.wait(id="def456", at=1000)
        cw.tick(now=1000)
        cw.tick(now=1001)  # one wake per session per tick, so the second fires now
        cw.tick(now=1031)
        self.assertEqual(len(self.nudges()), 1, "the first nudge makes the session busy")

    def test_a_message_delivered_meanwhile_is_not_nudged_and_no_longer_watched(self):
        self.wait(at=1000)
        cw.tick(now=1000)
        self.queued = []
        cw.tick(now=1030)
        self.assertEqual(self.sent("send"), [])
        self.assertNotIn("message", json.loads((cw.DONE / "abc123.json").read_text()))
        looked = len(self.sent("agent", "inbox"))
        cw.tick(now=1060)
        self.assertEqual(len(self.sent("agent", "inbox")), looked)

    # --- waking another session ------------------------------------------------------------

    def add_from_dock(self, *argv):
        """Run `add` from a Dock terminal: no agent of its own, and CMUX_WORKSPACE_ID is the window."""
        caller = tempfile.TemporaryDirectory()
        self.addCleanup(caller.cleanup)
        env = {"CMUX_SURFACE_ID": "dock", "CMUX_WORKSPACE_ID": "window1", "CLAUDE_CONFIG_DIR": "/Users/me/.claude-dock"}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(cw.os.environ, env))
            stack.enter_context(mock.patch.object(cw.os, "getcwd", return_value=caller.name))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            cw.main(["add", *argv])
        (wait,) = cw.load_all()
        return wait, Path(caller.name)

    def test_add_for_another_surface_belongs_to_that_session(self):
        wait, _ = self.add_from_dock("--surface", "surf1", "--in", "5m", "resume the review")
        self.assertEqual(
            {k: wait[k] for k in ("surface", "session", "agent", "home", "workspace", "cwd")},
            {
                "surface": "surf1", "session": "s1", "agent": "claude", "home": "/Users/me/.claude-work",
                "workspace": "ws2", "cwd": "/target",
            },
        )  # fmt: skip

    def test_add_without_surface_keeps_the_directory_it_was_added_from(self):
        self.live_in = "dock"  # the calling terminal's own session, started in another directory
        wait, caller = self.add_from_dock("--when", "true", "p")
        self.assertEqual(wait["cwd"], str(caller))
        self.assertNotIn("when_cwd", wait)

    def test_add_for_another_surface_falls_back_to_the_caller_where_the_target_has_nothing(self):
        self.has_session = False
        wait, caller = self.add_from_dock("--surface", "surf1", "--in", "5m", "p")
        self.assertEqual((wait["workspace"], wait["cwd"], wait["agent"]), ("window1", str(caller), ""))

    def test_add_for_another_surface_without_a_launch_directory_resumes_in_its_cwd(self):
        self.launch_dir = None
        wait, _ = self.add_from_dock("--surface", "surf1", "--in", "5m", "p")
        self.assertEqual(wait["cwd"], "/target/worktree")

    def test_a_condition_for_another_surface_still_runs_where_the_wait_was_added(self):
        wait, caller = self.add_from_dock("--surface", "surf1", "--when", "test -e marker", "p")
        self.assertEqual(wait["cwd"], "/target", "a resume happens in the target's directory")
        (caller / "marker").touch()
        self.assertEqual(cw.tick(now=1000), 1)
        self.assertEqual(self.sent("agent", "message")[0][2], "surf1")

    def test_a_named_session_without_a_record_is_stored_and_resumed(self):
        self.has_session = False  # the agent exited cleanly, so cmux dropped its record
        wait, caller = self.add_from_dock("--surface", "surf1", "--session", "s9", "--in", "5m", "p")
        self.assertEqual(
            {k: wait[k] for k in ("session", "agent", "home", "workspace", "cwd")},
            {
                "session": "s9", "agent": "claude", "home": "/Users/me/.claude-dock",
                "workspace": "window1", "cwd": str(caller),
            },
        )  # fmt: skip
        self.assertEqual(cw.tick(now=wait["at"]), 1)
        (call,) = self.sent("new-workspace")  # window1 is not a workspace, so it gets one of its own
        self.assertEqual(call[call.index("--cwd") + 1], str(caller))
        self.assertTrue(command_of(call).startswith("CLAUDE_CONFIG_DIR=/Users/me/.claude-dock claude --resume s9 "))

    def test_a_named_session_that_matches_the_record_changes_nothing(self):
        wait, _ = self.add_from_dock("--surface", "surf1", "--session", "s1", "--in", "5m", "p")
        self.assertEqual((wait["session"], wait["home"], wait["workspace"]), ("s1", "/Users/me/.claude-work", "ws2"))

    def test_a_named_session_never_hijacks_a_different_one_in_that_surface(self):
        with self.assertRaises(SystemExit) as refused:
            self.add_from_dock("--surface", "surf1", "--session", "s9", "--in", "5m", "p")
        self.assertIn("'s1', not 's9'", str(refused.exception))
        self.assertEqual(cw.load_all(), [])

    def test_a_named_session_and_fresh_are_refused_together(self):
        with self.assertRaises(SystemExit) as refused:
            self.add_from_dock("--surface", "surf1", "--session", "s1", "--fresh", "--in", "5m", "p")
        self.assertIn("--fresh", str(refused.exception))
        self.assertEqual(cw.load_all(), [])


if __name__ == "__main__":
    unittest.main()
