import * as assert from "assert";
import { createHash } from "crypto";
import { suite, test } from "mocha";

import { toolGetPullRequestFile } from "./pullRequestFileTool";

suite("pinned pull request file", () => {
	test("rejects an unsafe or unpinned source read", async () => {
		const revision = "a".repeat(40);
		await assert.rejects(toolGetPullRequestFile({
			pr: "https://github.com/acme/widgets/pull/42", revision,
			path: "../secret", start_line: 1,
		}, process.cwd()), /repository-relative/);
		await assert.rejects(toolGetPullRequestFile({
			pr: "https://github.com/acme/widgets/pull/42", revision: "main",
			path: "src/load.js", start_line: 1,
		}, process.cwd()), /full lowercase commit SHA/);
	});

	test("executes a revision-pinned read through the remote leaf", async () => {
		const revision = "a".repeat(40);
		const body = Buffer.from("const rows = payload.rows;\n");
		const blob = createHash("sha1").update(`blob ${body.length}\0`).update(body).digest("hex");
		const commands: string[][] = [];
		const ghModule = require("./pullRequestGh") as typeof import("./pullRequestGh");
		const originalGh = ghModule.pullRequestGh;
		ghModule.pullRequestGh = (() => async (argv: string[]) => {
			commands.push(argv);
			return JSON.stringify({
				type: "file", path: "src/load.js", encoding: "base64",
				content: body.toString("base64"), sha: blob,
			});
		}) as typeof originalGh;
		try {
			const result = JSON.parse(await toolGetPullRequestFile({
				pr: "https://github.com/acme/widgets/pull/42", revision,
				path: "src/load.js", start_line: 1, end_line: 10,
			}, process.cwd()));
			assert.match(result.content, /1\|const rows = payload\.rows;/);
			assert.strictEqual(result.blob_sha, blob);
			assert.strictEqual(commands.length, 1);
			assert.match(commands[0][1], new RegExp(`contents/src/load\\.js\\?ref=${revision}$`));
			const Module = require("module") as { _load: (name: string, parent: unknown, isMain: boolean) => unknown };
			const load = Module._load;
			Module._load = function (name, parent, isMain) {
				return name === "vscode" ? {
					EventEmitter: class { event = () => ({ dispose: () => undefined }); fire() { } },
					window: { createTerminal: () => ({ show: () => undefined }),
						onDidCloseTerminal: () => ({ dispose: () => undefined }) },
				} : load.call(this, name, parent, isMain);
			};
			let execute: typeof import("./toolExecutor").executeToolBatchLocally;
			try { execute = (require("./toolExecutor") as typeof import("./toolExecutor")).executeToolBatchLocally; }
			finally { Module._load = load; }
			const [receipt] = await execute([{
				call_id: "pinned", name: "GetPullRequestFile",
				args: { pr: "https://github.com/acme/widgets/pull/42", revision,
					path: "src/load.js", start_line: 1, end_line: 10 },
			}], process.cwd());
			assert.strictEqual(JSON.parse(receipt.content).revision, revision);
			assert.strictEqual(commands.length, 2);
		} finally {
			ghModule.pullRequestGh = originalGh;
		}
	});
});
