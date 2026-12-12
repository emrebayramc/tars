/* eslint-disable local/code-no-unexternalized-strings */
import { fetchFailureDiagnostics, type FetchFailureDiagnostics } from "./fetchFailureDiagnostics";
import { readWebSearchConfig, type WebSearchConfig } from "./webSearchConfig";
import { ensureWebSearchReady, WebSearchStartupPendingError } from "./webSearchStartup";
const _FIRST_SEARCH_BY_ENDPOINT = new Map<string, Promise<string | undefined>>();

function unavailable(reason: string, message: string, diagnostics?: FetchFailureDiagnostics): string {
	return "ERROR: " + JSON.stringify({
		type: "tars.tool_availability.v1", tool: "WebSearch",
		status: "unavailable", reason, message, diagnostics,
	});
}

function buildSearchUrl(cfg: WebSearchConfig, query: string): string {
	const encoded = encodeURIComponent(query);
	let endpoint = cfg.endpoint.split("{q}").join(encoded);
	const provider = cfg.provider.toLowerCase();
	if (provider === "searxng") {
		if (!cfg.endpoint.includes("{q}")) {
			const base = endpoint.replace(/\/+$/, "");
			endpoint = `${base}/search?q=${encoded}&format=json`;
		} else {
			const url = new URL(endpoint);
			if (!url.searchParams.has("format")) {
				url.searchParams.set("format", "json");
			}
			endpoint = url.toString();
		}
	}
	const url = new URL(endpoint);
	if (url.protocol !== "http:" && url.protocol !== "https:") {
		throw new Error("Search endpoint must use HTTP or HTTPS.");
	}
	return url.toString();
}

function formatSearchResults(query: string, results: Array<{ title: string; url: string; snippet: string }>): string {
	if (results.length === 0) {
		return `No search results found for: ${query}`;
	}
	const lines: string[] = [`Search results for: ${query}`, ""];
	results.forEach((r, idx) => {
		const i = idx + 1;
		const title = (r.title || "(no title)").trim();
		const url = (r.url || "").trim();
		const snippet = (r.snippet || "").trim();
		if (url) {
			lines.push(`${i}. [${title}](${url})`);
		} else {
			lines.push(`${i}. ${title}`);
		}
		if (snippet) {
			lines.push(`   ${snippet}`);
		}
		lines.push("");
	});
	return lines.join("\n").replace(/\n+$/, "") + "\n";
}

export async function toolWebSearch(args: Record<string, any>): Promise<string> {
	const query = String(args.query || "").trim();
	if (!query) {
		return "ERROR: WebSearch requires a non-empty 'query' argument.";
	}

	const cfg = readWebSearchConfig();
	if (!cfg.endpoint) {
		return unavailable("not_configured", "No web-search endpoint is configured.");
	}

	const provider = cfg.provider.toLowerCase();
	if (provider !== "searxng" && !cfg.apiKey) {
		return unavailable("not_configured", `The configured search provider requires an API key (source=${cfg.source}).`);
	}
	if (provider !== "searxng" && !cfg.endpoint.includes("{q}")) {
		return unavailable("invalid_configuration", `The search endpoint lacks a query placeholder (source=${cfg.source}).`);
	}

	let url: string;
	try {
		url = buildSearchUrl(cfg, query);
	} catch (err) {
		return unavailable("invalid_configuration", `The configured search endpoint is not a valid URL (source=${cfg.source}).`);
	}

	const signal = AbortSignal.timeout(30000);
	let startupFailure: string | undefined;
	try {
		await ensureWebSearchReady(cfg, signal);
	} catch (err) {
		if (err instanceof WebSearchStartupPendingError) {
			return unavailable("startup_pending", err.message);
		}
		// A previous launcher failure does not prove the configured service is
		// still down. Try the actual search without relaunching its infrastructure.
		startupFailure = err instanceof Error ? err.message : String(err);
	}

	const headers: Record<string, string> = {
		Accept: "application/json",
		"User-Agent": "TARS/1.0 (+https://example.invalid)",
	};
	if (cfg.apiKey) {
		headers.Authorization = `Bearer ${cfg.apiKey}`;
	}

	const endpointKey = JSON.stringify([cfg.provider, cfg.endpoint, cfg.apiKey]);
	const pendingFirst = _FIRST_SEARCH_BY_ENDPOINT.get(endpointKey);
	if (pendingFirst) {
		const connectionFailure = await pendingFirst;
		if (connectionFailure) return connectionFailure;
	}
	let resolveFirst: ((failure?: string) => void) | undefined;
	if (!pendingFirst) {
		_FIRST_SEARCH_BY_ENDPOINT.set(endpointKey, new Promise(resolve => { resolveFirst = resolve; }));
	}
	let resp: Response;
	try {
		resp = await fetch(url, { headers, signal });
	} catch (err) {
		const failure = unavailable(
			startupFailure ? "startup_failed" : "connection_failed",
			`${startupFailure ? `${startupFailure}; ` : ""}WebSearch connection failed (source=${cfg.source}): ${(err as Error).message}`,
			fetchFailureDiagnostics(url, err),
		);
		resolveFirst?.(failure);
		return failure;
	} finally {
		resolveFirst?.();
		if (resolveFirst) _FIRST_SEARCH_BY_ENDPOINT.delete(endpointKey);
	}

	if (!resp.ok) {
		return unavailable("http_error", `WebSearch HTTP ${resp.status} ${resp.statusText} (source=${cfg.source}).`);
	}

	let payload: unknown;
	try {
		payload = await resp.json();
	} catch (err) {
		return unavailable("invalid_response", `WebSearch returned non-JSON data (source=${cfg.source}): ${(err as Error).message}`);
	}

	const rawResults = payload && typeof payload === "object"
		? (payload as { results?: unknown }).results : undefined;
	if (!Array.isArray(rawResults)) {
		return unavailable("invalid_response", `WebSearch response is missing its results array (source=${cfg.source}).`);
	}
	const upstreamErrors = (payload as { unresponsive_engines?: unknown }).unresponsive_engines;
	if (rawResults.length === 0 && Array.isArray(upstreamErrors) && upstreamErrors.length) {
		return unavailable(
			"incomplete_search",
			`Search returned no results while upstream providers reported failures: ${JSON.stringify(upstreamErrors)}`,
		);
	}

	const out: Array<{ title: string; url: string; snippet: string }> = [];
	for (const r of rawResults.slice(0, 10)) {
		if (!r || typeof r !== "object") { continue; }
		const rec = r as Record<string, unknown>;
		const title = rec.title;
		const link = rec.url ?? rec.link;
		if (typeof title === "string" && title.trim() && typeof link === "string" && link.trim()) {
			out.push({
				title,
				url: link,
				snippet: typeof rec.snippet === "string" ? rec.snippet : "",
			});
		}
	}
	if (rawResults.length > 0 && out.length === 0) {
		return unavailable("invalid_response", "WebSearch returned records without usable titles and URLs.");
	}

	return formatSearchResults(query, out);
}
