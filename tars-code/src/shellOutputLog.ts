/* Keep live recovery output; retire duplicate logs only after a durable terminal receipt. */
import * as fs from "fs";
import * as path from "path";
import { createHash } from "crypto";

export class ShellOutputLog {
	private stream: fs.WriteStream | undefined;
	private storedBytes = 0;
	private paused = false;
	private identity: fs.Stats | undefined;
	private readonly digest = createHash("sha256");
	private totalBytes = 0;
	error: string | undefined;
	truncated = false;

	constructor(
		readonly filename: string,
		private readonly limit: number,
		private readonly pause: () => void,
		private readonly resume: () => void,
	) {}

	write(buf: Buffer): void {
		this.digest.update(buf);
		this.totalBytes += buf.length;
		if (this.error) return;
		if (!this.stream) {
			try {
				fs.mkdirSync(path.dirname(this.filename), { recursive: true });
				this.stream = fs.createWriteStream(this.filename, { flags: "wx", mode: 0o600 });
			} catch (error) {
				this.error = String(error);
				return;
			}
			this.stream.once("open", fd => {
				try { this.identity = fs.fstatSync(fd); }
				catch (error) { this.error = String(error); }
			});
			this.stream.on("error", error => {
				this.error = error.message;
				if (this.paused) { this.paused = false; this.resume(); }
			});
		}
		this.append(buf);
	}

	private append(buf: Buffer): void {
		const retained = buf.subarray(0, Math.max(0, this.limit - this.storedBytes));
		this.storedBytes += retained.length;
		this.truncated ||= retained.length < buf.length;
		if (retained.length && !this.stream!.write(retained) && !this.paused) {
			this.paused = true;
			this.pause();
			this.stream!.once("drain", () => {
				if (this.paused) { this.paused = false; this.resume(); }
			});
		}
	}

	async finish(): Promise<void> {
		const stream = this.stream;
		if (!stream || stream.closed) return;
		await new Promise<void>(resolve => {
			stream.once("close", resolve);
			stream.end();
		});
	}

	matchesText(text: string): boolean {
		return !this.error && !this.truncated && Buffer.byteLength(text, "utf8") === this.totalBytes
			&& createHash("sha256").update(text, "utf8").digest("hex") === this.digest.copy().digest("hex");
	}

	releaseInlineCopy(): void {
		if (!this.identity || this.error || this.truncated || !this.stream?.closed) return;
		const current = fs.lstatSync(this.filename, { throwIfNoEntry: false });
		if (!current) return;
		if (!current.isFile() || current.isSymbolicLink() || current.nlink !== 1
			|| current.dev !== this.identity.dev || current.ino !== this.identity.ino
			|| current.size !== this.storedBytes) {
			throw new Error("Output log changed; retained instead of removing it");
		}
		const digest = createHash("sha256").update(fs.readFileSync(this.filename)).digest("hex");
		const after = fs.lstatSync(this.filename);
		if (digest !== this.digest.copy().digest("hex") || !after.isFile() || after.nlink !== 1
			|| after.dev !== current.dev || after.ino !== current.ino || after.size !== current.size
			|| after.mtimeMs !== current.mtimeMs || after.ctimeMs !== current.ctimeMs) {
			throw new Error("Output log changed during cleanup; retained");
		}
		fs.unlinkSync(this.filename);
	}
}
