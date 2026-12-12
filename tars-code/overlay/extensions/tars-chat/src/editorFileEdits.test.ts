import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { execFileSync } from 'child_process';
import Module = require('module');

suite('Editor file edit baselines', () => {
	let directory: string;
	let documents: Map<string, any>;
	let saveHook: ((filePath: string) => boolean | Promise<boolean>) | undefined;
	let replace: typeof import('./editorFileEdits').replaceFilesContent;
	let bulkReplace: typeof import('./multiFileBulkStrReplace').toolMultiFileBulkStrReplace;
	let saves: string[];
	let syncs: number;

	setup(() => {
		directory = fs.mkdtempSync(path.join(os.tmpdir(), 'tars-editor-baseline-'));
		documents = new Map();
		saves = [];
		syncs = 0;
		saveHook = undefined;
		const open = async (uri: any) => {
			if (!documents.has(uri.fsPath)) {
				const baseline = fs.readFileSync(uri.fsPath, 'utf8');
				const doc: any = {
					uri, baseline, bom: baseline.startsWith('\uFEFF') ? '\uFEFF' : '',
					eol: baseline.includes('\r\n') ? 2 : 1,
					text: baseline.replace(/^\uFEFF/, ''), version: 1, isDirty: false,
					getText() { return this.text; },
					get lineCount() { return this.text.split('\n').length; },
					async save() {
						saves.push(uri.fsPath);
						if (saveHook && !await saveHook(uri.fsPath)) { return false; }
						if (fs.readFileSync(uri.fsPath, 'utf8') !== this.baseline) { return false; }
						fs.writeFileSync(uri.fsPath, this.bom + this.text);
						this.baseline = this.bom + this.text;
						this.isDirty = false;
						return true;
					},
				};
				documents.set(uri.fsPath, doc);
			}
			return documents.get(uri.fsPath);
		};
		const vscode = {
			EndOfLine: { LF: 1, CRLF: 2 },
			Uri: { file: (fsPath: string) => ({ fsPath }) },
			Range: class {},
			WorkspaceEdit: class {
				edits: any[] = [];
				replace(uri: any, _range: any, text: string) { this.edits.push({ uri, text }); }
			},
			workspace: {
				openTextDocument: open,
				async applyEdit(edit: any) {
					for (const { uri, text } of edit.edits) {
						const doc = await open(uri);
						doc.text = text.replace(/\r\n|\r|\n/g, doc.eol === 2 ? '\r\n' : '\n');
						doc.version++; doc.isDirty = doc.bom + doc.text !== doc.baseline;
					}
					return true;
				},
			},
			commands: {
				async executeCommand(id: string, uri: any, owned?: any) {
					assert.strictEqual(id, '_tars.syncFileBaseline');
					syncs++;
					const doc = await open(uri);
					if (doc.isDirty && (!owned || doc.version !== owned.version || doc.text !== owned.text)) {
						throw new Error('Refusing to discard changed or unsaved user content');
					}
					doc.baseline = fs.readFileSync(uri.fsPath, 'utf8');
					doc.bom = doc.baseline.startsWith('\uFEFF') ? '\uFEFF' : '';
					doc.text = doc.baseline.slice(doc.bom.length);
					doc.eol = doc.text.includes('\r\n') ? 2 : 1;
					doc.version++; doc.isDirty = false;
				},
			},
		};
		const loader = Module as any;
		const original = loader._load;
		const target = require.resolve('./editorFileEdits');
		delete require.cache[target];
		loader._load = function (name: string, ...args: any[]) {
			return name === 'vscode' ? vscode : original.call(this, name, ...args);
		};
		const bulkTarget = require.resolve('./multiFileBulkStrReplace');
		delete require.cache[bulkTarget];
		try {
			replace = require('./editorFileEdits').replaceFilesContent;
			bulkReplace = require('./multiFileBulkStrReplace').toolMultiFileBulkStrReplace;
		}
		finally { loader._load = original; delete require.cache[target]; }
	});

	teardown(() => fs.rmSync(directory, { recursive: true, force: true }));

	function file(name: string, text = 'before'): string {
		const result = path.join(directory, name);
		fs.writeFileSync(result, text);
		return result;
	}

	test('bulk preflight reports independent bad anchors and leaves all files unchanged', async () => {
		execFileSync('git', ['init', '-q'], { cwd: directory });
		const first = file('first.py', 'alpha\n');
		const second = file('second.py', 'beta\n');
		const result = await bulkReplace({ files: [
			{ path: first, edits: [
				{ old_str: 'missing-first', new_str: 'one' },
				{ old_str: 'one', new_str: 'three' },
			] },
			{ path: second, edits: [{ old_str: 'missing-second', new_str: 'two' }] },
		] }, directory);
		assert.match(result, /files\[1\].edits\[1\] old_str not found/);
		assert.doesNotMatch(result, /files\[1\].edits\[2\]/);
		assert.match(result, /files\[2\].edits\[1\] old_str not found/);
		assert.strictEqual(fs.readFileSync(first, 'utf8'), 'alpha\n');
		assert.strictEqual(fs.readFileSync(second, 'utf8'), 'beta\n');
		assert.deepStrictEqual(saves, []);
	});


	test('staged disk changes and dirty user buffers abort without writes', async () => {
		const p = file('file.py');
		await assert.rejects(replace(new Map([[p, 'after']]), new Map([[p, 'stale']])), /preparing/);
		const doc = documents.get(p);
		doc.text = 'user'; doc.version++; doc.isDirty = true;
		await assert.rejects(replace(new Map([[p, 'after']])), /unsaved user content/);
		assert.strictEqual(doc.text, 'user');
		assert.strictEqual(fs.readFileSync(p, 'utf8'), 'before');
		assert.deepStrictEqual(saves, []);
	});


	test('rollback restores a later auto-saved file when the first explicit save fails', async () => {
		const a = file('a.py');
		const b = file('b.py');
		saveHook = async p => {
			if (p !== a) { return true; }
			// Simulate auto-save completing while the first explicit save is pending.
			assert.strictEqual(await documents.get(b).save(), true);
			assert.strictEqual(fs.readFileSync(b, 'utf8'), 'after');
			assert.strictEqual(documents.get(b).isDirty, false);
			return false;
		};
		await assert.rejects(replace(new Map([[a, 'after'], [b, 'after']])), /rolled back/);
		for (const p of [a, b]) {
			assert.strictEqual(fs.readFileSync(p, 'utf8'), 'before');
			assert.strictEqual(documents.get(p).text, 'before');
			assert.strictEqual(documents.get(p).isDirty, false);
		}
		assert.deepStrictEqual(saves, [a, b, b]);
	});


	test('UTF-8 BOM stays metadata through preflight, save and partial auto-save rollback', async () => {
		const a = file('a.py', '\uFEFFbefore');
		const b = file('b.py', '\uFEFFbefore');
		const c = file('c.py', '\uFEFFbefore');
		await replace(new Map([[a, '\uFEFFfirst']]), new Map([[a, '\uFEFFbefore']]));
		assert.strictEqual(fs.readFileSync(a, 'utf8'), '\uFEFFfirst');
		assert.strictEqual(documents.get(a).text, 'first');
		saveHook = async p => {
			if (p !== b) { return true; }
			assert.strictEqual(await documents.get(c).save(), true);
			assert.strictEqual(fs.readFileSync(c, 'utf8'), '\uFEFF');
			return false;
		};
		await assert.rejects(replace(new Map([[a, 'after'], [b, '\uFEFFafter'], [c, '']]),
			new Map([[a, '\uFEFFfirst'], [b, '\uFEFFbefore'], [c, '\uFEFFbefore']])), /rolled back/);
		for (const p of [a, b, c]) {
			const original = p === a ? 'first' : 'before';
			assert.strictEqual(fs.readFileSync(p, 'utf8'), '\uFEFF' + original);
			assert.strictEqual(documents.get(p).text, original);
			assert.strictEqual(documents.get(p).isDirty, false);
		}
		assert.deepStrictEqual(saves, [a, a, b, c, a, c]);
	});


	test('empty input performs no document operations', async () => {
		await replace(new Map());
		assert.strictEqual(syncs, 0);
		assert.deepStrictEqual(saves, []);
	});
});
