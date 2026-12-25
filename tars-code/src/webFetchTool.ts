import * as fs from "fs/promises";
import * as os from "os";
import * as path from "path";

import { githubRequest } from "./githubFetch";
import { spawnCapture } from "./processCapture";
import { resolveExecutable } from "./shellEnv";

const MAX_RESPONSE_BYTES = 10_000_000;
const SKIP = new Set(["head", "script", "style", "noscript", "svg", "nav", "footer", "aside"]);
const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]);
const BLOCK = new Set(["p", "div", "section", "article", "main", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "br", "hr"]);

function decodeEntities(text: string): string {
	const named: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", ndash: "\u2013", mdash: "\u2014" };
	return text.replace(/&(#x[\da-f]+|#\d+|[a-z]+);/gi, (entity, name: string) => {
		if (!name.startsWith("#")) { return named[name] ?? entity; }
		const code = name[1].toLowerCase() === "x" ? parseInt(name.slice(2), 16) : parseInt(name.slice(1), 10);
		return code > 0 && code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff) ? String.fromCodePoint(code) : "\ufffd";
	});
}

export function readableHtml(raw: string, fragment: string = ""): string {
	const all: string[] = [];
	const main: string[] = [];
	const anchors = new Map<string, { index: number; level: number }>();
	const headings: { index: number; level: number }[] = [];
	const stack: { tag: string; skip: boolean; main: boolean; pre: boolean }[] = [];
	// Tokenize before decoding entities so escaped SQL/XML remains text, not markup.
	const tokens = /<!--[\s\S]*?(?:-->|$)|<![^>]*>|<\/?[a-zA-Z](?:[^>"']|"[^"]*"|'[^']*')*>|[^<]+|</g;
	for (let match; (match = tokens.exec(raw)) !== null;) {
		const token = match[0];
		const tagMatch = token.match(/^<\/?([a-zA-Z][\w:-]*)\b/);
		if (tagMatch) {
			const tag = tagMatch[1].toLowerCase();
			// Raw-text bodies are opaque: even quoted tags and comments cannot change frames.
			if (!token.startsWith("</") && (tag === "script" || tag === "style")) {
				const closing = new RegExp(`</${tag}(?=[\\t\\n\\f\\r />])(?:[^>"']|"[^"]*"|'[^']*')*>`, "gi");
				closing.lastIndex = tokens.lastIndex;
				tokens.lastIndex = closing.exec(raw)?.index ?? raw.length;
			}
			if (!token.startsWith("</") && !stack[stack.length - 1]?.skip && !SKIP.has(tag)) {
				const level = /^h[1-6]$/.test(tag) ? Number(tag[1]) : 0;
				const match = token.match(/\s(?:id|name)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i);
				const anchor = match && decodeEntities(match[1] ?? match[2] ?? match[3]);
				if (anchor && !anchors.has(anchor)) { anchors.set(anchor, { index: all.length, level }); }
				if (level) { headings.push({ index: all.length, level }); }
			}
			if (token.startsWith("</")) {
				const index = stack.map(frame => frame.tag).lastIndexOf(tag);
				if (index >= 0) { stack.splice(index); }
			} else if (!VOID.has(tag) && !token.endsWith("/>")) {
				const parent = stack[stack.length - 1];
				stack.push({ tag, skip: !!parent?.skip || SKIP.has(tag), main: !!parent?.main || tag === "main" || tag === "article" || /\brole\s*=\s*["']main["']/i.test(token), pre: !!parent?.pre || tag === "pre" });
			}
			if (BLOCK.has(tag)) { all.push("\n"); if (stack.some(frame => frame.main)) { main.push("\n"); } }
			continue;
		}
		if (token.startsWith("<!")) { continue; }
		const frame = stack[stack.length - 1];
		if (frame?.skip) { continue; }
		const text = decodeEntities(frame?.pre ? token : token.replace(/\s+/g, " "));
		all.push(text);
		if (frame?.main) { main.push(text); }
	}
	if (fragment) {
		const anchor = anchors.get(fragment);
		if (!anchor) { return ""; }
		const end = headings.find(heading => heading.index > anchor.index && anchor.level > 0 && heading.level <= anchor.level)?.index ?? all.length;
		return all.slice(anchor.index, end).join("").trim();
	}
	return (main.join("").trim() || all.join("").trim()).replace(/\n{3,}/g, "\n\n");
}

export function formatWebResponse(raw: string, contentType: string, url: string = ""): string {
	if (!/html/i.test(contentType) && !/^\s*(?:<!doctype html|<html\b)/i.test(raw)) { return raw || "(empty response)"; }
	const text = readableHtml(raw);
	let fragment = url ? new URL(url).hash.slice(1) : "";
	try {
		fragment = decodeURIComponent(fragment);
	} catch (error) {
		if (!(error instanceof URIError)) { throw error; }
		// Literal percent signs and malformed escapes can still identify an anchor.
	}
	const section = fragment ? readableHtml(raw, fragment) : "";
	const priority = section ? `Requested section #${fragment}:\n${section}\n\n` : "";
	return priority + `Readable HTML text (main/article preferred; navigation omitted):\n${text || "(page returned no readable text)"}\n\n--- Complete HTML source (not truncated) ---\n${raw}`;
}

export async function toolFetchUrl(args: Record<string, any>): Promise<string> {
	const { url, headers } = githubRequest(args.url || "");
	const dir = await fs.mkdtemp(path.join(os.tmpdir(), "tars-webfetch-"));
	try {
		const bodyPath = path.join(dir, "body");
		const curlArgs = ["-sSL", "--fail-with-body", "--max-time", "30", "--max-filesize", String(MAX_RESPONSE_BYTES), "-o", bodyPath, "-w", "%{content_type}"];
		for (const [name, value] of Object.entries(headers)) { curlArgs.push("-H", `${name}: ${value}`); }
		curlArgs.push("--", url);
		const result = await spawnCapture(resolveExecutable("curl") || "/usr/bin/curl", curlArgs, { cwd: process.cwd(), timeoutMs: 35000 });
		if (result.code !== 0) { return `ERROR: WebFetch failed (exit ${result.code}); no complete response is available. ${result.stderr}`; }
		const body = await fs.readFile(bodyPath);
		if (body.length > MAX_RESPONSE_BYTES) { return `ERROR: WebFetch exceeded ${MAX_RESPONSE_BYTES} bytes; no complete response is available.`; }
		return formatWebResponse(body.toString("utf8"), result.stdout, args.url || "");
	} finally {
		await fs.rm(dir, { recursive: true, force: true });
	}
}
