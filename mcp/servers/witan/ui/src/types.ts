/**
 * Result types for the bound read tools.
 *
 * ★ HAND-WRITTEN, AND THEY HAVE TO BE. Every bound tool is registered without
 * `output_schema=`, so fastmcp derives one from the return annotation and gets
 * `{"type": "object", "additionalProperties": true}` or a `result` wrapper
 * around an untyped array. There is nothing to generate from.
 *
 * They are kept honest from the other side instead: `fixtures/` holds real
 * results recorded from real tool calls (`just ui-fixtures`).
 * `all-fixtures.test.ts` runs every one of them through the unwrapper and then
 * through the guard below for its tool, and drops each field in turn to pin
 * that the guard notices; `fixtures.test.ts` asserts the specific shapes the
 * views lean on. A server change that renames a field fails the frontend suite
 * in the same PR that made it.
 *
 * Fields are optional where the server genuinely omits them, not defensively.
 * `lease_expired` is the clearest case: it is present only on an
 * `in_progress` row, because on any other status a lease is not a thing that
 * exists and `false` there would read as "claim still live".
 */

export type TaskStatus = "open" | "in_progress" | "blocked" | "closed";
export type TaskPriority = "p0" | "p1" | "p2" | "p3";
export type TaskType = "bug" | "feature" | "task" | "chore" | "epic";
export type TaskOutcome = "ready_for_review" | "needs_human" | "cannot_proceed";
export type WorkflowPhase =
	"discovery" | "spec" | "implementation" | "delivery";

/**
 * What every task-shaped result carries.
 *
 * Split out because the tools do NOT all return the same projection, and
 * pretending otherwise is a type that lies: `task_search` goes through a
 * narrower BM25 projection with no `created_at`, `closed_at`, `claimed_at` or
 * `blocked_by`, so typing its rows as `TaskRow` would have the Gantt read
 * `undefined` off a search result.
 */
export interface TaskCore {
	slug: string;
	title: string;
	repo: string | null;
	type: TaskType;
	status: TaskStatus;
	priority: TaskPriority;
	project_slug: string | null;
	parent_slug: string | null;
	assignee: string | null;
	external_uri: string | null;
	tags: string[] | null;
	updated_at: string;
	/** Present only on `in_progress` rows. See the module note. */
	lease_expired?: boolean;
}

/** A task as `task_list` and `task_ready` return it: the full list projection. */
export interface TaskRow extends TaskCore {
	blocked_by: string[] | null;
	created_at: string;
	closed_at: string | null;
	/** The CURRENT lease, which moves on every renewal. Not a work start. */
	claimed_at: string | null;
	/**
	 * When the task was first claimed, ever. Never cleared.
	 *
	 * Null on a task never claimed, and on any task last claimed before the
	 * field shipped — there is no backfill, so the timeline (spec §3.6) draws
	 * the work-time segment only where this exists rather than guessing it
	 * from `claimed_at`.
	 */
	first_claimed_at: string | null;
	/**
	 * How a fan-out worker's attempt ended. A task carrying one waits on a
	 * person, so `task_ready` leaves it out until it is requeued. Optional,
	 * with the detail fields below: the editor's webview reads through the
	 * language server, which can relay to a deployment older than the field.
	 */
	outcome?: TaskOutcome | null;
}

/** A `task_search` hit. Narrower, and it carries `description` instead. */
export interface TaskSearchRow extends TaskCore {
	description: string | null;
}

/**
 * A record's prompt-injection screening label (`witan/screen/label.py`). Only
 * single-record reads carry one: `task_get` and its comments, and `memory_get`.
 * `notice` is absent on a `clean` verdict, and `reason` appears only on a
 * `flagged` one.
 */
export interface Screening {
	verdict: "clean" | "flagged" | "unscreened";
	notice?: string;
	classifier?: string | null;
	reason?: string | null;
}

export interface TaskComment {
	slug: string;
	task_slug: string;
	body: string;
	author: string;
	created_at: string;
	screening: Screening;
}

