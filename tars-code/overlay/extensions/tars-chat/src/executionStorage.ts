/* Storage owned by the executor, separate from user artifacts and acceptance records. */
import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";
import { assertSafeExecutionArtifactPath } from "./executionPolicy";

export const RECOVERY_RESERVE_BYTES = 1024 * 1024;
export const JOURNAL_HEADROOM_BYTES = 4 * RECOVERY_RESERVE_BYTES;
const RESERVE_HEADER = Buffer.from("TARS execution recovery reserve v1\n", "utf8");

function reservePath(root: string): string {
	const canonicalRoot = fs.realpathSync.native(root);
	const directory = path.join(canonicalRoot, ".tars", "operations");
	assertSafeExecutionArtifactPath(canonicalRoot, directory);
	return path.join(directory, ".recovery-reserve");
}

export function availableStorageBytes(root: string): number {
	const info = fs.statfsSync(root);
	return info.bavail * info.bsize;
}

export function releaseRecoveryReserve(root: string): number {
	const filename = reservePath(root);
	const stat = fs.lstatSync(filename, { throwIfNoEntry: false });
	if (!stat) { return 0; }
	if (!stat.isFile() || stat.isSymbolicLink() || stat.nlink !== 1 || stat.size !== RECOVERY_RESERVE_BYTES) {
		throw new Error("Recovery reserve is not a private executor-owned file; left untouched.");
	}
	const fd = fs.openSync(filename, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
	try {
		const header = Buffer.alloc(RESERVE_HEADER.length);
		fs.readSync(fd, header, 0, header.length, 0);
		const current = fs.fstatSync(fd);
		if (!header.equals(RESERVE_HEADER) || current.ino !== stat.ino || current.dev !== stat.dev
			|| current.nlink !== 1 || current.size !== RECOVERY_RESERVE_BYTES) {
			throw new Error("Recovery reserve identity changed; left untouched.");
		}
	} finally { fs.closeSync(fd); }
	const current = fs.lstatSync(reservePath(root), { throwIfNoEntry: false });
	if (!current || current.ino !== stat.ino || current.dev !== stat.dev || current.isSymbolicLink()) {
		throw new Error("Recovery reserve identity changed; left untouched.");
	}
	fs.unlinkSync(filename);
	return stat.size;
}

export function prepareExecutionStorage(root: string): { availableBytes: number; releasedBytes: number } {
	const filename = reservePath(root);
	const availableBytes = availableStorageBytes(root);
	if (availableBytes < JOURNAL_HEADROOM_BYTES) {
		const releasedBytes = releaseRecoveryReserve(root);
		return { availableBytes: availableStorageBytes(root), releasedBytes };
	}
	// Replenish only when there is room for both recovery and routine output.
	if (availableBytes >= 32 * RECOVERY_RESERVE_BYTES && !fs.existsSync(filename)) {
		fs.mkdirSync(path.dirname(filename), { recursive: true });
		let fd: number;
		try { fd = fs.openSync(filename, "wx", 0o600); }
		catch (error) {
			if ((error as NodeJS.ErrnoException).code === "EEXIST") {
				return { availableBytes, releasedBytes: 0 };
			}
			throw error;
		}
		try {
			const data = crypto.randomBytes(RECOVERY_RESERVE_BYTES);
			RESERVE_HEADER.copy(data);
			fs.writeFileSync(fd, data);
			fs.fsyncSync(fd);
		} catch (error) {
			// This file contains only expendable reserve bytes, never an accepted operation.
			fs.unlinkSync(filename);
			throw error;
		} finally { fs.closeSync(fd); }
	}
	return { availableBytes, releasedBytes: 0 };
}

export function storedOutputLimit(root: string): number {
	const configured = process.env.TARS_SHELL_OUTPUT_MAX_BYTES;
	const limit = configured === undefined ? 32 * 1024 * 1024 : Number(configured);
	if (!Number.isSafeInteger(limit) || limit < 0) {
		throw new Error("TARS_SHELL_OUTPUT_MAX_BYTES must be a nonnegative integer.");
	}
	return Math.min(limit, Math.max(0, availableStorageBytes(root) - JOURNAL_HEADROOM_BYTES));
}
