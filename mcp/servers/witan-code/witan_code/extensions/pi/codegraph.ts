/**
 * witan-code — Pi extension
 *
 * Pi equivalent of the four Claude Code code-graph hooks:
 *  - session_start     : seed/refresh the repo's code graph in the background.
 *  - edit / write      : queue the edited file for re-indexing.
 *  - before_agent_start: inject the code-graph status block, rendered for
 *                        Pi's built-in MCP (`--client pi-builtin`) or
 *                        pi-mcp-adapter (`--client pi`), as a hidden message
 *                        filled in after Pi has shown the prompt.
 *  - session_shutdown  : compact the repo's store and the cross-repo bridge
 *                        store (throttled).
 *
 * Requires `witan-code` on PATH, or `witan` with witan-code mounted as
 * `witan code`. Best-effort: any failure is swallowed.
 *
 * Install: `witan-code setup --agent pi`, or symlink into
 * ~/.pi/agent/extensions/ (see configs/pi/README.md).
 */

import { execFile, execSync, spawn } from "node:child_process";
import { accessSync, constants, existsSync, statSync } from "node:fs";
import { delimiter, isAbsolute, resolve } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** Kill timeout for one `inject-context` read; matches `witan_code.setup.INJECT_CONTEXT_TIMEOUT_SECONDS`. */
const INJECT_CONTEXT_TIMEOUT_MS = 15_000;

const CUSTOM_TYPE = "witan-code-graph";

/** Mark the block as context, so the model doesn't echo it as part of the prompt. */
function asContext(text: string): string {
	return `<witan-context>\nBackground context from witan, not part of the user's request.\n\n${text}\n</witan-context>`;
}

/** `(live, HH:MM UTC)` stamps removed: a block that differs only in them is unchanged. */
function unstamped(text: string): string {
	return text.replace(/ \(live, \d{2}:\d{2} UTC\)/g, "");
}

/**
 * The request with one copy of our block: the oldest of the trailing run of
 * copies that match the newest. Older copies and empty placeholders are dropped.
 * Saved messages stay; undefined when there is nothing to drop.
 */
function oneCopy(messages: any[], customType: string): any[] | undefined {
	const ours = new Set<number>();
	messages.forEach((m, i) => {
		if (m?.role === "custom" && m.customType === customType) ours.add(i);
	});
	let keep = -1;
	let newest: string | undefined;
	for (const i of [...ours].reverse()) {
		const content = messages[i].content;
		if (typeof content !== "string" || !content) continue; // a placeholder
		if (newest === undefined) newest = unstamped(content);
		else if (unstamped(content) !== newest) break;
		keep = i;
	}
	if (ours.size === (keep < 0 ? 0 : 1)) return undefined;
	return messages.filter((_, i) => i === keep || !ours.has(i));
}

/** `pi` when pi-mcp-adapter's `mcp` proxy tool is registered, else `pi-builtin`. */
function piClient(pi: ExtensionAPI): "pi" | "pi-builtin" {
	try {
		return pi.getAllTools().some((tool) => tool?.name === "mcp")
			? "pi"
			: "pi-builtin";
	} catch {
		return "pi-builtin";
	}
}

const SRC_EXT = /\.(py|pyi|ts|tsx|js|jsx|mjs|cjs)$/;
const EDIT_TOOLS = new Set(["edit", "write"]);

function inGitRepo(cwd: string): boolean {
	try {
		execSync("git rev-parse --is-inside-work-tree", {
			cwd,
			stdio: ["ignore", "ignore", "ignore"],
		});
		return true;
	} catch {
		return false;
	}
}

/** `witan-code` if it's an executable on PATH (relative entries from `cwd`, as the child sees them), else `witan code`. */
function witanCode(cwd = process.cwd()): [string, string[]] {
	// .exe only: execFile can't run a Windows .cmd.
	const names =
		process.platform === "win32" ? ["witan-code.exe"] : ["witan-code"];
	const runnable = (p: string) => {
		try {
			accessSync(p, constants.X_OK);
			return statSync(p).isFile();
		} catch {
			return false;
		}
	};
	const found = (process.env.PATH ?? "")
		.split(delimiter)
		.some((dir) => dir && names.some((n) => runnable(resolve(cwd, dir, n))));
	return found ? ["witan-code", []] : ["witan", ["code"]];
}

/** Run a witan-code subcommand detached, writing `input` to its stdin; ignore failures. */
function runInBackground(args: string[], cwd?: string, input?: string): void {
	try {
		const [cmd, prefix] = witanCode(cwd);
		const child = spawn(cmd, [...prefix, ...args], {
			detached: true,
			stdio: [input === undefined ? "ignore" : "pipe", "ignore", "ignore"],
			...(cwd ? { cwd } : {}),
		});
		child.on("error", () => {}); // CLI not installed, etc.
		child.stdin?.on("error", () => {});
		child.stdin?.end(input);
		child.unref();
	} catch {
		/* ignore */
	}
}

