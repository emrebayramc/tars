import type { ExecutionAuthorization } from "./executionPolicy";
import { pullRequestGh, type GhRunner } from "./pullRequestGh";

const PR_NUMBER_RE = /^[1-9]\d*$/;
const PR_URL_RE = /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/pull\/[1-9]\d*\/?$/i;

export function validPullRequestReference(value: unknown): string {
	const reference = String(value || "").trim();
	if (!PR_NUMBER_RE.test(reference) && !PR_URL_RE.test(reference)) {
		throw new Error("pr must be a pull request number or full GitHub pull request URL");
	}
	return reference.replace(/\/$/, "");
}

export function pullRequestCoordinates(url: unknown): { owner: string; repository: string; number: string } {
	const parsed = new URL(String(url || ""));
	const parts = parsed.pathname.split("/").filter(Boolean);
	if (parsed.hostname !== "github.com" || parts.length !== 4 || parts[2] !== "pull" || !PR_NUMBER_RE.test(parts[3])) {
		throw new Error("pull request snapshot returned an invalid GitHub pull request URL");
	}
	return { owner: parts[0], repository: parts[1], number: parts[3] };
}

function parseJsonPages(output: string): Record<string, unknown>[] {
	const pages = output.trim().split(/\n(?=\s*\[)/);
	const files: Record<string, unknown>[] = [];
	for (const page of pages) {
		const parsed: unknown = JSON.parse(page);
		if (!Array.isArray(parsed) || !parsed.every(item => typeof item === "object" && item !== null)) {
			throw new Error("pull request file page was not a JSON array");
		}
		files.push(...parsed as Record<string, unknown>[]);
	}
	return files;
}

async function pinOmittedPatches(
	gh: GhRunner,
	files: Record<string, unknown>[],
	coordinates: { owner: string; repository: string },
): Promise<void> {
	for (const file of files) {
		if (Object.prototype.hasOwnProperty.call(file, "patch") && file.patch !== null) {
			continue;
		}
		const sha = file.sha;
		const filename = file.filename;
		if (typeof sha !== "string" || !sha || typeof filename !== "string" || !filename) {
			throw new Error("pull request file omitted a patch without a retrievable blob.");
		}
		const blob: unknown = JSON.parse(await gh(
			["api", `repos/${coordinates.owner}/${coordinates.repository}/git/blobs/${sha}`],
		));
		if (
			typeof blob !== "object" || blob === null ||
			(blob as { encoding?: unknown }).encoding !== "base64" ||
			typeof (blob as { content?: unknown }).content !== "string"
		) {
			throw new Error(`pull request blob retrieval returned invalid data for ${filename}.`);
		}
		const content = (blob as { content: string }).content.replace(/\s/g, "");
		const bytes = Buffer.from(content, "base64");
		try {
			file.content = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
			file.contentEncoding = "utf-8";
		} catch {
			file.content = bytes.toString("base64");
			file.contentEncoding = "base64";
		}
	}
}

async function prMetadata(gh: GhRunner, reference: string) {
	if (/^\d+$/.test(reference)) {
		reference = JSON.parse(await gh(["pr", "view", reference, "--json", "url"])).url;
	}
	const { owner, repository, number } = pullRequestCoordinates(reference);
	const payload = JSON.parse(await gh(["api", `repos/${owner}/${repository}/pulls/${number}`]));
	const headRefOid = payload?.head?.sha;
	const baseRefOid = payload?.base?.sha;
	if (![headRefOid, baseRefOid].every(value => typeof value === "string" && /^[0-9a-f]{40}$/.test(value))) {
		throw new Error("PR revision lookup returned invalid commit SHAs");
	}
	const metadata = {
		url: payload.html_url,
		repository: payload.base?.repo?.full_name,
		headRepository: payload.head?.repo ? {
			nameWithOwner: payload.head.repo.full_name, url: payload.head.repo.html_url,
		} : null,
		headRefName: payload.head?.ref, baseRefName: payload.base?.ref,
		headRefOid, baseRefOid,
		title: payload.title, body: payload.body ?? "",
		state: payload.merged ? "MERGED" : String(payload.state).toUpperCase(),
		changedFileCount: payload.changed_files,
	};
	if (![metadata.url, metadata.repository, metadata.headRefName, metadata.baseRefName, metadata.title]
		.every(value => typeof value === "string" && value.length > 0)
		|| typeof metadata.body !== "string"
		|| !Number.isInteger(metadata.changedFileCount) || metadata.changedFileCount < 0) {
		throw new Error("PR lookup returned incomplete identity or metadata");
	}
	return metadata;
}

export async function toolGetPullRequestSnapshot(
	args: Record<string, any>,
	cwd: string,
	authorization?: ExecutionAuthorization,
): Promise<string> {
	const reference = validPullRequestReference(args.pr);
	const gh = pullRequestGh(cwd, args, "GetPullRequestSnapshot", authorization);
	for (const value of [args.known_head_ref_oid, args.known_base_ref_oid]) {
		if (value != null && (typeof value !== "string" || !/^[0-9a-f]{40}$/.test(value))) {
			throw new Error("known PR revisions must be full lowercase commit SHAs");
		}
	}
	const metadata = await prMetadata(gh, reference);
	if (args.known_head_ref_oid && args.known_base_ref_oid
		&& metadata.headRefOid === args.known_head_ref_oid && metadata.baseRefOid === args.known_base_ref_oid) {
		return JSON.stringify({ ...metadata, unchanged: true });
	}
	const coordinates = pullRequestCoordinates(metadata.url);
	const files = parseJsonPages(await gh(
		["api", "--paginate", `repos/${coordinates.owner}/${coordinates.repository}/pulls/${coordinates.number}/files?per_page=100`],
	));
	if (files.length !== metadata.changedFileCount) {
		throw new Error("GitHub did not return the complete changed-file inventory.");
	}
	await pinOmittedPatches(gh, files, coordinates);
	const current = await prMetadata(gh, metadata.url);
	const identityFields = [
		"url", "repository", "headRepository", "headRefName", "baseRefName",
		"headRefOid", "baseRefOid", "changedFileCount",
	] as const;
	if (identityFields.some(field => JSON.stringify(current[field]) !== JSON.stringify(metadata[field]))) {
		throw new Error("pull request changed while its snapshot was being retrieved; retry the review.");
	}
	let reviewDelta: Record<string, unknown> | undefined;
	if (args.known_head_ref_oid && metadata.headRefOid !== args.known_head_ref_oid) {
		const sameBase = current.baseRefOid === args.known_base_ref_oid;
		try {
			const compared = JSON.parse(await gh([
				"api", `repos/${coordinates.owner}/${coordinates.repository}/compare/${args.known_head_ref_oid}...${metadata.headRefOid}`,
			]));
			reviewDelta = {
				available: sameBase && compared.merge_base_commit?.sha === args.known_head_ref_oid
					&& Array.isArray(compared.files) && compared.files.length < 300,
				fromHeadRefOid: args.known_head_ref_oid,
				toHeadRefOid: metadata.headRefOid,
				mergeBaseRefOid: compared.merge_base_commit?.sha ?? null,
				files: sameBase && Array.isArray(compared.files) ? compared.files : [],
			};
		} catch (error) {
			reviewDelta = { available: false, error: String(error) };
		}
	}
	return JSON.stringify({
		...metadata,
		files, filesComplete: true,
		...(reviewDelta ? { reviewDelta } : {}),
	}, null, 2);
}