export interface TaskChild {
	slug: string;
	title: string;
	status: TaskStatus;
}

export interface CodeBranchRef {
	slug: string;
	repo: string;
	branch: string;
	status: string | null;
	updated_at: string | null;
}

/** `task_get`: the row plus everything the node fields alone cannot express. */
export interface TaskDetail extends TaskRow {
	description: string | null;
	resolution: string | null;
	symbol_refs: string[] | null;
	author: string | null;
	/** `ExternalRef` slug of the issue or link the task is the work for. */
	tracker_ref: string | null;
	/** `ExternalRef` slugs of the pull requests that deliver it. */
	change_refs: string[] | null;
	/** The question, the reason, or a summary, by `outcome`. */
	outcome_detail?: string | null;
	outcome_branch?: string | null;
	outcome_commits?: string[] | null;
	/** Output of the acceptance check, for `ready_for_review`. */
	outcome_check?: string | null;
	outcome_set_by?: string | null;
	outcome_set_at?: string | null;
	comments: TaskComment[];
	/** Slugs of the tasks THIS one holds back: the inverse of `blocked_by`. */
	blocks: string[];
	children: TaskChild[];
	branches: CodeBranchRef[];
	screening: Screening;
}

/**
 * What both project projections carry.
 *
 * Split for the same reason as `TaskCore`: `workflow_project_list` returns a
 * narrower row than `workflow_project_get`, and the rollup's `project` has no
 * `github_issue`, so one interface over all three would declare fields some
 * results do not have.
 */
export interface WorkflowProjectCore {
	slug: string;
	title: string;
	phase: WorkflowPhase;
	status: string;
	repos: string[] | null;
	author: string | null;
	/** The autonomy envelope: actions the owner approved once, for this project. */
	preauthorized: string[] | null;
	/** The autonomy envelope: decisions kept for a human. */
	reserved_decisions: string[] | null;
	/**
	 * Who last set `preauthorized`, resolved server-side. The list is the
	 * owner's approval only when this equals `author`.
	 */
	preauthorized_set_by: string | null;
	reserved_decisions_set_by: string | null;
	/** The fan-out policy runners read; `null` (never set) means off. */
	fanout_enabled: boolean | null;
	/** Cap on runner-claimed tasks in flight; `null` reads as 1. */
	fanout_concurrency: number | null;
	/** Harnesses a runner may start; `null` allows any. */
	fanout_harnesses: string[] | null;
	/** Labels a runner must advertise to claim from the project. */
	fanout_labels: string[] | null;
	fanout_set_by: string | null;
}

/** A row from `workflow_project_list`. */
export interface WorkflowProjectSummary extends WorkflowProjectCore {
	blocked_by: string[] | null;
	github_issue: string | null;
	github_pr: string | null;
	tags: string[] | null;
	updated_at: string;
}

/**
 * The rollup's `project`, which is a twelve-field projection.
 *
 * NOT what `workflow_project_get` returns: that one carries more fields
 * (see `WorkflowProjectDetail`). Sharing one interface between them made the
 * detail view unable to reach `description`, `blocked_by` or `blocks`, and
 * widening it instead would have promised the rollup fields it does not send.
 */
export interface WorkflowProject extends WorkflowProjectCore {
	github_pr: string | null;
	updated_at: string;
}

/** What `workflow_project_get` returns: the whole node. */
export interface WorkflowProjectDetail extends WorkflowProject {
	description: string | null;
	blocked_by: string[] | null;
	/** Slugs of the projects THIS one holds back. Always present. */
	blocks: string[];
	/** `blocked_by` resolved, in its order. Always present, possibly empty. */
	blockers: ProjectBlocker[];
	github_issue: string | null;
	/** `ExternalRef` slug of the issue or link the project is the work for. */
	tracker_ref: string | null;
	tags: string[] | null;
	created_at: string;
	completed_at: string | null;
}

