import { createHash } from "crypto";
import type { ExecutionAuthorization } from "./executionPolicy";
import { pullRequestGh } from "./pullRequestGh";
import { pullRequestCoordinates, validPullRequestReference } from "./pullRequestSnapshotTool";

export async function toolGetPullRequestFile(
	args: Record<string, any>, cwd: string, authorization?: ExecutionAuthorization,
): Promise<string> {
	const { revision, path } = args;
	const start = args.start_line ?? 1;
	const requestedEnd = args.end_line;
	if (typeof revision !== "string" || !/^[0-9a-f]{40}$/.test(revision)) {
		throw new Error("revision must be a full lowercase commit SHA");
	}
	if (typeof path !== "string" || !path || path.startsWith("/") ||
		path.includes("\0") || path.includes("\\") || path.split("/").includes("..")) {
		throw new Error("path must be a repository-relative file path");
	}
	if (!Number.isInteger(start) || start < 1 ||
		(requestedEnd != null && (!Number.isInteger(requestedEnd) || requestedEnd < start))) {
		throw new Error("invalid file line range");
	}
	const gh = pullRequestGh(cwd, args, "GetPullRequestFile", authorization);
	let reference = validPullRequestReference(args.pr);
	if (/^\d+$/.test(reference)) {
		reference = JSON.parse(await gh(["pr", "view", reference, "--json", "url"])).url;
	}
	const { owner, repository } = pullRequestCoordinates(reference);
	const encodedPath = path.split("/").map(encodeURIComponent).join("/");
	const file = JSON.parse(await gh(["api", `repos/${owner}/${repository}/contents/${encodedPath}?ref=${revision}`]));
	if (file?.type !== "file" || file.path !== path || file.encoding !== "base64" || typeof file.content !== "string") {
		throw new Error("GitHub did not return the requested revision-pinned file");
	}
	const encoded = file.content.replace(/\s/g, "");
	if (!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(encoded)) {
		throw new Error("revision-pinned file has invalid base64 content");
	}
	const body = Buffer.from(encoded, "base64");
	const digest = createHash("sha1").update(`blob ${body.length}\0`).update(body).digest("hex");
	if (file.sha !== digest) throw new Error("revision-pinned file content does not match its Git blob SHA");
	const content = new TextDecoder("utf-8", { fatal: true }).decode(body);
	const lines = content.length ? content.split(/\r\n|\n|\r/) : [];
	if (lines.length && lines[lines.length - 1] === "") lines.pop();
	const end = Math.min(requestedEnd ?? start + 199, lines.length);
	return JSON.stringify({
		repository: `${owner}/${repository}`, revision, path, blob_sha: file.sha,
		start_line: start, end_line: end, total_lines: lines.length,
		content: lines.slice(start - 1, end).map((line, index) => `${String(start + index).padStart(6)}|${line}`).join("\n"),
	});
}
