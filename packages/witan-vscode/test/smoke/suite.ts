// Runs inside the VS Code that test/smoke/run.mjs starts, with the packaged
// extension loaded and a real `witan lsp` behind it. Bundled to
// out/smoke/suite.cjs by esbuild.mjs.

import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import type { Relayed } from "../../src/board";
import type { WitanApi } from "../../src/extension";
// Types only: the suite is its own bundle, so the extension's node classes
// are not the ones `instanceof` would see here.
import type {
	ProjectNode,
	SectionNode,
	TaskNode,
	WaveNode,
	WorkNode,
} from "../../src/tree";

interface Smoke {
	repo: string;
	record: string;
	launchTask: string;
	literal: string;
	failTask: string;
	symbolTask: string;
	project: string;
	symbol: string;
	unfiledTask: string;
	otherTask: string;
	waveBase: string;
	waveNext: string;
	/** VS Code's logs directory, which holds the witan output channel's file. */
	logs: string;
}

const TIMEOUT_MS = 60_000;

async function until<T>(
	what: string,
	probe: () => Promise<T | undefined> | T | undefined,
): Promise<T> {
	const deadline = Date.now() + TIMEOUT_MS;
	for (;;) {
		const value = await probe();
		if (value !== undefined) {
			return value;
		}
		if (Date.now() > deadline) {
			throw new Error(`timed out waiting for ${what}`);
		}
		await new Promise((resolve) => setTimeout(resolve, 250));
	}
}

function agentRuns(smoke: Smoke): Array<{
	argv: string[];
	cwd: string;
	env: Record<string, string | null>;
}> {
	return fs
		.readdirSync(smoke.record)
		.map((f) =>
			JSON.parse(fs.readFileSync(path.join(smoke.record, f), "utf8")),
		);
}

/** A section's task slugs, refreshed first unless `cached`: the tree as the
 * view would draw it now, without forcing a reload. */
async function sectionSlugs(
	api: WitanApi,
	label: string,
	cached = false,
): Promise<string[]> {
	if (!cached) {
		api.tree.refresh();
	}
	const sections = await api.tree.getChildren();
	const section = sections.find(
		(s: WorkNode): s is SectionNode => "rows" in s && s.label === label,
	);
	assert.ok(section, `no ${label} section in ${sections.length} root nodes`);
	return (await api.tree.getChildren(section))
		.filter((n): n is TaskNode => "task" in n)
		.map((n) => n.task.slug);
}

/** The witan output channel as VS Code wrote it to disk, what a person
 * reads in the Output panel. */