/** One project that has to complete before another can begin. */
export interface ProjectBlocker {
	slug: string;
	title: string;
	status: string;
	phase: WorkflowPhase;
}

export interface WorkflowSession {
	slug: string;
	project_slug: string | null;
	session_id?: string;
	phase: WorkflowPhase;
	summary: string | null;
	started_at: string;
	ended_at: string | null;
	superseded_by: string | null;
	tools_used?: string[] | null;
	files_changed?: string[] | null;
	/** Fan-out fields, set when a `witan runner` launched the session for a task. */
	task_slug?: string | null;
	runner?: string | null;
	harness?: string | null;
	mode?: "oneshot" | "resume" | "live" | null;
	harness_session_ref?: string | null;
	host?: string | null;
	cwd?: string | null;
	state?: "starting" | "running" | "exited" | "crashed" | "cancelled" | null;
	event_log?: string | null;
	attach_endpoint?: string | null;
}

/** One row of `workflow_project_status.ready_tasks`: a narrower projection. */
export interface ReadyTaskRow {
	slug: string;
	title: string;
	priority: TaskPriority;
	status: TaskStatus;
	assignee: string | null;
	lease_expired?: boolean;
}

/**
 * `workflow_project_status.last_session`: a condensed session
 * (`_latest_session_summary`), not a `WorkflowSession`. No `started_at`, and
 * `open` is derived from `ended_at` on the server.
 */
export interface LastSession {
	slug: string;
	phase: WorkflowPhase;
	summary: string | null;
	ended_at: string | null;
	open: boolean;
}

export interface ProjectStatus {
	project: WorkflowProject;
	ready_tasks: ReadyTaskRow[];
	/** True when `ready_tasks` was capped and `counts.ready` is larger. */
	ready_truncated: boolean;
	/** `null` on a project with no sessions yet. */
	last_session: LastSession | null;
	blockers: string[];
	counts: { ready: number; open_tasks: number };
}

// The server's own union (server.py: `MemoryKind`). Transcribed exactly,
// because a view that switches on this to pick a filter chip or an icon
// silently drops every kind the type does not name.
export type MemoryKind =
	"pattern" | "project_fact" | "lesson" | "agent_context";

export interface Memory {
	slug: string;
	kind: MemoryKind;
	title: string;
	content?: string;
	repo: string | null;
	tags?: string[] | null;
	author?: string | null;
	confidence?: number | null;
	category?: string | null;
	severity?: string | null;
	language?: string | null;
	symbol_refs?: string[] | null;
	created_at: string;
	updated_at?: string;
	/** Present only on `memory_get(include_topics=True)`. */
	topics?: MemoryTopic[];
	/** Present only on `memory_get`. */
	screening?: Screening;
}

/** A Topic a memory is tagged with, and the link that tags it. */
export interface MemoryTopic {
	slug: string;
	name: string;
	kind: string;
	edge: EdgeMeta;
}

/** A pair of memories that contradict each other, as `recall` reports them. */
export interface Contradiction {
	a: string;
	b: string;
}

export interface RecallResult {
	memories: Memory[];
	seeds: unknown;
	contradictions: Contradiction[];
	/** Present when the call passed `memory`: that memory's links and code. */
	memory?: MemoryNeighbors;
	/** Present when the call passed `topic`; `null` when no such Topic. */
	topic?: Topic | null;
}

/** One side of a `memory_contradictions` pair: a projection, not a `Memory`. */
export interface ContradictionEndpoint {
	slug: string;
	title: string;
	kind: MemoryKind;
	repo: string | null;
	author: string;
	updated_at: string;
	/** The claim itself, so the inbox needs no read per side. */
	content: string;
	/** The memory's own score, usually unset. Not the link's confidence. */
	confidence: number | null;
}

/**
 * The link itself. Every field is `null` on an edge written before edge
 * properties existed, and nothing backfills them.
 */
export interface EdgeMeta {
	confidence: "asserted" | "inferred" | null;
	role: string | null;
	author: string | null;
	created_at: string | null;
}

