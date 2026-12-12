import * as assert from "assert";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { toolCheckoutCommand } from "./checkoutCommandTool";
import { activeShellStatusForSession, killActiveProcessGroupsForSession, killAllActiveProcessGroups } from "./shellProcessRegistry";

suite("checkout command transport", () => {


	for (const [scope, descendant] of [["session", false], ["all", false], ["session", true], ["all", true]] as const) {
		test(`${scope} cancellation force-kills a SIGTERM-resistant ${descendant ? "descendant after leader exit" : "command"}`, async function () {
			this.timeout(8000);
			const directory = fs.mkdtempSync(path.join(os.tmpdir(), "checkout-cancel-"));
			const ready = path.join(directory, "ready");
			const sessionId = `checkout-resistant-${scope}-${descendant}-${Date.now()}`;
			const childProgram = "process.on('SIGTERM', () => {}); require('fs').writeFileSync(process.argv[1], String(process.pid)); setInterval(() => {}, 1000)";
			const leaderProgram = "require('child_process').spawn(process.execPath, ['-e', process.argv[1], process.argv[2]], { stdio: 'ignore' }); setInterval(() => {}, 1000)";
			const result = toolCheckoutCommand({
				argv: descendant ? [process.execPath, "-e", leaderProgram, childProgram, ready]
					: [process.execPath, "-e", childProgram, ready],
				timeout_seconds: 5,
			}, process.cwd(), { sessionId, callId: "cancel" });
			const pid = activeShellStatusForSession(sessionId)[0].pid!;
			try {
				const deadline = Date.now() + 3000;
				while (!fs.existsSync(ready) && Date.now() < deadline) {
					await new Promise(resolve => setTimeout(resolve, 10));
				}
				assert.ok(fs.existsSync(ready), "child installed its SIGTERM handler");
				const childPid = Number(fs.readFileSync(ready, "utf8"));
				assert.strictEqual(killActiveProcessGroupsForSession(" "), 0);
				if (scope === "session") {
					assert.strictEqual(killActiveProcessGroupsForSession(sessionId), 1);
				} else {
					killAllActiveProcessGroups();
				}
				assert.strictEqual(activeShellStatusForSession(sessionId).length, 1);
				assert.strictEqual(killActiveProcessGroupsForSession(sessionId), 0);
				const receipt = JSON.parse(await result);
				assert.notStrictEqual(receipt.returncode, 0);
				assert.match(receipt.stderr, descendant ? /Terminated by SIGTERM/ : /Terminated by SIGKILL/);
				assert.doesNotMatch(receipt.stderr, /timed out/);
				if (descendant) {
					assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
					assert.strictEqual(activeShellStatusForSession(sessionId).length, 1, "track descendants after leader close");
					assert.strictEqual(killActiveProcessGroupsForSession(sessionId), 0, "do not restart the grace period");
				}
				const killDeadline = Date.now() + 3000;
				let alive = true;
				while (alive && Date.now() < killDeadline) {
					try { process.kill(childPid, 0); } catch (error) {
						if ((error as NodeJS.ErrnoException).code !== "ESRCH") { throw error; }
						alive = false;
					}
					if (alive) { await new Promise(resolve => setTimeout(resolve, 10)); }
				}
				assert.strictEqual(alive, false, "SIGTERM-resistant process was force-killed");
				assert.deepStrictEqual(activeShellStatusForSession(sessionId), []);
				assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
			} finally {
				try { process.kill(-pid, "SIGKILL"); } catch (error) {
					if ((error as NodeJS.ErrnoException).code !== "ESRCH") { throw error; }
				}
				await result;
				fs.rmSync(directory, { recursive: true, force: true });
			}
		});
	}

});
