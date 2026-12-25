import type { ExecutionAuthorization } from "./executionPolicy";
import { pullRequestGh } from "./pullRequestGh";
import { pullRequestCoordinates, validPullRequestReference } from "./pullRequestSnapshotTool";

interface DiscussionEntry {
	body?: unknown;
	user?: { login?: unknown; type?: unknown };
	html_url?: unknown;
	submitted_at?: unknown;
	created_at?: unknown;
	path?: unknown;
}

export async function toolGetPullRequestReviewHistory(
	args: Record<string, any>, cwd: string, authorization?: ExecutionAuthorization,
): Promise<string> {
	const reference = validPullRequestReference(args.pr);
	if (!reference.startsWith("https://")) throw new Error("review history requires a full GitHub pull request URL");
	const limit = args.limit === undefined ? 8 : args.limit;
	if (!Number.isInteger(limit) || limit < 1 || limit > 15) throw new Error("limit must be between 1 and 15");
	const offset = args.offset === undefined ? 0 : args.offset;
	if (!Number.isInteger(offset) || offset < 0 || offset >= 100) throw new Error("offset must be between 0 and 99");
	const reviewerLogin = args.reviewer_login;
	if (reviewerLogin !== undefined && (typeof reviewerLogin !== "string" ||
		!/^[A-Za-z0-9-]{1,39}$/.test(reviewerLogin))) throw new Error("reviewer_login must be a GitHub login");
	const { owner, repository } = pullRequestCoordinates(reference);
	const gh = pullRequestGh(cwd, args, "GetPullRequestReviewHistory", authorization);
	const listingLimit = 100;
	const pulls: unknown = JSON.parse(await gh([
		"pr", "list", "--repo", `${owner}/${repository}`, "--state", "closed",
		"--author", "@me", "--limit", String(listingLimit), "--json", "number,title,closedAt,url",
	]));
	if (!Array.isArray(pulls)) throw new Error("closed PR listing returned invalid data");
	pulls.sort((left, right) => String(right.closedAt || "").localeCompare(String(left.closedAt || "")));
	const limitedRoutes: string[] = [];
	const result = [];
	const window = pulls.slice(offset, offset + limit);
	for (const pull of window) {
		const number = pull.number;
		if (!Number.isInteger(number) || number < 1) throw new Error("closed PR listing returned an invalid PR number");
		const comments = [];
		for (const route of [
			`repos/${owner}/${repository}/pulls/${number}/reviews?per_page=100`,
			`repos/${owner}/${repository}/pulls/${number}/comments?per_page=100`,
			`repos/${owner}/${repository}/issues/${number}/comments?per_page=100`,
		]) {
			const entries: unknown = JSON.parse(await gh(["api", route]));
			if (!Array.isArray(entries)) throw new Error(`PR #${number} discussion returned invalid data`);
			if (entries.length === 100) limitedRoutes.push(route);
			for (const entry of entries as DiscussionEntry[]) {
				if (typeof entry.body !== "string" || !entry.body) continue;
				comments.push({
					author: entry.user?.login, author_type: entry.user?.type,
					body: entry.body.slice(0, 700),
					url: entry.html_url, created_at: entry.submitted_at || entry.created_at,
					path: entry.path,
				});
			}
		}
		result.push({ number, title: pull.title, url: pull.url, closed_at: pull.closedAt, comments });
	}
	const allComments = result.flatMap(pull => pull.comments);
	const commenterCounts: Record<string, number> = Object.create(null);
	for (const comment of allComments) {
		if (typeof comment.author === "string" && comment.author) {
			commenterCounts[comment.author] = (commenterCounts[comment.author] || 0) + 1;
		}
	}
	const candidates = allComments.filter(comment => reviewerLogin === undefined ||
		String(comment.author || "").toLowerCase() === reviewerLogin.toLowerCase());
	const selected = new Set(candidates
		.sort((left, right) =>
			(reviewerLogin === undefined
				? Number(left.author_type === "Bot") - Number(right.author_type === "Bot")
				: 0) || String(right.created_at || "").localeCompare(String(left.created_at || "")))
		.slice(0, 30));
	for (const pull of result) pull.comments = pull.comments.filter(comment => selected.has(comment));
	return JSON.stringify({
		repository: `${owner}/${repository}`, pull_requests: result,
		reviewer_login: reviewerLogin ?? null, commenter_counts: commenterCounts,
		closed_pr_listing_truncated: pulls.length === listingLimit,
		closed_prs_considered: pulls.length, pr_offset: offset,
		more_closed_prs_available: offset + window.length < pulls.length,
		limited_routes: limitedRoutes, comments_truncated: candidates.length > 30,
	});
}
