// Runs a witan Pi extension (.ts) under Node against a fake `pi` and a fake
// CLI on PATH. Used by each package's tests/pi/*.test.mjs.

import { strict as assert } from "node:assert";
import {
	chmodSync,
	existsSync,
	mkdtempSync,
	readFileSync,
	writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { test } from "node:test";
import { pathToFileURL } from "node:url";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** A fake `name` CLI first on PATH; its output, exit code and delay are files set with `set`. */
export function fakeCli(name) {
	const dir = mkdtempSync(join(tmpdir(), "pi-ext-"));
	const file = (f) => join(dir, f);
	writeFileSync(
		file(name),
		`#!/bin/sh
echo "start $$ $*" >> '${file("log")}'
[ -f '${file("sleep")}' ] && sleep "$(cat '${file("sleep")}')"
[ -f '${file("out")}' ] && cat '${file("out")}'
echo "end $*" >> '${file("log")}'
exit "$(cat '${file("exit")}' 2>/dev/null || echo 0)"
`,
	);
	chmodSync(file(name), 0o755);
	process.env.PATH = `${dir}${delimiter}${process.env.PATH}`;
	const log = () =>
		existsSync(file("log"))
			? readFileSync(file("log"), "utf8").split("\n").filter(Boolean)
			: [];
	const lines = (kind, grep) =>
		log().filter((l) => l.startsWith(`${kind} `) && l.includes(grep));
	return {
		set: (f, v) => writeFileSync(file(f), String(v)),
		starts: (grep = "inject-context") => lines("start", grep),
		/** Wait until a run matching `grep` has finished. */
		async finished(grep) {
			for (let i = 0; !lines("end", grep).length; i++) {
				assert.ok(i < 200, `waited 5s for '${grep}': ${log()}`);
				await sleep(25);
			}
		},
	};
}

const WRAPPED =
	/^<witan-context>\nBackground context from witan, not part of the user's request\.\n\n([\s\S]*)\n<\/witan-context>$/;

/**
 * Load extensions against one fake `pi`. `turn` drives one run in Pi 1.10's
 * event order and returns `{ placeholders, messages }`, the finalized messages
 * unwrapped from <witan-context>.
 */
export async function load(
	extPaths,
	{ tools = [], sessionId = null, cwd = tmpdir() } = {},
) {
	const handlers = {};
	const pi = {
		on: (event, fn) => {
			handlers[event] = [...(handlers[event] ?? []), fn];
		},
		getAllTools: () => tools.map((name) => ({ name })),
	};
	for (const p of [extPaths].flat()) {
		const mod = await import(`${pathToFileURL(p).href}?${Math.random()}`);
		mod.default(pi);
	}
	const ctx = { cwd, sessionManager: { getSessionId: () => sessionId } };
	const fire = async (event, payload = {}) => {
		for (const h of handlers[event] ?? []) await h(payload, ctx);
	};
	/** `abort`: "before" (cancelled during preparation) or ms after agent_start. */
	const turn = async ({ messageType = "user", abort } = {}) => {
		const placeholders = [];
		for (const h of handlers.before_agent_start ?? []) {
			const r = await h(
				{ systemPrompt: "BASE", prompt: "hi", messageType },
				ctx,
			);
			assert.equal(r?.systemPrompt, undefined, "replaced the system prompt");
			if (r?.message) placeholders.push({ role: "custom", ...r.message });
		}
		const run = new AbortController();
		ctx.signal = run.signal;
		if (abort === "before") run.abort();
		await fire("agent_start");
		if (typeof abort === "number") setTimeout(() => run.abort(), abort);
		const messages = [];
		for (let message of placeholders) {
			for (const h of handlers.message_end ?? []) {
				const r = await h({ message }, ctx);
				if (r?.message) message = r.message;
			}
			if (typeof message.content === "string") {
				const m = message.content.match(WRAPPED);
				assert.ok(m, `not wrapped as context: ${message.content}`);
				message = { ...message, content: m[1] };
			}
			messages.push(message);
		}
		ctx.signal = undefined;
		return { placeholders, messages };
	};
	/** The finalized content of `customType`'s message; undefined when it stayed empty. */
	const block = (r, customType) => {
		const m = r.messages.find((x) => x.customType === customType);
		assert.ok(m, `no ${customType} message`);
		return typeof m.content === "string" ? m.content : undefined;
	};
	return { fire, turn, block, tools };
}

export async function timed(fn) {
	const t = performance.now(); // monotonic: Date.now() can jump
	const value = await fn();
	return { value, ms: Math.round(performance.now() - t) };
}

/** The run lifecycle both extensions share. */
export function sharedSuite({ extPath, cli, customType }) {
	test("an empty hidden message, filled in when the block changed", async () => {
		const fake = fakeCli(cli);
		fake.set("out", "BLOCK A\n");
		const ext = await load(extPath);
		const r = await ext.turn();
		assert.deepEqual(r.placeholders, [
			{ role: "custom", customType, content: [], display: false },
		]);
		assert.match(ext.block(r, customType), /^BLOCK A/);
		fake.set("out", "BLOCK B");
		// A run an extension started reads too.
		const next = await ext.turn({ messageType: "custom" });
		assert.equal(ext.block(next, customType), "BLOCK B");
		assert.equal(fake.starts().length, 2);
		assert.equal(ext.block(await ext.turn(), customType), undefined);
		await ext.fire("session_compact");
		assert.match(ext.block(await ext.turn(), customType), /^BLOCK B/);
	});

	test("before_agent_start starts no read", async () => {
		const fake = fakeCli(cli);
		const ext = await load(extPath);
		await ext.fire("before_agent_start", { prompt: "hi", messageType: "user" });
		await sleep(100);
		assert.equal(fake.starts().length, 0);
	});

	test("a cancel kills a running read and the message stays empty", async () => {
		const fake = fakeCli(cli);
		fake.set("sleep", 10);
		fake.set("out", "BLOCK");
		const ext = await load(extPath);
		const { value, ms } = await timed(() => ext.turn({ abort: 200 }));
		assert.ok(ms < 2000, `cancel took ${ms}ms`);
		const content = ext.block(value, customType);
		assert.ok(!content?.includes("BLOCK"), content);
	});

	test("a cancel during preparation starts no read", async () => {
		const fake = fakeCli(cli);
		fake.set("out", "BLOCK");
		const ext = await load(extPath);
		const r = await ext.turn({ abort: "before" });
		assert.ok(!ext.block(r, customType)?.includes("BLOCK"));
		assert.equal(fake.starts().length, 0);
	});
}
