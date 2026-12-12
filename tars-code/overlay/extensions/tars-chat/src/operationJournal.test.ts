import * as assert from "assert";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { suite, test } from "mocha";
import { acceptOperation, appendOperationJournal, operationIdentity, operationJournalPath, readOperationJournal } from "./operationJournal";
import { executeBash } from "./toolBashExecution";

suite("operation journal shell execution", () => {
	test("recovers valid lifecycle records and receipts before a torn tail without hiding complete corruption", () => {
		const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "tars-journal-recovery-"));
		const identity = operationIdentity({ sessionId: "recovery", callId: "torn-tail" });
		const journalPath = operationJournalPath(cwd, identity);
		try {
			assert.deepStrictEqual(readOperationJournal(cwd, identity), []);
			acceptOperation(cwd, identity, { tool: "Shell" });
			appendOperationJournal(cwd, identity, "running", { pid: 123 });
			const running = fs.readFileSync(journalPath, "utf8");
			fs.appendFileSync(journalPath, '{"state":"exit"');
			assert.deepStrictEqual(readOperationJournal(cwd, identity).map(record => record.state), ["accepted", "running"]);
			assert.match(acceptOperation(cwd, identity, {} )!, /BLOCKED: operation.*recorded state=running/);
			fs.writeFileSync(journalPath, running);
			appendOperationJournal(cwd, identity, "receipt", { result: "eventual result" });
			const completed = fs.readFileSync(journalPath, "utf8");
			fs.appendFileSync(journalPath, '{"state":"signal"');
			assert.strictEqual(acceptOperation(cwd, identity, {}), "eventual result");
			fs.writeFileSync(journalPath, completed.trimEnd());
			assert.strictEqual(readOperationJournal(cwd, identity).at(-1)?.result, "eventual result");
			for (const corrupt of [completed + '{broken}\n', '{broken}\n' + completed]) {
				fs.writeFileSync(journalPath, corrupt);
				assert.throws(() => readOperationJournal(cwd, identity), SyntaxError);
			}
			fs.writeFileSync(journalPath, "");
			assert.deepStrictEqual(readOperationJournal(cwd, identity), []);
			assert.match(acceptOperation(cwd, identity, {})!, /recorded state=unknown/);
		} finally {
			fs.rmSync(cwd, { recursive: true, force: true });
		}
	});


	test("durably records a long command that outlives a lost acknowledgement", async () => {
		const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "tars-operation-journal-"));
		const metadata = { sessionId: "journal-smoke", callId: `lost-ack-${Date.now()}` };
		const terminal: string[] = [];
		try {
			const execution = executeBash("sleep 1; printf eventual-exit", { timeout_class: "quick" }, cwd, metadata, { write: chunk => terminal.push(chunk) });
			const acknowledgement = await Promise.race([
				execution.then(() => "unexpected completion"),
				new Promise<string>(resolve => setTimeout(() => resolve("acknowledgement lost"), 20)),
			]);
			assert.strictEqual(acknowledgement, "acknowledgement lost");
			assert.strictEqual(readOperationJournal(cwd, metadata).at(-1)?.state, "running");
			const duplicate = await executeBash("printf duplicate", { timeout_class: "quick" }, cwd, metadata, { write: () => undefined });
			assert.match(duplicate, /BLOCKED: operation/);
			const result = await execution;
			assert.match(result, /eventual-exit/);
			assert.ok(terminal.join("").includes("[exit 0]"));
			const states = readOperationJournal(cwd, metadata).map(record => record.state);
			assert.deepStrictEqual(states.slice(0, 3), ["accepted", "launch", "running"]);
			assert.ok(states.includes("exit"));
			assert.strictEqual(await executeBash("printf duplicate", {}, cwd, metadata, { write: () => undefined }), result);
			assert.strictEqual(readOperationJournal(cwd, metadata).filter(record => record.state === "launch").length, 1);
		} finally {
			fs.rmSync(cwd, { recursive: true, force: true });
		}
	});
});
