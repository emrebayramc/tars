import { execFile } from "child_process";

import { executionEnvironment, type ExecutionAuthorization } from "./executionPolicy";
import { githubEnvironment } from "./githubExecutionProfile";
import { executionTimeoutMsForCall } from "./remoteToolExecutionWatchdog";
import { resolveExecutable } from "./shellEnv";

export type GhRunner = (args: string[]) => Promise<string>;
type PullRequestToolName = "GetPullRequestSnapshot" | "GetPullRequestFile" | "GetPullRequestReviewHistory";
const startupGh = resolveExecutable("gh");

export function pullRequestGh(
	cwd: string, args: Record<string, any>, toolName: PullRequestToolName,
	authorization?: ExecutionAuthorization,
): GhRunner {
	const gh = startupGh;
	if (!gh) throw new Error("GitHub CLI is not installed or is not available on PATH.");
	const timeout = authorization?.descriptor.execution.timeout_seconds
		?? executionTimeoutMsForCall({ call_id: "", name: toolName, args }) / 1000;
	const deadline = Date.now() + timeout * 1000;
	const env = githubEnvironment(executionEnvironment);
	return command => new Promise<string>((resolve, reject) => {
		const remaining = deadline - Date.now();
		if (remaining <= 0) {
			reject(new Error(`GitHub operation did not finish within ${timeout}s.`));
			return;
		}
		authorization?.assertCurrent?.();
		execFile(
			gh, command,
			{ cwd, encoding: "utf-8", env, timeout: remaining, maxBuffer: 32 * 1024 * 1024, windowsHide: true },
			(error, stdout, stderr) => {
				if (error) {
					reject(new Error(stderr.trim() || error.message));
					return;
				}
				const output = stdout.trim();
				if (!output) {
					reject(new Error("pull request snapshot returned no data."));
					return;
				}
				resolve(output);
			},
		);
	});
}
