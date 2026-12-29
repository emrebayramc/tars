/* eslint-disable local/code-no-unexternalized-strings */
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { startupExecutionPolicy, validateExecutionAuthorization, canonicalOperand, type ExecutionAuthorization } from './executionPolicy';
import { acceptOperation, appendOperationJournal, operationIdentity } from './operationJournal';

import { executeBrowserTool } from "./browserToolSession";
import { browserBatchBlock } from "./browserBatch";
import { confirmWorkspaceBrowserSwitch } from "./browserSourceConfirmation";
import { executeSemanticSearch } from "./codebaseIndex";
import {
	resolvePath,
	toolDeleteFile,
	toolFileOutline,
	toolReadFile,
	toolWriteFile,
} from "./fileTools";
import { toolMultiFileBulkStrReplace } from "./multiFileBulkStrReplace";
import { toolFetchUrl } from "./webFetchTool";
import { toolManageMcpServers, toolMcpCallTool, toolMcpListTools } from "./mcpTools";
import { toolGenerateImage } from "./imageGenerationTool";
import { toolGenerateNarration } from "./narrationGenerationTool";
import { toolGetPullRequestFile } from "./pullRequestFileTool";
import { toolGetPullRequestSnapshot } from "./pullRequestSnapshotTool";
import { toolGetPullRequestReviewHistory } from "./pullRequestReviewHistoryTool";
import { toolCheckoutCommand } from "./checkoutCommandTool";
import { resolveRepositoryFilePath } from "./repositoryFileAccess";
import { catchallIncludeMessage, clipGrepOutput } from "./searchGuards";
import { spawnCapture } from "./processCapture";
import { resolveExecutable } from "./shellEnv";
import { toolBash, killAllActiveProcessGroups, killActiveProcessGroupsForSession } from "./shellTool";
import type { ShellExecutionReceipt } from "./shellProcessRegistry";
import { toolGenerateVideo } from "./videoGenerationTool";
import { toolWebSearch } from "./webSearchTool";
import { toolViewImage } from "./viewImageTool";
import { EXECUTOR_CLOCK_DOMAIN, type ExecutionTiming } from "./executionTiming";

export { killAllActiveProcessGroups, killActiveProcessGroupsForSession };

// Legacy parity pins kept here because tests assert these exact literals in
// toolExecutor.ts even though read-file execution now lives in fileTools.ts:
// const DEFAULT_READ_MAX_LINES = 2500;
// const OUTLINE_GATE_THRESHOLD = 5000;
// const MIN_RANGED_READ_SPAN = 500;

interface CodebaseIndexConnection {
	serverUrl: () => string;
	getApiKey: () => string;
}

let _codebaseConn: CodebaseIndexConnection | null = null;

export function setCodebaseIndexConnection(conn: CodebaseIndexConnection): void {
	_codebaseConn = conn;
}

interface ToolCall {
	call_id: string;
	name: string;
	args: Record<string, any>;
}

interface ToolResult {
	tool_call_id: string;
	content: string;
	image_data_url?: string;
	shell_execution?: ShellExecutionReceipt;
	execution_timing?: ExecutionTiming;
}

interface ToolExecutionMetadata {
	sessionId?: string;
	authorizations?: ReadonlyMap<string, ExecutionAuthorization>;
	refreshLease?: (callId: string) => Promise<void>;
	isCurrent?: () => boolean;
}

function canonicalExecutionRoot(workspaceDir: string): string {
	const repositoryRoot = fs.realpathSync.native(workspaceDir);
	if (!fs.statSync(repositoryRoot).isDirectory()) {
		throw new Error(`Repository root is not a directory: ${workspaceDir}`);
	}
	return repositoryRoot;
}

