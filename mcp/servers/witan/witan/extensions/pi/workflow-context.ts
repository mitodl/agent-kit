/**
 * witan workflow context — Pi extension
 *
 * Pi equivalent of two Claude Code hooks:
 *  - `workflow-context-inject` (UserPromptSubmit): injects active
 *    WorkflowProjects and ready tasks for the current repo as a hidden
 *    message on each run, filled in after Pi has shown the prompt.
 *  - `workflow-session-checkpoint.sh` (Stop): on session end, runs `witan
 *    session-checkpoint`, which compacts the memory graph store (throttled)
 *    and auto-closes the active WorkflowSession, looked up by this Pi
 *    session's id.
 *
 * Requires `witan` on PATH. Best-effort: any failure is swallowed.
 *
 * Install: `witan setup --agent pi`, or symlink into ~/.pi/agent/extensions/
 * (see configs/pi/README.md).
 */

import { execFile, spawn } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** Kill timeout for one `witan inject-context` read; matches `witan.setup.INJECT_CONTEXT_TIMEOUT_SECONDS`. */
const INJECT_CONTEXT_TIMEOUT_MS = 45_000;

const CUSTOM_TYPE = "witan-workflow-context";

function sessionIdOf(ctx: any): string | undefined {
	try {
		return ctx?.sessionManager?.getSessionId?.();
	} catch {
		return undefined;
	}
}

/** The block plus this session's id, and how to start a session that auto-closes. */
function withSessionId(text: string, ctx: any): string {
	const sessionId = sessionIdOf(ctx);
	if (!sessionId) return text;
	const line =
		`This Pi session's id is \`${sessionId}\`. On Pi, start a workflow session with ` +
		`\`witan session start <project> --phase <phase> --session-id ${sessionId}\` ` +
		"instead of calling `workflow_session_start` directly, so it closes when Pi " +
		"exits, and use the session slug it prints.";
	return text ? `${text}\n\n${line}` : line;
}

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

/** Run a witan subcommand detached in the background; ignore all failures. */
function runInBackground(
	args: string[],
	cwd?: string,
	env?: NodeJS.ProcessEnv,
): void {
	try {
		const child = spawn("witan", args, {
			detached: true,
			stdio: "ignore",
			...(cwd ? { cwd } : {}),
			...(env ? { env } : {}),
		});
		child.on("error", () => {}); // CLI not installed, etc.
		child.unref();
	} catch {
		/* ignore */
	}
}

export default function workflowContextExtension(pi: ExtensionAPI): void {
	let lastSent: string | undefined; // the block already in the model's context
	let abortRead: AbortController | undefined; // aborted by session_shutdown
	let pending = false; // a placeholder awaits this run's read
	let reading: Promise<string> | undefined;

	/** Run `witan inject-context` without blocking Pi; "" on any failure or abort. */
	function read(cwd: string, runSignal?: AbortSignal): Promise<string> {
		const abort = new AbortController();
		abortRead = abort;
		const signal = runSignal
			? AbortSignal.any([abort.signal, runSignal])
			: abort.signal;
		if (signal.aborted) return Promise.resolve("");
		return new Promise((resolve) => {
			try {
				execFile(
					"witan",
					["inject-context"],
					{ encoding: "utf8", timeout: INJECT_CONTEXT_TIMEOUT_MS, cwd, signal },
					(err, stdout) => resolve(err ? "" : String(stdout ?? "").trim()),
				);
			} catch {
				resolve("");
			}
		});
	}

	// The read starts at agent_start, the first event with the run's abort
	// signal, and waits behind the shown prompt. Per run, not ahead: the CLI
	// marks comments delivered when it renders them.
	pi.on("before_agent_start", async () => {
		pending = true;
		reading = undefined;
		return {
			message: { customType: CUSTOM_TYPE, content: [], display: false },
		};
	});

	pi.on("agent_start", async (_event: any, ctx: any) => {
		if (!pending) return; // agent.continue() runs have no placeholder
		pending = false;
		const signal: AbortSignal | undefined = ctx?.signal;
		// A killed read leaves the message empty, so the last block stays the one sent.
		reading = read(ctx?.cwd ?? process.cwd(), signal).then((text) =>
			!text && signal?.aborted ? "" : withSessionId(text, ctx),
		);
	});

	// Fill the message only when the block changed, live stamps aside;
	// otherwise it stays empty.
	pi.on("message_end", async (event: any) => {
		const message = event?.message;
		if (message?.customType !== CUSTOM_TYPE || !reading) return;
		const content = await reading; // never rejects
		reading = undefined;
		if (!content || unstamped(content) === lastSent) return;
		lastSent = unstamped(content);
		return { message: { ...message, content: asContext(content) } };
	});

	// A run that failed before agent_start must not leave its read to the next.
	pi.on("agent_end", async () => {
		pending = false;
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
		runInBackground(["session-checkpoint"], ctx?.cwd, checkpointEnv(ctx));
	});
}

/** Enclosing sessions' ids dropped and this Pi session's set, so the checkpoint closes only this one. */
function checkpointEnv(ctx: any): NodeJS.ProcessEnv {
	const sessionId = sessionIdOf(ctx);
	const env: NodeJS.ProcessEnv = { ...process.env };
	delete env.WITAN_SESSION_ID;
	delete env.CLAUDE_SESSION_ID;
	delete env.PI_SESSION_ID;
	delete env.CODEX_SESSION_ID;
	if (sessionId) env.PI_SESSION_ID = sessionId;
	return env;
}
