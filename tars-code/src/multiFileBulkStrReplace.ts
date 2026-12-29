/* eslint-disable local/code-no-unexternalized-strings */
import * as fs from "fs";

import { host } from "./host";
import {
	largeFileGrowthBlockForArgs,
	largeFileGrowthNotice,
	modularityGuardEditBlock,
	resolvePath,
} from "./fileTools";
import { decodeText } from "./textEncoding";

type Replacement = { oldStr: string; newStr: string };
type StagedFile = { filePath: string; before: string; after: string; replacements: Replacement[]; notice: string | null };

function newlineStyle(text: string): "none" | "lf" | "crlf" | "cr" | "mixed" {
	const crlf = (text.match(/\r\n/g) || []).length;
	const lf = (text.match(/(?<!\r)\n/g) || []).length;
	const cr = (text.match(/\r(?!\n)/g) || []).length;
	if (!crlf && !lf && !cr) { return "none"; }
	if (crlf && !lf && !cr) { return "crlf"; }
	if (lf && !crlf && !cr) { return "lf"; }
	if (cr && !crlf && !lf) { return "cr"; }
	return "mixed";
}

function alignNewlines(text: string, style: ReturnType<typeof newlineStyle>): string {
	if (style === "crlf") { return text.replace(/\r\n|\r|\n/g, "\r\n"); }
	if (style === "cr") { return text.replace(/\r\n|\r|\n/g, "\r"); }
	if (style === "lf") { return text.replace(/\r\n|\r/g, "\n"); }
	return text;
}

function noOpRequestError(files: readonly unknown[]): string | null {
	const errors: string[] = [];
	for (const [index, file] of files.entries()) {
		const edits = (file as { edits?: unknown[] } | null)?.edits;
		if (!Array.isArray(edits)) { continue; }
		for (const [editIndex, item] of edits.entries()) {
			const edit = item as { old_str?: unknown; old_string?: unknown; new_str?: unknown; new_string?: unknown } | null;
			const oldStr = edit?.old_str ?? edit?.old_string;
			if (typeof oldStr === "string" && oldStr && oldStr === (edit?.new_str ?? edit?.new_string)) {
				errors.push(`files[${index + 1}].edits[${editIndex + 1}] is a no-op.`);
			}
		}
	}
	return errors.length
		? "ERROR: Batch contains no-op replacements. No files were written.\n"
			+ "edit_failure_kind=request; remove identical old/new entries. Existing Read evidence is unchanged.\n"
			+ errors.join("\n")
		: null;
}

async function stageFile(file: Record<string, any>, cwd: string, args: Record<string, any>, index: number): Promise<StagedFile | string> {
	const filePath = resolvePath(file.path || file.file_path || "", cwd);
	if (!file.path && !file.file_path) { return `ERROR: files[${index}] requires path.`; }
	if (!fs.existsSync(filePath)) { return `ERROR: File not found: ${filePath}. No files were written.`; }
	const { text: before } = decodeText(await fs.promises.readFile(filePath));
	const guardBlock = modularityGuardEditBlock(filePath, before, args);
	if (guardBlock) {
		const match = guardBlock.match(/^BLOCKED: TARS_MODULARITY_GUARD_REQUIRED: (\d+)$/);
		return match
			? `BLOCKED: TARS_MODULARITY_GUARD_REQUIRED: ${match[1]}: ${filePath} No files were written.`
			: `${guardBlock} No files were written.`;
	}
	if (!Array.isArray(file.edits) || file.edits.length === 0) { return `ERROR: files[${index}].edits must be a non-empty array. No files were written.`; }
	let after = before;
	const replacements: Replacement[] = [];
	const failures: string[] = [];
	const style = newlineStyle(before);
	for (let editIndex = 0; editIndex < file.edits.length; editIndex += 1) {
		const edit = file.edits[editIndex] || {};
		let oldStr = edit.old_str ?? edit.old_string;
		const rawNewStr = edit.new_str ?? edit.new_string;
		if (typeof oldStr !== "string" || typeof rawNewStr !== "string") { return `ERROR: files[${index}].edits[${editIndex + 1}] requires old_str/new_str. No files were written.`; }
		if (!oldStr) { return `ERROR: files[${index}].edits[${editIndex + 1}] old_str must be non-empty. No files were written.`; }
		let count = after.split(oldStr).length - 1;
		if (!count) { oldStr = alignNewlines(oldStr, style); count = after.split(oldStr).length - 1; }
		if (!count) { failures.push(`ERROR: files[${index}].edits[${editIndex + 1}] old_str not found in ${filePath}.`); break; }
		if (count > 1) { failures.push(`ERROR: files[${index}].edits[${editIndex + 1}] old_str found ${count} times in ${filePath}; add context.`); break; }
		const newStr = alignNewlines(rawNewStr, style);
		after = after.replace(oldStr, () => newStr); // A plain string would expand "$&" and "$$".
		replacements.push({ oldStr, newStr });
	}
	if (failures.length) { return `${failures.join("\n")}\nNo files were written.`; }
	const largeFileBlock = largeFileGrowthBlockForArgs(filePath, before, after, args);
	if (largeFileBlock) { return `${largeFileBlock} No files were written.`; }
	return { filePath, before, after, replacements, notice: largeFileGrowthNotice(filePath, before, after) };
}

export async function toolMultiFileBulkStrReplace(args: Record<string, any>, cwd: string): Promise<string> {
	const files = args.files;
	if (!Array.isArray(files) || files.length === 0) { return "ERROR: files must be a non-empty array."; }
	const requestError = noOpRequestError(files);
	if (requestError) { return requestError; }
	const paths = new Set<string>();
	const staged: StagedFile[] = [];
	const failures: string[] = [];
	for (let index = 0; index < files.length; index += 1) {
		const file = files[index];
		if (!file || typeof file !== "object") { failures.push(`ERROR: files[${index + 1}] must be an object.`); continue; }
		const result = await stageFile(file, cwd, args, index + 1);
		if (typeof result === "string") { failures.push(result.replace(/\s*No files were written\.$/, "").trimEnd()); continue; }
		if (paths.has(result.filePath)) { failures.push(`ERROR: files contains duplicate path ${result.filePath}.`); continue; }
		paths.add(result.filePath);
		staged.push(result);
	}
	if (failures.length) { return `${failures.join("\n")}\nNo files were written.`; }
	await host().files.replaceContents(
		new Map(staged.map(file => [file.filePath, file.after])),
		new Map(staged.map(file => [file.filePath, file.before])),
	);
	return staged.map(file => {
		const count = file.replacements.length;
		const summary = count === 1 ? `Applied 1 replacement in ${file.filePath}` : `Applied ${count} replacements in ${file.filePath}`;
		return file.notice ? `${summary}\n\n${file.notice}` : summary;
	}).join("\n");
}
