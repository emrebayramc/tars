/* Repository file access includes Git-registered sibling worktrees, never arbitrary paths. */
import * as fs from "fs";
import * as path from "path";

export class OutsideRepositoryError extends Error {}

function within(root: string, candidate: string): boolean {
	return candidate === root || candidate.startsWith(`${root}${path.sep}`);
}

function canonicalCandidate(candidate: string): string {
	const suffix: string[] = [];
	let ancestor = candidate;
	while (!fs.existsSync(ancestor) && !fs.lstatSync(ancestor, { throwIfNoEntry: false })) {
		const parent = path.dirname(ancestor);
		if (parent === ancestor) {
			throw new Error(`No existing ancestor for ${candidate}`);
		}
		suffix.unshift(path.basename(ancestor));
		ancestor = parent;
	}
	return path.join(fs.realpathSync.native(ancestor), ...suffix);
}

function gitDirectory(root: string): string | undefined {
	const marker = path.join(root, ".git");
	if (!fs.existsSync(marker)) {
		return undefined;
	}
	if (fs.statSync(marker).isDirectory()) {
		return fs.realpathSync.native(marker);
	}
	const text = fs.readFileSync(marker, "utf8").trim();
	return text.startsWith("gitdir: ")
		? fs.realpathSync.native(path.resolve(root, text.slice(8))) : undefined;
}

function registeredRoots(repositoryRoot: string): string[] {
	let root = repositoryRoot;
	let gitDir: string | undefined;
	while (!(gitDir = gitDirectory(root))) {
		const parent = path.dirname(root);
		if (root === parent) {
			return [];
		}
		root = parent;
	}
	const commonFile = path.join(gitDir, "commondir");
	const common = fs.existsSync(commonFile)
		? fs.realpathSync.native(path.resolve(gitDir, fs.readFileSync(commonFile, "utf8").trim()))
		: gitDir;
	const roots: string[] = [];
	const primary = path.dirname(common);
	if (path.basename(common) === ".git" && gitDirectory(primary) === common) {
		roots.push(fs.realpathSync.native(primary));
	}
	const registry = path.join(common, "worktrees");
	if (fs.existsSync(registry)) {
		for (const entry of fs.readdirSync(registry)) {
			const adminPath = path.join(registry, entry);
			if (!fs.statSync(adminPath, { throwIfNoEntry: false })?.isDirectory()) {
				continue;
			}
			const admin = fs.realpathSync.native(adminPath);
			const pointer = path.join(admin, "gitdir");
			if (!fs.existsSync(pointer)) {
				continue;
			}
			const marker = fs.readFileSync(pointer, "utf8").trim();
			if (!path.isAbsolute(marker) || !fs.existsSync(marker)) {
				continue; // Pruned/missing worktrees are not access grants.
			}
			const worktree = fs.realpathSync.native(path.dirname(marker));
			if (gitDirectory(worktree) === admin) {
				roots.push(worktree);
			}
		}
	}
	return roots;
}

export function resolveRepositoryFilePath(filePath: string, cwd: string): string {
	const repositoryRoot = fs.realpathSync.native(cwd);
	if (!fs.statSync(repositoryRoot).isDirectory()) {
		throw new Error(`Repository root is not a directory: ${cwd}`);
	}
	const resolved = path.resolve(repositoryRoot, filePath);
	const canonical = canonicalCandidate(resolved);
	const roots = within(repositoryRoot, resolved) ? [repositoryRoot] : registeredRoots(repositoryRoot);
	if (!roots.some(root => within(root, canonical))) {
		throw new OutsideRepositoryError(`Path is outside the active repository or its registered worktrees: ${filePath}`);
	}
	return canonical;
}
