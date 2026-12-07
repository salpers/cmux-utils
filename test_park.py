"""Run with: python3 -m unittest"""

import contextlib
import io
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cmux_utils import core, park


def ok(stdout=""):
    return subprocess.CompletedProcess([], 0, stdout, "")


class Parking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for target, name, path in (
            (park, "PARKED", self.home / "parked"),
            (park, "PINS", self.home / "pins.json"),
            (core, "CONFIG", self.home / "config.json"),
        ):
            self.enterContext(mock.patch.object(target, name, path))
        self.calls = []
        self.screen = "⏺ done\n❯ \n"
        self.enterContext(mock.patch.object(core, "cmux", self.fake_cmux))
        self.enterContext(mock.patch.object(park.time, "sleep", lambda _: None))

    if not hasattr(unittest.TestCase, "enterContext"):  # Python < 3.11

        def enterContext(self, cm):
            value = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
            return value

    def fake_cmux(self, *args):
        self.calls.append(args)
        if args[0] == "read-screen":
            return ok(self.screen)
        if args[0] == "tree":
            return ok(json.dumps({"windows": [{"panes": [{"id": "surf1", "title": "fix the build"}]}]}))
        return ok()

    def session(self, **extra):
        return {
            "session_id": "s1", "surface_id": "surf1", "workspace_id": "ws1", "agent": "claude", "pid": 4242,
            "agent_lifecycle": "idle", "session_home": "/Users/me/.claude-work", "cwd": "/repo",
            "updated_at_unix": 1000, **extra,
        }  # fmt: skip

    def sent(self, name):
        return [c for c in self.calls if c[0] == name]

    def test_resume_command_drops_the_prompt_and_keeps_the_config_dir(self):
        self.assertEqual(
            park.resume_command(self.session()), "CLAUDE_CONFIG_DIR=/Users/me/.claude-work claude --resume s1"
        )

    def test_resume_command_uses_a_wrapper_from_the_config(self):
        core.CONFIG.write_text(json.dumps({"agents": {"claude": {"resume": "cc -r {session} {prompt}"}}}))
        self.assertEqual(park.resume_command(self.session()), "cc -r s1")

    def test_a_session_is_refused_for_each_reason_it_might_still_be_needed(self):
        now = 1000 + 13 * 3600
        self.assertEqual(park.refusal(self.session(), 12 * 3600, now), "")
        self.assertEqual(park.refusal(self.session(), 14 * 3600, now), "recently used")
        self.assertEqual(park.refusal(self.session(agent_lifecycle="backgroundWorkPending")), "backgroundWorkPending")
        self.screen = "❯ half a thought\n"
        self.assertEqual(park.refusal(self.session()), "text in the prompt")
        park.PINS.write_text(json.dumps(["surf1"]))
        self.assertEqual(park.refusal(self.session()), "pinned")

    def test_idle_time_counts_from_the_last_answer_not_from_a_resume(self):
        transcript = self.home / "t.jsonl"
        lines = [
            {"type": "assistant", "timestamp": "2026-12-01T09:39:16.330Z"},
            {"type": "user", "timestamp": "2026-12-07T15:37:40.685Z"},  # cmux resumed it after a restart
            {"type": "bridge-session"},
        ]
        transcript.write_text("\n".join(map(json.dumps, lines)))
        worked = park.last_worked(self.session(transcript_path=str(transcript)))
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.gmtime(worked)), "2026-12-01 09:39")
        self.assertEqual(park.last_worked(self.session(transcript_path="/nowhere")), 1000)

    def park(self, **extra):
        gone = mock.Mock(side_effect=[None, ProcessLookupError])  # TERM is sent, then the pid is gone
        with mock.patch.object(park.os, "kill", gone), mock.patch.object(park, "is_agent", return_value=True):
            return park.park(self.session(**extra)), gone

    def test_parking_stops_the_agent_and_leaves_a_waiter_that_resumes_it(self):
        result, kill = self.park()
        self.assertEqual(result, "parked")
        self.assertEqual(kill.call_args_list[0], mock.call(4242, park.signal.SIGTERM))
        line = self.sent("send")[0][-1]
        self.assertEqual(line, " cmux-park wait s1 && CLAUDE_CONFIG_DIR=/Users/me/.claude-work claude --resume s1\n")
        self.assertEqual(self.sent("rename-tab")[0][-1], "⏸ fix the build")
        record = park.records()[0]
        self.assertEqual((record["session"], record["title"]), ("s1", "fix the build"))
        self.assertEqual((park.PARKED / "s1.txt").read_text(), "⏺ done\n❯\n")

    def test_now_takes_the_short_surface_id_that_sweep_prints(self):
        live = [self.session(surface_id="77AC3A97-0000"), self.session(surface_id="77AC0000-0000", session_id="s2")]
        with (
            mock.patch.object(park, "live_sessions", return_value=live),
            mock.patch.object(park, "runs_under", return_value=False),
            mock.patch.object(park, "park", return_value="parked") as parked,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(park.main(["now", "77ac3a97"]), 0)
            self.assertEqual(parked.call_args[0][0]["surface_id"], "77AC3A97-0000")
            with self.assertRaises(SystemExit) as ambiguous:
                park.main(["now", "77AC"])
        self.assertIn("matches 2 sessions", str(ambiguous.exception))

    def test_on_exit_waits_for_the_agent_to_leave_instead_of_stopping_it(self):
        gone = mock.Mock(side_effect=[None, ProcessLookupError])  # still there once, then gone; never a TERM
        with (
            mock.patch.object(park.os, "kill", gone),
            mock.patch.object(park, "is_agent", return_value=True),
            mock.patch.object(park, "background") as background,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(park.park(self.session(), on_exit=True), "parked")
        background.assert_called_once()
        self.assertNotIn(park.signal.SIGTERM, [c.args[1] for c in gone.call_args_list])
        self.assertEqual((park.PARKED / "s1.txt").read_text(), "⏺ done\n❯\n")  # taken before the agent left
        self.assertTrue(self.sent("send")[0][-1].startswith(" cmux-park wait s1 && "))

    def test_a_reused_pid_is_never_signalled(self):
        with mock.patch.object(park.os, "kill") as kill, mock.patch.object(park, "is_agent", return_value=False):
            self.assertIn("left alone", park.park(self.session()))
        kill.assert_not_called()
        self.assertEqual(self.sent("send"), [])

    def test_a_key_in_the_parked_tab_shows_the_last_screen_and_hands_back_to_the_shell(self):
        self.park()
        out = io.StringIO()
        with mock.patch.object(park, "read_key"), contextlib.redirect_stdout(out):
            self.assertEqual(park.main(["wait", "s1"]), 0)  # exit 0 lets the shell run the resume command
        self.assertIn("⏺ done", out.getvalue())
        self.assertIn("press any key to resume", out.getvalue())
        self.assertEqual(self.sent("rename-tab")[-1][-1], "fix the build")
        self.assertEqual(park.records(), [])


if __name__ == "__main__":
    unittest.main()
