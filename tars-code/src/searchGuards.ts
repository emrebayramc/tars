export const GREP_RESULT_CHAR_CAP = 12000;
const GREP_MATCH_LINE_CHAR_CAP = 400;

const CATCHALL_INCLUDE_RE = /^\*\*?(?:\/\*)?$/;

export function catchallIncludeMessage(include: string): string | null {
	const trimmed = (include || "").trim();
	if (!trimmed || !CATCHALL_INCLUDE_RE.test(trimmed)) {
		return null;
	}
	return (
		`BLOCKED: include pattern '${include}' matches all files and provides no filtering. ` +
		"Specify a real extension filter like '*.py', '*.{js,ts}', or '*.{md,txt}'."
	);
}

export function clipGrepOutput(output: string, cap = GREP_RESULT_CHAR_CAP): string {
	if (cap <= 0) {
		return output;
	}
	const lines = output.split("\n").map(line => line.length <= GREP_MATCH_LINE_CHAR_CAP
		? line
		: `${line.slice(0, GREP_MATCH_LINE_CHAR_CAP).trimEnd()}... (${line.length} chars; Read the file for the full line)`);
	const projected = lines.join("\n");
	if (projected.length <= cap) {
		return projected;
	}
	const kept: string[] = [];
	let length = 0;
	for (const line of lines) {
		if (length + line.length + 1 > cap) {
			break;
		}
		kept.push(line);
		length += line.length + 1;
	}
	return (
		`${kept.join("\n")}\n... grep output truncated at ${cap} chars ` +
		"(narrow path/include/pattern and search again if needed)"
	);
}
