import { strict as assert } from "node:assert";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
	fakeCli,
	load,
	sharedSuite,
	timed,
} from "../../../../../testsupport/pi_extension.mjs";

const extPath = fileURLToPath(
	new URL("../../witan/extensions/pi/workflow-context.ts", import.meta.url),
);
const codegraphPath = fileURLToPath(
	new URL(
		"../../../witan-code/witan_code/extensions/pi/codegraph.ts",
		import.meta.url,
	),
);

sharedSuite({ extPath, cli: "witan", customType: "witan-workflow-context" });

test("the message names this Pi session's id and how to start a session with it", async () => {
	const fake = fakeCli("witan");
	fake.set("exit", 1); // no block: the id still goes out
	const ext = await load(extPath, { sessionId: "pi-sid-42" });
	assert.match(
		ext.block(await ext.turn(), "witan-workflow-context"),
		/^This Pi session's id is `pi-sid-42`\. .*`witan session start <project> --phase <phase> --session-id pi-sid-42`/,
	);
});

for (const order of ["workflow first", "code graph first"]) {
	test(`both loaded (${order}): a cancel keeps a finished workflow block`, async () => {
		const witan = fakeCli("witan");
		witan.set("out", "WORKFLOW");
		const code = fakeCli("witan-code");
		code.set("out", "GRAPH");
		code.set("sleep", 10);
		const paths =
			order === "workflow first"
				? [extPath, codegraphPath]
				: [codegraphPath, extPath];
		const ext = await load(paths);
		const { value, ms } = await timed(() => ext.turn({ abort: 300 }));
		assert.ok(ms < 2000, `cancel took ${ms}ms`);
		assert.equal(ext.block(value, "witan-workflow-context"), "WORKFLOW");
		assert.equal(ext.block(value, "witan-code-graph"), undefined);
	});
}

test("both loaded: each keeps one copy of its own block and leaves other messages", async () => {
	const witan = fakeCli("witan");
	const code = fakeCli("witan-code");
	const ext = await load([extPath, codegraphPath]);
	for (const v of ["1", "2"]) {
		witan.set("out", `WORKFLOW ${v}`);
		code.set("out", `GRAPH ${v}`);
		await ext.turn();
		ext.transcript.push({ role: "custom", customType: "other", content: v });
	}
	const req = await ext.request();
	const kept = req
		.filter((m) => m.role === "custom")
		.map(
			(m) =>
				`${m.customType}: ${m.content.match?.(/(\w+ \d)\n/)?.[1] ?? m.content}`,
		);
	assert.deepEqual(kept, [
		"other: 1",
		"witan-workflow-context: WORKFLOW 2",
		"witan-code-graph: GRAPH 2",
		"other: 2",
	]);
	assert.equal(req[0].role, "system");
});
