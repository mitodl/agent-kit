import { strict as assert } from "node:assert";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
	fakeCli,
	load,
	sharedSuite,
} from "../../../../../testsupport/pi_extension.mjs";

const extPath = fileURLToPath(
	new URL("../../witan_code/extensions/pi/codegraph.ts", import.meta.url),
);

sharedSuite({ extPath, cli: "witan-code", customType: "witan-code-graph" });

test("each run reads for the MCP client registered then", async () => {
	const fake = fakeCli("witan-code");
	fake.set("out", "BLOCK");
	const ext = await load(extPath);
	await ext.turn();
	ext.tools.push("mcp"); // pi-mcp-adapter registered late
	await ext.turn();
	const starts = fake.starts();
	assert.match(starts[0], /--client pi-builtin$/);
	assert.match(starts[1], /--client pi$/);
});

test("with only `witan` on PATH, commands go through `witan code`", async () => {
	const path = process.env.PATH;
	process.env.PATH = "/usr/bin:/bin"; // drop earlier tests' fake witan-code
	try {
		const fake = fakeCli("witan");
		fake.set("out", "BLOCK");
		const ext = await load(extPath, { cwd: process.cwd() }); // a git checkout
		await ext.fire("session_start");
		assert.equal(ext.block(await ext.turn(), "witan-code-graph"), "BLOCK");
		await fake.finished("session-init");
		const cmds = fake.starts("").map((l) => l.split(" ").slice(2, 4).join(" "));
		assert.ok(cmds.includes("code inject-context"), cmds.join(", "));
		assert.ok(cmds.includes("code session-init"), cmds.join(", "));
	} finally {
		process.env.PATH = path;
	}
});
