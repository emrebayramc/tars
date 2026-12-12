import * as fs from 'fs';
import * as vscode from 'vscode';

interface FileEdit {
	filePath: string;
	content: string;
	before: string;
	diskBefore: string;
	diskContent: string;
	document: vscode.TextDocument;
	version: number;
	ownedVersion?: number;
	saved: boolean;
}

function editorText(content: string, eol: vscode.EndOfLine): string {
	// Match VS Code's BOM metadata handling and replacement EOL normalization.
	const text = content.startsWith('\uFEFF') ? content.slice(1) : content;
	return text.replace(/\r\n|\r|\n/g, eol === vscode.EndOfLine.CRLF ? '\r\n' : '\n');
}

async function syncBaseline(filePath: string, owned?: { version: number; text: string }): Promise<void> {
	await vscode.commands.executeCommand('_tars.syncFileBaseline', vscode.Uri.file(filePath), owned);
}

function unchangedBuffer(entry: FileEdit, version: number, text: string): boolean {
	return entry.document.version === version && entry.document.getText() === text;
}

async function rollback(entries: FileEdit[]): Promise<string[]> {
	const failures: string[] = [];
	for (const entry of entries) {
		try {
			if (entry.ownedVersion === undefined || !unchangedBuffer(entry, entry.ownedVersion, entry.content)) {
				throw new Error('buffer changed after the TARS edit; preserved');
			}
			const diskContent = await fs.promises.readFile(entry.filePath, 'utf8');
			// Auto-save can finish for a later entry before the explicit save loop reaches it.
			const saved = entry.saved || (!entry.document.isDirty && diskContent === entry.diskContent);
			if (!saved) {
				// A failed save leaves disk authoritative. Reload, never save stale originals.
				await syncBaseline(entry.filePath, { version: entry.ownedVersion, text: entry.content });
				continue;
			}
			if (entry.document.isDirty || diskContent !== entry.diskContent) {
				throw new Error('disk or buffer changed after saving; preserved');
			}
			await syncBaseline(entry.filePath);
			if (entry.document.isDirty || entry.document.getText() !== entry.content) {
				throw new Error('file changed during rollback preparation; preserved');
			}
			const restore = new vscode.WorkspaceEdit();
			restore.replace(entry.document.uri, new vscode.Range(0, 0, entry.document.lineCount, 0), entry.before);
			if (!await vscode.workspace.applyEdit(restore)) {
				throw new Error('rollback edit rejected');
			}
			const version = entry.document.version;
			if (entry.document.getText() !== entry.before || !await entry.document.save()) {
				if (unchangedBuffer(entry, version, entry.before)) {
					await syncBaseline(entry.filePath, { version, text: entry.before });
				}
				throw new Error('rollback save failed; disk retained');
			}
		} catch (error) {
			failures.push(`${entry.filePath}: ${error}`);
		}
	}
	return failures;
}

/** Refresh saved disk baselines explicitly: invisible documents may not be watched. */
export async function replaceFilesContent(
	replacements: ReadonlyMap<string, string>,
	expectedOriginals?: ReadonlyMap<string, string>,
): Promise<void> {
	const entries: FileEdit[] = [];
	for (const [filePath, replacement] of replacements) {
		await syncBaseline(filePath);
		const document = await vscode.workspace.openTextDocument(vscode.Uri.file(filePath));
		const diskBefore = await fs.promises.readFile(filePath, 'utf8');
		const before = editorText(diskBefore, document.eol);
		const content = editorText(replacement, document.eol);
		const diskContent = (diskBefore.startsWith('\uFEFF') ? '\uFEFF' : '') + content;
		if (document.isDirty || document.getText() !== before ||
			(expectedOriginals?.has(filePath) && expectedOriginals.get(filePath) !== diskBefore)) {
			throw new Error(`File changed while preparing the bulk edit: ${filePath}. No edits applied.`);
		}
		entries.push({ filePath, content, before, diskBefore, diskContent, document, version: document.version, saved: false });
	}
	const workspaceEdit = new vscode.WorkspaceEdit();
	for (const entry of entries) {
		if (entry.document.isDirty || !unchangedBuffer(entry, entry.version, entry.before) ||
			await fs.promises.readFile(entry.filePath, 'utf8') !== entry.diskBefore) {
			throw new Error(`File changed before applying the bulk edit: ${entry.filePath}. No edits applied.`);
		}
		workspaceEdit.replace(entry.document.uri, new vscode.Range(0, 0, entry.document.lineCount, 0), entry.content);
	}
	if (!entries.length) {
		return;
	}
	if (!await vscode.workspace.applyEdit(workspaceEdit)) {
		throw new Error('Workspace rejected the bulk file edit; no files were written.');
	}
	for (const entry of entries) {
		if (entry.document.getText() === entry.content) {
			entry.ownedVersion = entry.document.version;
		}
	}
	try {
		for (const entry of entries) {
			if (entry.ownedVersion === undefined || !unchangedBuffer(entry, entry.ownedVersion, entry.content)) {
				throw new Error(`Buffer changed after applying the bulk edit: ${entry.filePath}`);
			}
			if (entry.document.isDirty && !await entry.document.save()) {
				throw new Error(`Failed to save ${entry.filePath} after applying the bulk edit.`);
			}
			entry.saved = true;
		}
	} catch (error) {
		const failures = await rollback(entries);
		throw new Error(`${error}${failures.length ? `\nRollback incomplete:\n${failures.join('\n')}` : '\nTARS edits rolled back; newer disk content preserved.'}`);
	}
}