function editedPath(event: any, cwd: string): string | null {
	const input = event?.input ?? {};
	const raw = input.path ?? input.file_path ?? input.filename;
	if (typeof raw !== "string" || raw.length === 0) return null;
	const abs = isAbsolute(raw) ? raw : resolve(cwd, raw);
	return SRC_EXT.test(abs) ? abs : null;
}

export default function codegraphExtension(pi: ExtensionAPI): void {
	let lastSent: string | undefined; // the block already in the model's context
	let abortRead: AbortController | undefined; // aborted by session_shutdown
	let placeholder = false; // a placeholder awaits this run's read
	let reading: Promise<string> | undefined;

	/** Run `inject-context` for the current MCP client without blocking Pi; "" on any failure or abort. */
	function read(cwd: string, runSignal?: AbortSignal): Promise<string> {
		const abort = new AbortController();
		abortRead = abort;
		const signal = runSignal
			? AbortSignal.any([abort.signal, runSignal])
			: abort.signal;
		if (signal.aborted) return Promise.resolve("");
		return new Promise((resolve) => {
			try {
				const [cmd, prefix] = witanCode(cwd);
				execFile(
					cmd,
					[...prefix, "inject-context", "--client", piClient(pi)],
					{ encoding: "utf8", timeout: INJECT_CONTEXT_TIMEOUT_MS, cwd, signal },
					(err, stdout) => resolve(err ? "" : String(stdout ?? "").trim()),
				);
			} catch {
				resolve("");
			}
		});
	}

	// Paths captured at tool_call, consumed at tool_result (FIFO), for Pi
	// builds where tool_result carries no input.
	const pending: string[] = [];

	pi.on("session_start", async (_event, ctx) => {
		if (inGitRepo(ctx.cwd)) runInBackground(["session-init"], ctx.cwd);
	});

	pi.on("tool_call", (event: any, ctx) => {
		if (!EDIT_TOOLS.has(event?.toolName)) return;
		pending.push(editedPath(event, ctx.cwd) ?? "");
	});

	// Queue the edited file for the checkout's drainer (`reindex-hook`).
	pi.on("tool_result", (event: any, ctx) => {
		if (!EDIT_TOOLS.has(event?.toolName)) return;
		const queued = pending.shift() ?? "";
		if (event?.isError) return;
		const p = editedPath(event, ctx.cwd) ?? queued;
		if (p && existsSync(p))
			runInBackground(
				["reindex-hook"],
				ctx.cwd,
				JSON.stringify({ tool_input: { file_path: p } }),
			);
	});

	// The read starts at agent_start, the first event with the run's abort
	// signal, and waits behind the shown prompt.
	pi.on("before_agent_start", async () => {
		placeholder = true;
		reading = undefined;
		return {
			message: { customType: CUSTOM_TYPE, content: [], display: false },
		};
	});

	pi.on("agent_start", async (_event: any, ctx: any) => {
		if (!placeholder) return; // agent.continue() runs have no placeholder
		placeholder = false;
		reading = read(ctx?.cwd ?? process.cwd(), ctx?.signal);
	});

	// Fill the message only when the block changed, live stamps aside;
	// otherwise it stays empty.
	pi.on("message_end", async (event: any) => {
		const message = event?.message;
		if (message?.customType !== CUSTOM_TYPE || !reading) return;
		const text = await reading; // never rejects
		reading = undefined;
		if (!text || unstamped(text) === lastSent) return;
		lastSent = unstamped(text);
		return { message: { ...message, content: asContext(text) } };
	});

	// A run that failed before agent_start must not leave its read to the next.
	pi.on("agent_end", async () => {
		placeholder = false;
		reading = undefined;
	});

	// Each saved copy would be sent on every request. context_with_system,
	// not context: a changed `context` list folds the system messages into one.
	pi.on("context_with_system", async (event: any) => {
		const messages = oneCopy(event?.messages ?? [], CUSTOM_TYPE);
		return messages ? { messages } : undefined;
	});

	// The block may no longer be in context: send it again next turn.
	const reset = async () => {
		lastSent = undefined;
	};
	pi.on("session_compact", reset);
	pi.on("session_tree", reset);

	pi.on("session_shutdown", async (_event, ctx: any) => {
		abortRead?.abort(); // or `pi -p` waits for it to exit
		if (inGitRepo(ctx?.cwd)) runInBackground(["checkpoint"], ctx.cwd);
	});
}