function witanLog(smoke: Smoke): string {
	const file = fs
		.readdirSync(smoke.logs, { recursive: true, encoding: "utf8" })
		.find((f) => f.endsWith(path.join("mitol.witan", "witan.log")));
	return file ? fs.readFileSync(path.join(smoke.logs, file), "utf8") : "";
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * The witan output at the default log level: no `[error]` line but the
 * failed launch the suite causes on purpose, and no message bodies.
 *
 * Server stderr reaches the log on its own pipe, after the responses the
 * checks waited for, so this reads once the log has stopped growing. A line
 * later than that is still caught: the verbose check repeats this before it
 * switches the server, so the whole session up to then is covered.
 */
async function assertQuietLog(smoke: Smoke): Promise<void> {
	let previous: string | undefined;
	const log = await until("the witan log to stop growing", async () => {
		const now = witanLog(smoke);
		if (now === previous) {
			return now;
		}
		previous = now;
		await sleep(1000);
		return undefined;
	});
	const errors = log
		.split("\n")
		.filter(
			(line) =>
				line.includes("[error]") &&
				!line.includes(`launch of ${smoke.failTask} failed`),
		);
	assert.deepEqual(errors, [], log);
	assert.ok(!log.includes("Sending data"), log);
}

/** How long each attempt at a scope pick waits for the picker to be drawn. */
const PICKER_DRAW_WAITS_MS = [500, 1500, 4000];

/**
 * Choose the item `steps` below the first in the scope picker, as a person
 * would with the arrow keys and Enter, until the tree's scope is `picked`
 * says it should be. A choice that opens the project picker takes that
 * picker's first project.
 *
 * No API says when the picker is drawn, and arrow keys sent before then are
 * lost, so the accept takes the first item. Each attempt waits longer; a
 * picker that never switches the scope fails every attempt.
 */
async function pickScope(
	api: WitanApi,
	steps: number,
	picked: (scope: WitanApi["tree"]["scope"]) => boolean,
): Promise<void> {
	for (const wait of PICKER_DRAW_WAITS_MS) {
		await pickOnce(steps, wait);
		if (picked(api.tree.scope)) {
			return;
		}
	}
	assert.fail(
		`${steps} down in the scope picker left ${JSON.stringify(api.tree.scope)}`,
	);
}

async function pickOnce(steps: number, drawWaitMs: number): Promise<void> {
	let settled = false;
	const picked = Promise.resolve(
		vscode.commands.executeCommand("witanClient.pickScope"),
	).finally(() => {
		settled = true;
	});
	await sleep(drawWaitMs);
	for (let i = 0; i < steps; i++) {
		await vscode.commands.executeCommand(
			"workbench.action.quickOpenSelectNext",
		);
	}
	// Accept again until the command returns: the project picker opens only
	// after the server lists the projects. With no picker open, accepting does
	// nothing.
	await until("the scope picker to close", async () => {
		if (!settled) {
			await vscode.commands.executeCommand(
				"workbench.action.acceptSelectedQuickOpenItem",
			);
			await sleep(250);
		}
		return settled ? true : undefined;
	});
	await picked;
}

/** The open board panels' tabs, across every editor group. */
function boardTabs(): vscode.Tab[] {
	return vscode.window.tabGroups.all
		.flatMap((g) => g.tabs)
		.filter((t) => {
			// Read by shape: the suite is its own bundle, so `instanceof` against
			// its TabInputWebview does not see the editor's.
			const viewType = (t.input as { viewType?: unknown } | undefined)
				?.viewType;
			return typeof viewType === "string" && viewType.endsWith("witan.board");
		});
}

function allTabs(): string {
	return JSON.stringify(
		vscode.window.tabGroups.all
			.flatMap((g) => g.tabs)
			.map((t) => [t.label, (t.input as { viewType?: unknown })?.viewType]),
	);
}

/** Collect relayed requests until disposed, and wait for one of a tool. */
function watchRelay(api: WitanApi) {
	const relayed: Relayed[] = [];
	const watching = api.boards.onDidRelay((r) => relayed.push(r));
	const wait = (what: string, tool: string) =>
		until(what, () =>
			relayed.some((r) => r.tool === tool) ? true : undefined,
		).catch((err: Error) => {
			throw new Error(
				`${err.message}; relayed so far: ${JSON.stringify(relayed)}`,
			);
		});
	return { relayed, wait, dispose: () => watching.dispose() };
}

const checks: Array<[string, (api: WitanApi, smoke: Smoke) => Promise<void>]> =
	[
		[
			"the server starts with both plugins",
			async (api) => {
				const status = (await api.request("witan.status", {})) as {
					plugins: Array<{ name: string }>;
				};
				assert.deepEqual(status.plugins.map((p) => p.name).sort(), [
					"code",
					"council",
				]);
			},
		],
		[
			"the tree lists ready work for the open repo",
			async (api, smoke) => {
				const ready = await sectionSlugs(api, "Ready");
				for (const slug of [
					smoke.launchTask,
					smoke.failTask,
					smoke.symbolTask,
				]) {
					assert.ok(ready.includes(slug), `${slug} not in Ready: ${ready}`);
				}
			},
		],
		[
			"a task launches into a terminal with the spec's env and a claim",
			async (api, smoke) => {
				const folder = vscode.workspace.workspaceFolders?.[0];
				assert.ok(folder);
				await api.launch("task", folder, smoke.launchTask);
				const run = await until("the agent to run", () =>
					agentRuns(smoke).find((r) =>
						r.argv.at(-1)?.includes(smoke.launchTask),
					),
				);
				assert.equal(fs.realpathSync(run.cwd), fs.realpathSync(smoke.repo));
				// The prompt arrives as witan wrote it, with nothing substituted.
				assert.ok(
					run.argv.at(-1)?.includes(`Smoke launch ${smoke.literal}`),
					`the prompt was rewritten: ${run.argv.at(-1)}`,
				);
				// unset_env took the editor's agent-session variables back out, the
				// local store left WITAN_TARGET unset, and nothing else was dropped.
				assert.deepEqual(run.env, {
					CLAUDE_SESSION_ID: null,
					CLAUDE_PROJECT_DIR: null,
					WITAN_REPO: null,
					WITAN_TARGET: null,
					SMOKE_KEPT: "kept",
				});
				const mine = await sectionSlugs(api, "In progress (mine)");
				assert.ok(mine.includes(smoke.launchTask), `not in progress: ${mine}`);
			},
		],
		[
			"a launch whose agent is missing releases the claim it took",
			async (api, smoke) => {
				const folder = vscode.workspace.workspaceFolders?.[0];
				assert.ok(folder);
				const settings = vscode.workspace.getConfiguration("witan");
				const agent = settings.inspect<string>("agent")?.globalValue;
				await settings.update(
					"agent",
					"no-such-agent",
					vscode.ConfigurationTarget.Global,
				);
				try {
					await api.launch("task", folder, smoke.failTask);
				} finally {
					await settings.update(
						"agent",
						agent,
						vscode.ConfigurationTarget.Global,
					);
				}
				const ready = await sectionSlugs(api, "Ready");
				assert.ok(ready.includes(smoke.failTask), `still claimed: ${ready}`);
				const mine = await sectionSlugs(api, "In progress (mine)");
				assert.ok(!mine.includes(smoke.failTask));
			},
		],
		[
			"a project launches into a terminal and claims nothing",
			async (api, smoke) => {
				const folder = vscode.workspace.workspaceFolders?.[0];
				assert.ok(folder);
				const before = agentRuns(smoke).length;
				await api.launch("project", folder, smoke.project);
				const run = await until("the project agent to run", () =>
					agentRuns(smoke).length > before
						? agentRuns(smoke).find((r) =>
								r.argv.at(-1)?.includes(smoke.project),
							)
						: undefined,
				);
				assert.equal(run.env.SMOKE_KEPT, "kept");
			},
		],
		[
			`the Copilot handoff command exists in VS Code ${vscode.version}`,
			async (api) => {
				assert.equal((await api.handoffs()).copilot, true);
			},
		],
		[
			"hover shows the task naming the symbol",
			async (_api, smoke) => {
				const doc = await vscode.workspace.openTextDocument(
					path.join(smoke.repo, "app", "svc.py"),
				);
				await vscode.window.showTextDocument(doc);
				const text = await until("a witan hover", async () => {
					const hovers = await vscode.commands.executeCommand<vscode.Hover[]>(
						"vscode.executeHoverProvider",
						doc.uri,
						new vscode.Position(0, 7),
					);
					const value = hovers
						.flatMap((h) => h.contents)
						.map((c) => (typeof c === "string" ? c : c.value))
						.join("\n");
					return value.includes("witan") ? value : undefined;
				});
				assert.ok(
					text.includes(smoke.symbolTask),
					`hover has no ${smoke.symbolTask}: ${text}`,
				);
			},
		],
		[
			"CodeLens, definition and references come from the code graph",
			async (_api, smoke) => {
				const svc = vscode.Uri.file(path.join(smoke.repo, "app", "svc.py"));
				const lenses = await until("CodeLens", async () => {
					const found = await vscode.commands.executeCommand<vscode.CodeLens[]>(
						"vscode.executeCodeLensProvider",
						svc,
						10,
					);
					return found.some((l) => l.command?.title) ? found : undefined;
				});
				assert.ok(lenses.length > 0);
				// `helper()` on line 2 is defined on line 5.
				const definitions = await vscode.commands.executeCommand<
					Array<vscode.Location | vscode.LocationLink>
				>("vscode.executeDefinitionProvider", svc, new vscode.Position(2, 16));
				assert.ok(
					definitions.some(
						(d) => ("range" in d ? d.range : d.targetRange).start.line === 5,
					),
					`no definition on line 5: ${JSON.stringify(definitions)}`,
				);
				const references = await vscode.commands.executeCommand<
					vscode.Location[]
				>("vscode.executeReferenceProvider", svc, new vscode.Position(0, 7));
				assert.ok(
					references.some((r) => r.uri.path.endsWith("app/main.py")),
					`no reference from main.py: ${JSON.stringify(references)}`,
				);
			},
		],
		[
			"the witan output has no errors and no message bodies after start, hover and CodeLens",
			async (_api, smoke) => {
				await until("the server's startup line", () =>
					witanLog(smoke).includes("witan: plugins") ? true : undefined,
				);
				await assertQuietLog(smoke);
			},
		],
		[
			"a project's tasks show under it by dependency wave",
			async (api, smoke) => {
				api.tree.refresh();
				const sections = await api.tree.getChildren();
				const projects = sections.find(
					(s: WorkNode): s is SectionNode =>
						"rows" in s && s.label === "Projects",
				);
				assert.ok(projects, "no Projects section");
				const project = (await api.tree.getChildren(projects)).find(
					(n): n is ProjectNode =>
						"project" in n && n.project.slug === smoke.project,
				);
				assert.ok(project, `${smoke.project} is not under Projects`);
				const waves = (await api.tree.getChildren(project)).filter(
					(n): n is WaveNode => "tasks" in n,
				);
				const slugs = (wave: WaveNode | undefined) =>
					wave?.tasks.map((t) => t.slug) ?? [];
				const [first, second] = waves;
				assert.equal(first?.label, "Wave 0 (ready)");
				assert.ok(slugs(first).includes(smoke.waveBase), String(slugs(first)));
				assert.equal(second?.label, "Wave 1");
				assert.deepEqual(slugs(second), [smoke.waveNext]);
				const [next] = (await api.tree.getChildren(second)).filter(
					(n): n is TaskNode => "task" in n,
				);
				assert.ok(next);
				// A waiting task offers no Run in Terminal; it lists its blocker.
				assert.equal(
					api.tree.getTreeItem(next).contextValue,
					"witanWaitingTask",
				);
				const blockers = (await api.tree.getChildren(next)).filter(
					(n): n is TaskNode => "task" in n,
				);
				assert.deepEqual(
					blockers.map((b) => b.task.slug),
					[smoke.waveBase],
				);
				const [base] = (await api.tree.getChildren(first)).filter(
					(n): n is TaskNode => "task" in n && n.task.slug === smoke.waveBase,
				);
				assert.ok(base);
				assert.equal(api.tree.getTreeItem(base).contextValue, "witanTask");
			},
		],
		[
			"the board and Bridge tabs read through the language server",
			async (api) => {
				// The page posting a request at all means the bundle loaded and its
				// scripts ran under the panel's policy; each answer means the read
				// crossed the relay and the server on the folder's route.
				const { relayed, wait, dispose } = watchRelay(api);
				try {
					const folder = vscode.workspace.workspaceFolders?.[0];
					assert.ok(folder, "no workspace folder");
					// Two clicks before the first panel exists still open one.
					await Promise.all([
						api.boards.open(folder, "#board"),
						api.boards.open(folder, "#board"),
					]);
					await wait("the board's ready read", "task_ready");
					// The editor's tab model reaches the extension host after the
					// panel does.
					await until("the board's tab", () =>
						boardTabs().length > 0 ? true : undefined,
					);
					assert.equal(boardTabs().length, 1, allTabs());
					await api.boards.open(folder, "#bridge");
					await wait(
						"the Bridge tab's repo graph read",
						"code_repo_dependencies",
					);
					assert.ok(relayed.some((r) => r.kind === "tools"));
					assert.deepEqual(
						relayed.filter((r) => r.error),
						[],
					);
				} finally {
					dispose();
				}
			},
		],
		[
			"a navigation sent while the board is hidden lands once it reloads",
			async (api, smoke) => {
				// Hiding a webview unloads its page; revealing it loads a new one,
				// which restores the last route (#bridge) unless the navigation is
				// held for it.
				const folder = vscode.workspace.workspaceFolders?.[0];
				assert.ok(folder, "no workspace folder");
				const [board] = boardTabs();
				assert.ok(board, `the board check left no panel: ${allTabs()}`);
				const doc = await vscode.workspace.openTextDocument(
					path.join(smoke.repo, "app", "svc.py"),
				);
				await vscode.window.showTextDocument(doc, {
					viewColumn: board.group.viewColumn,
					preview: false,
				});
				await until("the board to be hidden", () =>
					boardTabs()[0]?.isActive ? undefined : true,
				);
				const { relayed, wait, dispose } = watchRelay(api);
				try {
					await api.boards.open(folder, "#memory");
					await wait("the memory view's read", "memory_list");
					// A new page lists its tools first, so this is the reloaded one.
					assert.ok(
						relayed.some((r) => r.kind === "tools"),
						`the page did not reload: ${JSON.stringify(relayed)}`,
					);
					assert.deepEqual(
						relayed.filter((r) => r.error),
						[],
					);
				} finally {
					dispose();
				}
			},
		],
		[
			"the scope picker switches the tree",
			async (api, smoke) => {
				// After a pick the tree is read as cached: the pick itself has to
				// have reloaded it, or the previous scope's rows are still there.
				const readyLists = async (listed: string[], absent: string[]) => {
					const slugs = await sectionSlugs(api, "Ready", true);
					const scope = JSON.stringify(api.tree.scope);
					for (const slug of listed) {
						assert.ok(
							slugs.includes(slug),
							`${scope}: ${slug} not in ${slugs}`,
						);
					}
					for (const slug of absent) {
						assert.ok(!slugs.includes(slug), `${scope}: ${slug} in ${slugs}`);
					}
				};
				const { failTask, waveBase, unfiledTask, otherTask } = smoke;
				// The default: this repo only.
				api.tree.refresh();
				await readyLists([failTask, waveBase], [unfiledTask, otherTask]);

				const repoScope = (name: string) => (scope: object) =>
					"scope" in scope && scope.scope === name;

				await pickScope(api, 1, repoScope("repo+unfiled"));
				await readyLists([failTask, unfiledTask], [otherTask]);

				await pickScope(api, 2, repoScope("all"));
				await readyLists([failTask, unfiledTask, otherTask], []);

				await pickScope(
					api,
					3,
					(scope) => "project" in scope && scope.project === smoke.project,
				);
				await readyLists([waveBase], [failTask, unfiledTask, otherTask]);

				await pickScope(api, 0, repoScope("repo"));
			},
		],
		[
			"WITAN_LOG_LEVEL=info in witan.server.command brings the server's logging back",
			async (api, smoke) => {
				// Everything the default-level server wrote, from start through the
				// waves, board and scope checks, before it is replaced.
				await assertQuietLog(smoke);
				const settings = vscode.workspace.getConfiguration("witan");
				const command =
					settings.inspect<string[]>("server.command")?.globalValue;
				assert.ok(command);
				// Changing the setting restarts the server.
				await settings.update(
					"server.command",
					["env", "WITAN_LOG_LEVEL=info", ...command],
					vscode.ConfigurationTarget.Global,
				);
				try {
					await until("the server's message log", async () => {
						await api.request("witan.status", {}).catch(() => undefined);
						return witanLog(smoke).includes("Sending data") ? true : undefined;
					});
				} finally {
					await settings.update(
						"server.command",
						command,
						vscode.ConfigurationTarget.Global,
					);
					// That restarts the server again; let it come up before VS Code
					// shuts down, so no restart is left half done.
					await until("the restored server", () =>
						api.request("witan.status", {}).then(
							() => true,
							() => undefined,
						),
					);
				}
			},
		],
	];

export async function run(): Promise<void> {
	const smoke = JSON.parse(process.env.WITAN_SMOKE ?? "") as Smoke;
	const extension = vscode.extensions.getExtension<WitanApi>("mitol.witan");
	assert.ok(extension, "mitol.witan is not installed");
	const api = await extension.activate();
	const failures: string[] = [];
	for (const [name, check] of checks) {
		try {
			await check(api, smoke);
			console.log(`ok    ${name}`);
		} catch (err) {
			failures.push(name);
			console.log(
				`FAIL  ${name}\n      ${err instanceof Error ? err.stack : err}`,
			);
		}
	}
	if (failures.length > 0) {
		throw new Error(
			`${failures.length} smoke check(s) failed: ${failures.join("; ")}`,
		);
	}
}