/** One unordered pair; `a` is the side the surviving link was made from. */
export interface MemoryContradiction {
	a: ContradictionEndpoint;
	b: ContradictionEndpoint;
	edge: EdgeMeta;
}

/**
 * The groups `recall(memory=...)` returns, in the order the detail panel shows
 * them. `superseded_by` is the inbound side of `supersedes`, not a link kind
 * of its own.
 */
export const NEIGHBOR_KINDS = [
	"superseded_by",
	"supersedes",
	"refines",
	"applies_to",
	"related_to",
	"contradicts",
] as const;

export type NeighborKind = (typeof NEIGHBOR_KINDS)[number];

/** One linked memory: a projection of the other end, plus the link. */
export interface MemoryNeighbor {
	slug: string;
	kind: MemoryKind;
	title: string;
	repo: string | null;
	created_at: string;
	edge: EdgeMeta;
}

/** One of a memory's `symbol_refs`, with its definition when witan-code has one. */
export interface MemorySymbol {
	symbol_ref: string;
	definition?: unknown;
}

/** `recall(memory=...)`'s `memory` section. */
export interface MemoryNeighbors {
	slug: string;
	/** Every kind is present, each possibly empty. */
	neighbors: Partial<Record<NeighborKind, MemoryNeighbor[]>>;
	symbols: MemorySymbol[];
}

/**
 * One `symbol_refs` entry checked against the code graph. `missing` means its
 * repo is indexed and the symbol is not; `unknown` means it could not be
 * checked (an unindexed repo, no witan-code, a malformed id), which is not
 * evidence the code is gone.
 */
export interface ResolvedSymbolRef {
	symbol_ref: string;
	status: "live" | "missing" | "unknown";
	/** Why an `unknown` ref could not be checked. */
	reason?: string;
	/** On a `missing` ref: same-named indexed symbols, the likely move targets. */
	candidates?: string[];
}

/** A memory with at least one ref that is not live. */
export interface StaleMemory {
	slug: string;
	kind: MemoryKind;
	title: string;
	repo: string | null;
	/** `stale` when any ref is missing, else `unknown`. */
	status: "stale" | "unknown";
	refs: ResolvedSymbolRef[];
}

/** `memory_stale_refs`: only memories with a ref that is not live are listed. */
export interface StaleRefsReport {
	/** The repo checked, `null` for every repo. */
	repo: string | null;
	/** How many memories carry refs at all. */
	checked: number;
	counts: Record<ResolvedSymbolRef["status"], number>;
	memories: StaleMemory[];
}

export interface Topic {
	slug: string;
	name: string;
	kind: string;
	created_at: string;
}

/** A topic and the memories tagged to it, read through `recall(topic=...)`. */
export interface TopicResult {
	topic: Topic;
	memories: Memory[];
}

// ── Code graph (witan-code, optional) ───────────────────────────────

/** A cross-repo contract kind, as witan-code's bridge store has them. */
export type ContractKind = "env_var" | "endpoint" | "package" | "service";

/** One contract behind a repo-to-repo edge. */
export interface DepContract {
	kind: ContractKind;
	/**
	 * The contract's `key_norm`, except on a `service` edge, where it is the
	 * deployed repo's short name (`org/repo`) rather than `repo:<uri>`.
	 */
	key: string;
	/** Endpoint-consumer trust, 0.5 to 1. The server drops anything lower. */
	confidence: number;
	/**
	 * A stoplisted key (DEBUG, PORT, ...). Optional because a witan-code
	 * older than the field does not send it, and the page cannot require a
	 * version of a package it only finds mounted.
	 */
	generic?: boolean;
}

/** "`consumer` depends on `provider`" through `contracts`. */
export interface DepEdge {
	consumer: string;
	provider: string;
	weight: number;
	kinds: Record<string, number>;
	contracts: DepContract[];
}