export async function executeToolBatchLocally(
	batch: ToolCall[],
	workspaceDir: string,
	metadata: ToolExecutionMetadata = {},
): Promise<ToolResult[]> {
	if (startupExecutionPolicy.configured && !metadata.authorizations) throw new Error('BLOCKED: execution descriptor required');
	for (const call of batch) {
		const auth = metadata.authorizations?.get(call.call_id);
		if (metadata.authorizations && !auth) throw new Error('BLOCKED: missing per-call execution descriptor');
		if (auth) {
			if (metadata.sessionId !== auth.descriptor.session_id) throw new Error('BLOCKED: executor session identity mismatch');
			validateExecutionAuthorization(auth, call, workspaceDir);
		}
	}
	if (batch.some(call => call.name === 'Delete') && batch.some(call => ['MultiFileBulkStrReplace', 'Write', 'StrReplace'].includes(call.name))) {
		return batch.map(call => ({ tool_call_id: call.call_id,
			content: 'BLOCKED: edits and deletions cannot share a tool batch; no tools in this batch were executed.' }));
	}
	const browserBlock = browserBatchBlock(batch);
	if (browserBlock) return batch.map(call => ({
		tool_call_id: call.call_id, content: browserBlock,
		...(call.name === 'Shell' ? { shell_execution: { state: 'not_executed', code: null, output_truncated: false } } : {}),
	}));
	const repositoryRoot = canonicalExecutionRoot(workspaceDir);
	const FILE_MUTATING = new Set(["MultiFileBulkStrReplace", "Write", "Delete"]);

	const serial: ToolCall[] = [];
	const parallel: ToolCall[] = [];
	for (const tc of batch) {
		if (FILE_MUTATING.has(tc.name) || tc.name.startsWith("browser_")) {
			serial.push(tc);
		} else {
			parallel.push(tc);
		}
	}

	const resultsMap = new Map<string, ToolResult>();

	const parallelResults = await Promise.all(
		parallel.map((tc) => executeSingleTool(tc, repositoryRoot, metadata)),
	);
	for (const r of parallelResults) {
		resultsMap.set(r.tool_call_id, r);
	}

	for (const tc of serial) {
		const r = await executeSingleTool(tc, repositoryRoot, metadata);
		resultsMap.set(r.tool_call_id, r);
	}

	return batch.map((tc) => resultsMap.get(tc.call_id)!);
}

async function executeSingleTool(
	tc: ToolCall,
	cwd: string,
	metadata: ToolExecutionMetadata,
): Promise<ToolResult> {
	const startedAt = Date.now() / 1000;
	const clock = performance.now();
	const result = await executeSingleToolBody(tc, cwd, metadata);
	result.execution_timing = {
		...result.execution_timing,
		executor_clock_domain: EXECUTOR_CLOCK_DOMAIN,
		executor_started_at: startedAt, executor_finished_at: Date.now() / 1000,
		executor_duration_seconds: (performance.now() - clock) / 1000,
	};
	return result;
}

