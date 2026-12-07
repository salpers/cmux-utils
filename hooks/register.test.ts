import { expect, test } from "claude-code/testing";

const SURFACE = "77AC3A97-CD15-488C-A7E6-4DBA4F26BCC8";
const PARK = {
	command: "park",
	args: "",
	origin: { kind: "composer" },
	presentation: { isFullscreen: false, columns: 120 },
} as const;
const ran = (exitCode: number, stdout: string, stderr: string) => ({
	value: { exitCode, stdout, stderr, isStdoutTruncated: false, isStderrTruncated: false },
});

test("/park hands the tab to cmux-park, then exits", async ($, on) => {
	const runs: (readonly string[])[] = [];
	const waits: unknown[] = [];
	on("env.get", (_, e) => ({ value: e.name === "CMUX_SURFACE_ID" ? SURFACE : undefined }));
	on("command.register", (_, e) => ({ value: { command: e.name } }));
	on("process.run", (_, e) => {
		runs.push(e.argv);
		return ran(0, "parking once the session has exited\n", "");
	});
	on("clock.after", (_, e) => {
		waits.push(e);
		return { value: undefined };
	});
	on("session.start", (_, e) => ({ cwd: e.cwd }));

	await $.session.start({ cwd: "/", surface: "terminal", isInteractive: true });
	const result = await $.command.run(PARK);

	expect(runs).toEqual([["cmux-park", "now", "--on-exit", SURFACE]]);
	expect(result.text).toBe("Parking this session…");
	expect(waits.length).toBe(1);
});

test("/park stays when cmux-park refuses", async ($, on) => {
	const waits: unknown[] = [];
	on("env.get", (_, e) => ({ value: e.name === "CMUX_SURFACE_ID" ? SURFACE : undefined }));
	on("command.register", (_, e) => ({ value: { command: e.name } }));
	on("process.run", () => ran(1, "", "cmux-park: no running agent session in surface x\n"));
	on("clock.after", (_, e) => {
		waits.push(e);
		return { value: undefined };
	});
	on("session.start", (_, e) => ({ cwd: e.cwd }));

	await $.session.start({ cwd: "/", surface: "terminal", isInteractive: true });
	const result = await $.command.run(PARK);

	expect(result.text).toBe("cmux-park: no running agent session in surface x");
	expect(waits.length).toBe(0);
});