/** `code_repo_dependencies`: every indexed repo, and the edges between them. */
export interface RepoDependencies {
	repos: string[];
	edges: DepEdge[];
}

/** An `InterfaceBinding` row from `code_interface_providers`/`_consumers`. */
export interface InterfaceBinding {
	slug: string;
	kind: ContractKind;
	/** As written in the source, e.g. `GET /api/v1/courses/42`. */
	key: string;
	key_norm: string;
	role: "provider" | "consumer" | "shared";
	repo: string;
	file: string;
	symbol_id: string | null;
	line: number | null;
	language: string | null;
	framework: string | null;
	/** `"1"` for a stoplisted key, else null: the store's own spelling. */
	generic: string | null;
	/** The Stage-2 canonical symbol, `{scheme}:{manager}:{package}:{version}:{descriptor}`. */
	symbol: string | null;
	/**
	 * Endpoint-consumer trust, 0 to 1; null reads as 1. Optional: a witan-code
	 * older than the field does not return it.
	 */
	confidence?: number | null;
}

// ── Runtime guards ─────────────────────────────────────────────────
//
// EXHAUSTIVE OVER THE FIELDS EACH TYPE DECLARES, not only over the ones that
// discriminate one projection from another. The narrower version of this
// missed exactly what the fixtures exist to catch: `isWorkflowProjectDetail`
// checked three of the thirteen fields it declares, so renaming `github_pr`,
// `author`, `blocked_by`, `github_issue`, `tags`, `updated_at` or
// `completed_at` server-side left the hand-written type stale and the whole
// suite green.
//
// Each guard below is a field table instead: every required field must be
// present AND the right type, and every optional field that IS present must be
// the right type. An absent optional is fine, since that is what makes it
// optional; a `lease_expired: "yes"` is not.
//
// The closed unions (`TaskStatus`, `TaskPriority`, `TaskType`,
// `WorkflowPhase`, `MemoryKind`) are checked for membership rather than for
// `typeof === "string"`. They transcribe the server's own unions, and a view
// switching on one silently drops any value the type does not name, so a
// server that adds a status SHOULD fail here.

type Check = (value: unknown) => boolean;