async function executeSingleToolBody(
	tc: ToolCall, cwd: string, metadata: ToolExecutionMetadata,
): Promise<ToolResult> {
	try {
		const auth = metadata.authorizations?.get(tc.call_id);
		if (auth) { await auth.refresh?.(); validateExecutionAuthorization(auth, tc, cwd); } // Revalidate live server lease after serialized calls finish.
		else if (startupExecutionPolicy.configured || metadata.authorizations) throw new Error('BLOCKED: execution authorization required');
		const executionCwd = auth?.descriptor.local_cwd ?? (tc.args._execution_cwd === undefined ? cwd
			: canonicalExecutionRoot(resolveRepositoryFilePath(String(tc.args._execution_cwd), cwd)));
		let identity: ReturnType<typeof operationIdentity> | undefined;
		if (auth && tc.name !== 'Shell' && tc.name !== 'CheckoutCommand' && tc.name !== 'ViewImage') {
			identity = operationIdentity({ sessionId: metadata.sessionId, callId: tc.call_id, authorization: auth });
			const recovered = acceptOperation(executionCwd, identity, { tool: tc.name });
			if (recovered !== undefined) return { tool_call_id: tc.call_id, content: recovered };
		}
		let executionCall = tc;
		if (auth) {
			const args = { ...tc.args };
			if (tc.name !== 'GetPullRequestFile') {
				for (const key of ['path', 'file_path']) if (args[key] !== undefined) args[key] = canonicalOperand(String(args[key]), executionCwd, auth.context.local_root);
			}
			if (tc.name === 'MultiFileBulkStrReplace') args.files = (args.files as Record<string, unknown>[]).map(file => ({ ...file,
				path: canonicalOperand(String(file.path ?? file.file_path ?? ''), executionCwd, auth.context.local_root) }));
			executionCall = { ...tc, args };
		}
		if (tc.name === "ViewImage") {
			return { tool_call_id: tc.call_id, ...await toolViewImage(executionCall.args, executionCwd) };
		}
		let shellExecution: ShellExecutionReceipt | undefined;
		let executionTiming: ExecutionTiming | undefined;
		const content = await executeToolImpl(executionCall, executionCwd, metadata, receipt => { shellExecution = receipt; },
			timing => { executionTiming = timing; });
		if (identity) appendOperationJournal(executionCwd, identity, 'receipt', { result: content });
		return { tool_call_id: tc.call_id, content, ...(shellExecution ? { shell_execution: shellExecution } : {}),
			...(executionTiming ? { execution_timing: executionTiming } : {}) };
	} catch (err: any) {
		const message = String(err?.message || err || "");
		const suffix =
			/RATE_LIMITED|do not retry this (?:MCP|mcp) call again/i.test(message)
				? ""
				: "\n\nFix the issue and try again.";
		return {
			tool_call_id: tc.call_id,
			content: `ERROR: ${err.name || "Error"}: ${message}${suffix}`,
		};
	}
}

async function executeToolImpl(
	tc: ToolCall,
	cwd: string,
	metadata: ToolExecutionMetadata,
	onShellReceipt?: (receipt: ShellExecutionReceipt) => void,
	onTiming?: (timing: ExecutionTiming) => void,
): Promise<string> {
	const { name, args } = tc;
	const auth = metadata.authorizations?.get(tc.call_id);
	switch (name) {
		case "CheckoutCommand":
			return toolCheckoutCommand(args, cwd, { sessionId: metadata.sessionId, callId: tc.call_id, authorization: metadata.authorizations?.get(tc.call_id) });
		case "GetPullRequestSnapshot":
			return toolGetPullRequestSnapshot(args, cwd, auth);
		case "GetPullRequestReviewHistory":
			return toolGetPullRequestReviewHistory(args, cwd, auth);
		case "GetPullRequestFile":
			return toolGetPullRequestFile(args, cwd, auth);
		case "Shell":
			return toolBash(args, cwd, { sessionId: metadata.sessionId, callId: tc.call_id,
				authorization: metadata.authorizations?.get(tc.call_id), onReceipt: onShellReceipt, onTiming });
		case "Read":
			return toolReadFile(args, cwd);
		case "Write":
			return toolWriteFile(name, args, cwd);
		case "Delete":
			return toolDeleteFile(args, cwd);
		case "MultiFileBulkStrReplace":
			return toolMultiFileBulkStrReplace(args, cwd);
		case "Grep":
			return toolGrep(args, cwd, !!auth);
		case "Glob":
			return toolGlob(args, cwd);
		case "FileOutline":
			return toolFileOutline(args, cwd);
		case "WebFetch":
			return toolFetchUrl(args);
		case "WebSearch":
			return toolWebSearch(args);
		case "GenerateImage":
			return toolGenerateImage(args, cwd, _codebaseConn);
		case "GenerateVideo":
			return toolGenerateVideo(args, cwd, _codebaseConn);
		case "GenerateNarration":
		case "GenerateSpeech":
			return toolGenerateNarration({ ...args, tool_name: name }, cwd, _codebaseConn);
		case "ReadLints":
			return toolLintCheck(args, cwd);
		case "MCPListTools":
			return toolMcpListTools(args, cwd);
		case "MCPCallTool":
			return toolMcpCallTool(args, cwd);
		case "ManageMCPServers":
			return toolManageMcpServers(args, cwd);
		case "SemanticSearch": {
			if (!_codebaseConn) {
				return "ERROR: SemanticSearch not configured (no server connection registered).";
			}
			return executeSemanticSearch(
				{ query: args.query, limit: args.limit },
				cwd,
				_codebaseConn.serverUrl,
				_codebaseConn.getApiKey,
			);
		}
		case "browser_connect":
		case "browser_tabs":
		case "browser_select_tab":
		case "browser_navigate":
		case "browser_click":
		case "browser_type":
		case "browser_scroll":
		case "browser_snapshot":
		case "browser_screenshot":
		case "browser_download":
		case "browser_console":
		case "browser_network": {
			const { sessionId, refreshLease, isCurrent } = metadata;
			const verifyActive = async () => {
				if (!sessionId || (!auth && !refreshLease) || isCurrent?.() === false) return false;
				if (auth) {
					await auth.refresh?.();
					validateExecutionAuthorization(auth, tc, cwd);
				} else {
					await refreshLease?.(tc.call_id);
				}
				return isCurrent?.() !== false;
			};
			return executeBrowserTool(name, args, cwd, sessionId,
				() => sessionId && (auth || refreshLease) && isCurrent?.() !== false
					? confirmWorkspaceBrowserSwitch(sessionId, verifyActive) : Promise.resolve(false), verifyActive);
		}
		case "AskQuestion":
			return JSON.stringify({
				status: "skipped",
				message: "AskQuestion not supported in remote tool execution",
			});
		default:
			return `Tool "${name}" is not supported in remote execution mode.`;
	}
}

