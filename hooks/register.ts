// /park: hand this session's cmux tab to `cmux-park`, then exit. Runs without a model turn.
import type { Register } from "claude-code";

export const register: Register = (on) => {
	on("session.start", async ($, e, next) => {
		// Only inside cmux: parking keeps a cmux tab.
		if (await $.env.get("CMUX_SURFACE_ID")) {
			await $.command.register({
				name: "park",
				description: "Park this session: free its memory, keep its cmux tab, resume on a keypress",
			});
		}
		return next(e);
	});

	on("command.run", { command: "park" }, async ($) => {
		const surface = (await $.env.get("CMUX_SURFACE_ID")) ?? "";
		let result: { exitCode: number; stdout: string; stderr: string };
		try {
			// cmux-park saves the screen now and takes over the tab once this session has exited.
			result = await $.process.run(["cmux-park", "now", "--on-exit", surface]);
		} catch {
			return { text: "cmux-park is not installed: uv tool install git+https://github.com/salpers/cmux-utils" };
		}
		if (result.exitCode !== 0) {
			return { text: (result.stderr || result.stdout).trim() || "cmux-park failed" };
		}
		// Exit runs after this command, when the session is idle.
		$.clock.after(0, async () => $.command.run({ command: "exit" }));
		return { text: "Parking this session…" };
	});
};