function isRecord(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

const str: Check = (v) => typeof v === "string";
const num: Check = (v) => typeof v === "number";
const bool: Check = (v) => typeof v === "boolean";
/** A field declared `unknown`: the KEY has to be there, the value is free. */
const anything: Check = () => true;
const nullable =
	(check: Check): Check =>
	(v) =>
		v === null || check(v);
const arrayOf =
	(check: Check): Check =>
	(v) =>
		Array.isArray(v) && v.every(check);
const oneOf =
	(...allowed: readonly string[]): Check =>
	(v) =>
		typeof v === "string" && allowed.includes(v);

const strList = nullable(arrayOf(str));

const taskStatus = oneOf("open", "in_progress", "blocked", "closed");
const taskPriority = oneOf("p0", "p1", "p2", "p3");
const taskType = oneOf("bug", "feature", "task", "chore", "epic");
const taskOutcome = oneOf("ready_for_review", "needs_human", "cannot_proceed");
const workflowPhase = oneOf("discovery", "spec", "implementation", "delivery");
const memoryKind = oneOf("pattern", "project_fact", "lesson", "agent_context");

/**
 * Every required field present and well-typed; every present optional one
 * well-typed.
 *
 * `undefined` counts as absent even when the key exists: `JSON.parse` never
 * produces it, but a hand-built object in a test does.
 */
function matches(
	value: unknown,
	required: Record<string, Check>,
	optional: Record<string, Check> = {},
): boolean {
	if (!isRecord(value)) {
		return false;
	}
	for (const [key, check] of Object.entries(required)) {
		if (!(key in value) || !check(value[key])) {
			return false;
		}
	}
	for (const [key, check] of Object.entries(optional)) {
		if (key in value && value[key] !== undefined && !check(value[key])) {
			return false;
		}
	}
	return true;
}

// The tables mirror the interfaces above, and `extends` becomes a spread, so a
// field added to a base type reaches every guard built on it.

const TASK_CORE: Record<string, Check> = {
	slug: str,
	title: str,
	repo: nullable(str),
	type: taskType,
	status: taskStatus,
	priority: taskPriority,
	project_slug: nullable(str),
	parent_slug: nullable(str),
	assignee: nullable(str),
	external_uri: nullable(str),
	tags: strList,
	updated_at: str,
};
const TASK_CORE_OPTIONAL: Record<string, Check> = { lease_expired: bool };

const TASK_ROW: Record<string, Check> = {
	...TASK_CORE,
	blocked_by: strList,
	created_at: str,
	closed_at: nullable(str),
	claimed_at: nullable(str),
	first_claimed_at: nullable(str),
};
const TASK_ROW_OPTIONAL: Record<string, Check> = {
	...TASK_CORE_OPTIONAL,
	outcome: nullable(taskOutcome),
};

const WORKFLOW_PROJECT_CORE: Record<string, Check> = {
	slug: str,
	title: str,
	phase: workflowPhase,
	status: str,
	repos: strList,
	author: nullable(str),
	preauthorized: strList,
	reserved_decisions: strList,
	preauthorized_set_by: nullable(str),
	reserved_decisions_set_by: nullable(str),
	fanout_enabled: nullable(bool),
	fanout_concurrency: nullable(num),
	fanout_harnesses: strList,
	fanout_labels: strList,
	fanout_set_by: nullable(str),
};

const WORKFLOW_PROJECT: Record<string, Check> = {
	...WORKFLOW_PROJECT_CORE,
	github_pr: nullable(str),
	updated_at: str,
};

export function isTaskCore(value: unknown): value is TaskCore {
	return matches(value, TASK_CORE, TASK_CORE_OPTIONAL);
}

export function isScreening(value: unknown): value is Screening {
	return matches(
		value,
		{ verdict: oneOf("clean", "flagged", "unscreened") },
		{ notice: str, classifier: nullable(str), reason: nullable(str) },
	);
}

export function isTaskComment(value: unknown): value is TaskComment {
	return matches(value, {
		slug: str,
		task_slug: str,
		body: str,
		author: str,
		created_at: str,
		screening: isScreening,
	});
}

export function isTaskChild(value: unknown): value is TaskChild {
	return matches(value, { slug: str, title: str, status: taskStatus });
}

export function isCodeBranchRef(value: unknown): value is CodeBranchRef {
	return matches(value, {
		slug: str,
		repo: str,
		branch: str,
		status: nullable(str),
		updated_at: nullable(str),
	});
}

export function isTaskRow(value: unknown): value is TaskRow {
	// The read-gap fields (`created_at`, `closed_at`, `claimed_at`,
	// `blocked_by`) are what the board and the Gantt read, and only the LIST
	// projection carries them. A `task_search` hit correctly fails this and is
	// a `TaskSearchRow`.
	return matches(value, TASK_ROW, TASK_ROW_OPTIONAL);
}

export function isTaskDetail(value: unknown): value is TaskDetail {
	return matches(
		value,
		{
			...TASK_ROW,
			description: nullable(str),
			resolution: nullable(str),
			symbol_refs: strList,
			tracker_ref: nullable(str),
			change_refs: strList,
			author: nullable(str),
			comments: arrayOf(isTaskComment),
			blocks: arrayOf(str),
			children: arrayOf(isTaskChild),
			branches: arrayOf(isCodeBranchRef),
			screening: isScreening,
		},
		{
			...TASK_ROW_OPTIONAL,
			outcome_detail: nullable(str),
			outcome_branch: nullable(str),
			outcome_commits: strList,
			outcome_check: nullable(str),
			outcome_set_by: nullable(str),
			outcome_set_at: nullable(str),
		},
	);
}

export function isTaskSearchRow(value: unknown): value is TaskSearchRow {
	return matches(
		value,
		{ ...TASK_CORE, description: nullable(str) },
		TASK_CORE_OPTIONAL,
	);
}

export function isReadyTaskRow(value: unknown): value is ReadyTaskRow {
	return matches(
		value,
		{
			slug: str,
			title: str,
			priority: taskPriority,
			status: taskStatus,
			assignee: nullable(str),
		},
		{ lease_expired: bool },
	);
}

export function isWorkflowProjectCore(
	value: unknown,
): value is WorkflowProjectCore {
	return matches(value, WORKFLOW_PROJECT_CORE);
}

/** The rollup's `project`: twelve fields, NOT what `workflow_project_get` sends. */
export function isWorkflowProject(value: unknown): value is WorkflowProject {
	return matches(value, WORKFLOW_PROJECT);
}

export function isWorkflowProjectSummary(
	value: unknown,
): value is WorkflowProjectSummary {
	return matches(value, {
		...WORKFLOW_PROJECT_CORE,
		blocked_by: strList,
		github_issue: nullable(str),
		github_pr: nullable(str),
		tags: strList,
		updated_at: str,
	});
}

export function isWorkflowProjectDetail(
	value: unknown,
): value is WorkflowProjectDetail {
	return matches(value, {
		...WORKFLOW_PROJECT,
		description: nullable(str),
		blocked_by: strList,
		blocks: arrayOf(str),
		blockers: arrayOf((v) =>
			matches(v, { slug: str, title: str, status: str, phase: workflowPhase }),
		),
		github_issue: nullable(str),
		tracker_ref: nullable(str),
		tags: strList,
		created_at: str,
		completed_at: nullable(str),
	});
}

export function isWorkflowSession(value: unknown): value is WorkflowSession {
	return matches(
		value,
		{
			slug: str,
			project_slug: nullable(str),
			phase: workflowPhase,
			summary: nullable(str),
			started_at: str,
			ended_at: nullable(str),
			superseded_by: nullable(str),
		},
		{
			session_id: str,
			tools_used: strList,
			files_changed: strList,
			task_slug: nullable(str),
			runner: nullable(str),
			harness: nullable(str),
			mode: nullable(oneOf("oneshot", "resume", "live")),
			harness_session_ref: nullable(str),
			host: nullable(str),
			cwd: nullable(str),
			state: nullable(
				oneOf("starting", "running", "exited", "crashed", "cancelled"),
			),
			event_log: nullable(str),
			attach_endpoint: nullable(str),
		},
	);
}

export function isProjectStatus(value: unknown): value is ProjectStatus {
	return matches(value, {
		project: isWorkflowProject,
		ready_tasks: arrayOf(isReadyTaskRow),
		ready_truncated: bool,
		last_session: nullable((v) =>
			matches(v, {
				slug: str,
				phase: workflowPhase,
				summary: nullable(str),
				ended_at: nullable(str),
				open: bool,
			}),
		),
		blockers: arrayOf(str),
		counts: (v) => matches(v, { ready: num, open_tasks: num }),
	});
}

function isMemoryTopic(value: unknown): value is MemoryTopic {
	return matches(value, { slug: str, name: str, kind: str, edge: isEdgeMeta });
}

export function isMemory(value: unknown): value is Memory {
	return matches(
		value,
		{
			slug: str,
			kind: memoryKind,
			title: str,
			repo: nullable(str),
			created_at: str,
		},
		{
			content: str,
			tags: strList,
			author: nullable(str),
			confidence: nullable(num),
			category: nullable(str),
			severity: nullable(str),
			language: nullable(str),
			symbol_refs: strList,
			updated_at: str,
			topics: arrayOf(isMemoryTopic),
			screening: isScreening,
		},
	);
}

export function isContradiction(value: unknown): value is Contradiction {
	return matches(value, { a: str, b: str });
}

export function isRecallResult(value: unknown): value is RecallResult {
	return matches(
		value,
		{
			memories: arrayOf(isMemory),
			seeds: anything,
			contradictions: arrayOf(isContradiction),
		},
		{ memory: isMemoryNeighbors, topic: nullable(isTopic) },
	);
}

function isContradictionEndpoint(
	value: unknown,
): value is ContradictionEndpoint {
	return matches(value, {
		slug: str,
		title: str,
		kind: memoryKind,
		repo: nullable(str),
		author: str,
		updated_at: str,
		content: str,
		confidence: nullable(num),
	});
}

export function isEdgeMeta(value: unknown): value is EdgeMeta {
	return matches(value, {
		confidence: nullable(oneOf("asserted", "inferred")),
		role: nullable(str),
		author: nullable(str),
		created_at: nullable(str),
	});
}

export function isMemoryContradiction(
	value: unknown,
): value is MemoryContradiction {
	return matches(value, {
		a: isContradictionEndpoint,
		b: isContradictionEndpoint,
		edge: isEdgeMeta,
	});
}

function isResolvedSymbolRef(value: unknown): value is ResolvedSymbolRef {
	return matches(
		value,
		{ symbol_ref: str, status: oneOf("live", "missing", "unknown") },
		{ reason: str, candidates: arrayOf(str) },
	);
}

function isStaleMemory(value: unknown): value is StaleMemory {
	return matches(value, {
		slug: str,
		kind: memoryKind,
		title: str,
		repo: nullable(str),
		status: oneOf("stale", "unknown"),
		refs: arrayOf(isResolvedSymbolRef),
	});
}

export function isStaleRefsReport(value: unknown): value is StaleRefsReport {
	return matches(value, {
		repo: nullable(str),
		checked: num,
		counts: (v) => matches(v, { live: num, missing: num, unknown: num }),
		memories: arrayOf(isStaleMemory),
	});
}

function isMemoryNeighbor(value: unknown): value is MemoryNeighbor {
	return matches(value, {
		slug: str,
		kind: memoryKind,
		title: str,
		repo: nullable(str),
		created_at: str,
		edge: isEdgeMeta,
	});
}

const neighborKind = oneOf(...NEIGHBOR_KINDS);

export function isMemoryNeighbors(value: unknown): value is MemoryNeighbors {
	// The group keys are checked for membership like the other closed unions:
	// a group the panel does not name is a group it silently never draws.
	return matches(value, {
		slug: str,
		neighbors: (v) =>
			isRecord(v) &&
			Object.entries(v).every(
				([kind, rows]) => neighborKind(kind) && arrayOf(isMemoryNeighbor)(rows),
			),
		symbols: arrayOf((v) =>
			matches(v, { symbol_ref: str }, { definition: anything }),
		),
	});
}

function isTopic(value: unknown): value is Topic {
	return matches(value, { slug: str, name: str, kind: str, created_at: str });
}

const contractKind = oneOf("env_var", "endpoint", "package", "service");

function isDepContract(value: unknown): value is DepContract {
	return matches(
		value,
		{ kind: contractKind, key: str, confidence: num },
		{ generic: bool },
	);
}

function isDepEdge(value: unknown): value is DepEdge {
	return matches(value, {
		consumer: str,
		provider: str,
		weight: num,
		kinds: (v) => isRecord(v) && Object.values(v).every(num),
		contracts: arrayOf(isDepContract),
	});
}

export function isRepoDependencies(value: unknown): value is RepoDependencies {
	return matches(value, { repos: arrayOf(str), edges: arrayOf(isDepEdge) });
}

export function isInterfaceBinding(value: unknown): value is InterfaceBinding {
	return matches(
		value,
		{
			slug: str,
			kind: contractKind,
			key: str,
			key_norm: str,
			role: oneOf("provider", "consumer", "shared"),
			repo: str,
			file: str,
			symbol_id: nullable(str),
			line: nullable(num),
			language: nullable(str),
			framework: nullable(str),
			generic: nullable(str),
			symbol: nullable(str),
		},
		{ confidence: nullable(num) },
	);
}