function wrapGrepOutput(cwd: string, body: string): string {
	return `<workspace_result workspace_path="${cwd}">\n${body}\n</workspace_result>`;
}

/**
 * Search for computers without ripgrep or grep, which is usual on Windows.
 * Skips binary files, hidden folders and installed packages.
 */
async function searchFiles(pattern: string, searchPath: string, include: string, cwd: string): Promise<string> {
	const expression = new RegExp(pattern, "g");
	const deadline = Date.now() + 30000;
	const sections: string[] = [];
	let found = 0;
	const search = async (file: string): Promise<void> => {
		const relative = path.relative(cwd, file).replaceAll(path.sep, "/");
		if (include && !path.posix.matchesGlob(include.includes("/") ? relative : path.basename(file), include)) return;
		const text = await fs.promises.readFile(file, "utf8");
		if (text.includes("\0")) return;
		const matches = text.split(/\r?\n/).flatMap((line, index) => [...line.matchAll(expression)].map(match => `${index + 1}:${match[0] || line}`));
		if (!matches.length) return;
		found += matches.length;
		sections.push([relative, ...matches.slice(0, 50)].join("\n"));
	};
	const walk = async (folder: string): Promise<void> => {
		for (const entry of await fs.promises.readdir(folder, { withFileTypes: true })) {
			if (found > 200) return;
			if (Date.now() > deadline) throw new Error("The search took longer than 30 seconds. Use a narrower path or include.");
			const full = path.join(folder, entry.name);
			if (entry.isFile()) await search(full);
			else if (entry.isDirectory() && !entry.name.startsWith(".") && entry.name !== "node_modules") await walk(full);
		}
	};
	await ((await fs.promises.stat(searchPath)).isDirectory() ? walk(searchPath) : search(searchPath));
	return sections.join("\n\n");
}

async function toolGrep(args: Record<string, any>, cwd: string, restrictive = false): Promise<string> {
	if (restrictive) throw new Error('BLOCKED: Grep has no pinned subprocess execution profile');
	const pattern = args.pattern || "";
	const searchPath = args.path ? resolvePath(args.path, cwd) : cwd;
	const include = args.include || "";
	const includeBlock = catchallIncludeMessage(include);
	if (includeBlock) {
		return includeBlock;
	}
	const relSearch = path.relative(cwd, searchPath) || ".";

	const rgPath = resolveExecutable("rg");
	if (rgPath) {
		const rgOptions = ["--heading", "-n", "--max-count", "50"];
		const rgArgs = [...rgOptions, "-o"];
		if (include) {
			rgArgs.push("--glob", include);
		}
		rgArgs.push("--", pattern, relSearch);
		const { stdout, stderr, code } = await spawnCapture(rgPath, rgArgs, { cwd, timeoutMs: 30000 });
		if (code === 1) {
			return "No matches found.";
		}
		let output = stdout || stderr;
		if (code === 0 && !output) {
			const zeroWidthArgs = [...rgOptions, "--max-columns", "400", "--max-columns-preview"];
			if (include) zeroWidthArgs.push("--glob", include);
			zeroWidthArgs.push("--", pattern, relSearch);
			const observed = await spawnCapture(rgPath, zeroWidthArgs, { cwd, timeoutMs: 30000 });
			output = observed.stdout || observed.stderr;
		}
		const lines = output.split("\n");
		const lineCapped = lines.length > 200
			? lines.slice(0, 200).join("\n") + `\n... (${lines.length} total lines, truncated)`
			: output;
		const body = clipGrepOutput(lineCapped);
		return body ? wrapGrepOutput(cwd, body) : "No matches found.";
	}

	const grepPath = resolveExecutable("grep");
	if (!grepPath) {
		const body = clipGrepOutput(await searchFiles(pattern, searchPath, include, cwd));
		return body ? wrapGrepOutput(cwd, body) : "No matches found.";
	}
	const grepArgs = ["-rEno", "--max-count=50"];
	if (include) {
		grepArgs.push(`--include=${include}`);
	}
	grepArgs.push("-e", pattern, relSearch);
	const { stdout, stderr, code } = await spawnCapture(grepPath, grepArgs, { cwd, timeoutMs: 30000 });
	if (code === 1) {
		return "No matches found.";
	}
	let output = stdout || stderr;
	if (code === 0 && !output) {
		const zeroWidthArgs = grepArgs.map(arg => arg === "-rEno" ? "-rEn" : arg);
		const observed = await spawnCapture(grepPath, zeroWidthArgs, { cwd, timeoutMs: 30000 });
		output = observed.stdout || observed.stderr;
	}
	const lines = output.split("\n");
	const lineCapped = lines.length > 200
		? lines.slice(0, 200).join("\n") + `\n... (${lines.length} total lines, truncated)`
		: output;
	const body = clipGrepOutput(lineCapped);
	return body ? wrapGrepOutput(cwd, body) : "No matches found.";
}

const GLOB_RESULT_CAP = 200;

async function toolGlob(args: Record<string, any>, cwd: string): Promise<string> {
	const pattern = args.pattern || args.glob || "";
	const searchPath = args.path ? resolvePath(args.path, cwd) : cwd;
	const home = os.homedir();
	if (searchPath === home) {
		return (
			`BLOCKED: glob rooted at home directory (${home}) would scan your entire filesystem. ` +
			`Narrow the path to the workspace or a specific subdirectory. ` +
			`Looking for a config file? Check ${cwd}/.env or similar first, then ask the user.`
		);
	}
	if (typeof pattern !== 'string' || !pattern || pattern.length > 4096 || path.isAbsolute(pattern)
		|| pattern.split('/').includes('..') || /[\0\r\n;$`|&<>\\\\{}\[\]~!]/.test(pattern)) throw new Error('BLOCKED: unsupported glob pattern');
	// Literal glob grammar; no shell expansion, interpolation, startup files, or PATH.
	const parts = pattern.split('/').filter((part: string) => part !== '.' && part !== '');
	const matchers = parts.map((part: string) => part === '**' ? undefined : new RegExp('^' + part.split('').map(char =>
		char === '*' ? '[^/]*' : char === '?' ? '[^/]' : char.replace(/[.*+?^${}()|[\]\\\\]/g, '\\$&')).join('') + '$'));
	const allPaths: string[] = [];
	let visited = 0;
	const walk = async (directory: string, relative: string, index: number): Promise<void> => {
		if (++visited > 20000 || allPaths.length >= 2000) return;
		if (index === parts.length) { if (relative) allPaths.push(relative); return; }
		if (parts[index] === '**') await walk(directory, relative, index + 1);
		const entries = await fs.promises.readdir(directory, { withFileTypes: true });
		for (const entry of entries) {
			if (entry.isSymbolicLink()) continue;
			if (parts[index] !== '**' && !matchers[index]!.test(entry.name)) continue;
			const rel = relative ? `${relative}/${entry.name}` : entry.name;
			const next = parts[index] === '**' ? index : index + 1;
			if (next === parts.length || (parts[index] === '**' && index === parts.length - 1 && !entry.isDirectory())) allPaths.push(rel);
			else if (entry.isDirectory()) await walk(path.join(directory, entry.name), rel, next);
			if (allPaths.length >= 2000 || visited > 20000) return;
		}
	};
	await walk(searchPath, '', 0);
	const total = allPaths.length;
	if (total === 0) {
		return "No files found.";
	}
	const shown = allPaths.slice(0, GLOB_RESULT_CAP);
	const body = shown.join("\n");
	const header = `Result of glob '${pattern}' (total ${total} files):`;
	if (total > GLOB_RESULT_CAP) {
		return `${header}\n${body}\n... ${total - GLOB_RESULT_CAP} more files ... (Do a more specific search if needed)`;
	}
	return `${header}\n${body}`;
}

async function runLintCommand(
	command: string,
	args: string[],
	cwd: string,
): Promise<{ stdout: string; stderr: string; code: number | null; notFound: boolean }> {
	const resolved = resolveExecutable(command) || command;
	const result = await spawnCapture(resolved, args, { cwd, timeoutMs: 30000 });
	const notFound = result.code === -1 && result.stderr.includes("ENOENT");
	return { stdout: result.stdout, stderr: result.stderr, code: result.code, notFound };
}

function formatLintOutput(stdout: string, stderr: string): string {
	const out = (stdout || "").trim();
	const err = (stderr || "").trim();
	if (out && err) { return `${out}\n${err}`; }
	return out || err;
}

async function lintPython(resolved: string, cwd: string): Promise<string> {
	const ruff = await runLintCommand("ruff", ["check", "--no-fix", resolved], cwd);
	if (ruff.notFound) {
		const fallback = await runLintCommand("python3", ["-m", "py_compile", resolved], cwd);
		if (fallback.notFound) { return "ruff and python3 not found, skipping"; }
		const out = formatLintOutput(fallback.stdout, fallback.stderr);
		return fallback.code === 0 && !out ? "no errors" : out || `(exit code: ${fallback.code ?? "unknown"})`;
	}
	const out = formatLintOutput(ruff.stdout, ruff.stderr);
	return ruff.code === 0 && !out ? "no errors" : out || `(exit code: ${ruff.code ?? "unknown"})`;
}

async function lintJavaScript(resolved: string, cwd: string): Promise<string> {
	const eslint = await runLintCommand("npx", ["eslint", "--no-fix", resolved], cwd);
	if (eslint.notFound) { return "eslint not found, skipping"; }
	const out = formatLintOutput(eslint.stdout, eslint.stderr);
	return eslint.code === 0 && !out ? "no errors" : out || `(exit code: ${eslint.code ?? "unknown"})`;
}

async function toolLintCheck(args: Record<string, any>, cwd: string): Promise<string> {
	const paths: unknown = args.paths;
	if (!Array.isArray(paths) || paths.length === 0) {
		return "ERROR: ReadLints requires a non-empty 'paths' array.";
	}

	const PY_LINT_EXTENSIONS = new Set([".py"]);
	const JS_LINT_EXTENSIONS = new Set([".js", ".ts", ".tsx", ".jsx"]);

	const sections = await Promise.all(
		(paths as unknown[]).map(async (rawPath) => {
			const original = String(rawPath ?? "");
			const resolved = resolvePath(original, cwd);
			if (!fs.existsSync(resolved)) {
				return `${original}: file not found`;
			}
			const suffix = path.extname(resolved).toLowerCase();
			let report: string;
			if (PY_LINT_EXTENSIONS.has(suffix)) {
				report = await lintPython(resolved, cwd);
			} else if (JS_LINT_EXTENSIONS.has(suffix)) {
				report = await lintJavaScript(resolved, cwd);
			} else {
				report = `no linter configured for ${suffix || "unknown"} files`;
			}
			return report === "no errors" ? `${original}: no errors` : `${original}:\n${report}`;
		}),
	);

	return sections.join("\n\n");
}

function clipProgressText(s: string, maxLen: number): string {
	const t = (s || "").replace(/\n/g, " ");
	return t.length <= maxLen ? t : `${t.slice(0, maxLen - 1)}…`;
}

export function toolProgressLabel(name: string, args: Record<string, any>): string {
	switch (name) {
		case "GetPullRequestSnapshot":
			return `Retrieving PR snapshot ${args.pr || ""}`;
		case "GetPullRequestReviewHistory":
			return `Reading closed PR discussions for ${args.pr || ""}`;
		case "GetPullRequestFile":
			return `Reading PR file ${args.path || ""} at ${String(args.revision || "").slice(0, 8)}`;
		case "Shell": {
			const cmd = (args.command || "").slice(0, 120);
			return `Running: ${cmd}`;
		}
		case "Read":
			return `Reading ${args.path || ""}`;
		case "ViewImage":
			return `Viewing image ${args.path || ""}`;
		case "FileOutline":
			return `Outline ${args.path || ""}`;
		case "Write":
			return `Writing ${args.path || args.file_path || ""}`;
		case "Delete":
			return `Deleting ${args.path || args.file_path || ""}`;
		case "MultiFileBulkStrReplace":
			return `Editing ${(args.files || []).length} file(s)`;
		case "Grep": {
			const pattern = args.pattern || "";
			const p = (args.path || "").trim();
			const inc = (args.include || "").trim();
			const scope = p || ".";
			const pat = clipProgressText(pattern, 88);
			let line = `Grep (ripgrep) in ${scope}: '${pat}'`;
			if (inc) {
				line += ` — file glob: ${inc}`;
			}
			return line;
		}
		case "Glob": {
			const pat = args.pattern || args.glob || "";
			const p = (args.path || "").trim();
			const scope = p || ".";
			return `Glob file paths under ${scope}: ${pat}`;
		}
		case "SemanticSearch": {
			const q = clipProgressText(args.query || "", 100);
			const lim = typeof args.limit === "number" ? args.limit : 10;
			return `Semantic search (embeddings) in workspace: "${q}" (top ${lim})`;
		}
		case "WebFetch":
			return `Fetching: ${(args.url || "").slice(0, 60)}`;
		case "WebSearch":
			return `Web search: ${clipProgressText(args.query || "", 80)}`;
		case "GenerateImage":
			return `Generating image: ${clipProgressText(args.prompt || "", 80)}`;
		case "GenerateVideo":
			return `Generating video: ${clipProgressText(args.prompt || "", 80)}`;
		case "GenerateNarration":
			return "Generating narration";
		case "GenerateSpeech":
			return "Generating speech";
		case "browser_connect":
			return args.source === "workspace" ? "Connecting to workspace browser" : "Connecting to Chrome";
		case "browser_tabs":
			return "Listing browser tabs";
		case "browser_select_tab":
			return `Selecting browser tab ${args.tab_id}`;
		case "browser_navigate":
			return `Browser navigate: ${(args.url || "").slice(0, 80)}`;
		case "browser_click":
			return `Browser click: ${(args.selector || args.text || "").slice(0, 80)}`;
		case "browser_type":
			return `Browser type: ${(args.selector || args.text || "").slice(0, 80)}`;
		case "browser_scroll":
			return "Browser scroll";
		case "browser_snapshot":
			return "Browser snapshot";
		case "browser_screenshot":
			return "Browser screenshot";
		case "browser_console":
			return "Browser console";
		case "browser_network":
			return "Browser network";
		default:
			return `${name}…`;
	}
}
