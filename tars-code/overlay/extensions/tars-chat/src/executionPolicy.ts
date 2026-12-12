/* Extension-host startup policy. Workspace configuration and later env changes are not authority. */
import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";
import { githubEnvPolicy, githubEnvProfile, githubTools } from './githubExecutionProfile';

export interface ExecutionPolicy { security: "deny" | "allowlist" | "full"; ask: "off" | "on-miss" | "always"; }
export interface StartupExecutionPolicy { configured: boolean; policy?: Readonly<ExecutionPolicy>; invalid?: boolean; }

export function parseStartupExecutionPolicy(raw: string | undefined): Readonly<StartupExecutionPolicy> {
  if (raw === undefined) return Object.freeze({ configured: false });
  try {
    // Deliberately narrow JSON grammar also rejects duplicate/escaped keys and extra fields.
    const field = '"(?:security|ask)"\\s*:\\s*"(?:deny|allowlist|full|off|on-miss|always)"';
    if (!new RegExp(`^\\s*\\{\\s*${field}\\s*,\\s*${field}\\s*\\}\\s*$`).test(raw)) throw new Error("Invalid policy JSON");
    const value = JSON.parse(raw) as ExecutionPolicy;
    if (!['deny', 'allowlist', 'full'].includes(value.security) || !['off', 'on-miss', 'always'].includes(value.ask)
      || Object.keys(value).length !== 2) throw new Error("Invalid policy fields");
    return Object.freeze({ configured: true, policy: Object.freeze({ security: value.security, ask: value.ask }) });
  } catch {
    return Object.freeze({ configured: true, policy: Object.freeze({ security: "deny", ask: "off" } as const), invalid: true });
  }
}

// Captured on module evaluation, before activation and workspace environment loading.
export const startupExecutionPolicy = parseStartupExecutionPolicy(process.env.TARS_EXECUTION_POLICY);
export function executionPolicyStartupEnvelope(): string {
  return JSON.stringify(startupExecutionPolicy.configured
    ? { configured: true, policy: startupExecutionPolicy.policy } : { configured: false });
}
export function assertValidStartupPolicy(): void {
  if (startupExecutionPolicy.invalid) throw new Error("BLOCKED: invalid TARS_EXECUTION_POLICY startup policy");
}

export function canonicalJson(value: unknown): string {
  if (value === null || typeof value === "string" || typeof value === "boolean") return JSON.stringify(value);
  if (typeof value === "number" && Number.isFinite(value)) return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${canonicalJson((value as Record<string, unknown>)[key])}`).join(',')}}`;
  }
  throw new Error("BLOCKED: non-JSON execution manifest");
}
export function executionDigest(value: unknown): string {
  return crypto.createHash("sha256").update(canonicalJson(value)).digest("hex");
}
export function canonicalLocalDirectory(value: string): string {
  if (!path.isAbsolute(value) || value.includes('\0')) throw new Error("BLOCKED: execution directory must be absolute");
  const canonical = fs.realpathSync.native(value);
  if (!fs.statSync(canonical).isDirectory()) throw new Error("BLOCKED: execution directory is not a directory");
  return canonical;
}
export function assertContainedDirectory(root: string, cwd: string): void {
  const relative = path.relative(root, cwd);
  if (relative === '..' || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) throw new Error("BLOCKED: execution cwd escapes repository root");
}

export interface ExecutionDescriptor {
  version: 1;
  owner_id: string;
  session_id: string;
  visible_session_id: string;
  call_id: string;
  tool: string;
  args: Record<string, unknown>;
  source_turn_uid: string;
  turn_id: number;
  repository_id: string;
  context_id: string;
  context_epoch: string | number;
  executor_id: string;
  local_root: string;
  local_cwd: string;
  policy_revision: string;
  manifest_digest: string;
  expires_at: number;
  execution: { kind: "argv" | "shell" | "tool"; executable: string | null; argv: string[]; timeout_seconds: number; env_profile: string; env_digest: string; };
}
export interface ExecutorContext {
  origin: string; owner_id: string; session_id: string; visible_session_id: string; executor_id: string;
  repository_id: string; local_root: string; local_cwd: string; policy_revision: string;
  context_id: string; context_epoch: string | number; expires_at: number;
}
export interface ExecutionAuthorization {
  descriptor: Readonly<ExecutionDescriptor>;
  context: Readonly<ExecutorContext>;
  policy: Readonly<ExecutionPolicy>;
  lease: { token: string; expires_at: number };
  origin: string;
  assertCurrent?: () => void;
  refresh?: () => Promise<void>;
}

export function descriptorIdentity(descriptor: Readonly<ExecutionDescriptor>): string {
  const { expires_at: _expiry, ...manifest } = descriptor;
  return executionDigest(manifest);
}

export const executionEnvironment = Object.freeze({
  PATH: "/usr/bin:/bin", LANG: "C", LC_ALL: "C", HOME: "/nonexistent", GIT_CONFIG_NOSYSTEM: "1",
  GIT_CONFIG_GLOBAL: "/dev/null", GIT_OPTIONAL_LOCKS: "0", GIT_TERMINAL_PROMPT: "0", GIT_PAGER: "cat", PAGER: "cat",
});
const GIT_PREFIX = ["/usr/bin/git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
  "-c", "core.pager=cat", "-c", "diff.external=", "-c", "log.showSignature=false", "--no-pager"];
const READ_TOOLS = new Set(["Read", "ViewImage", "GetPullRequestSnapshot", "GetPullRequestFile", "GetPullRequestReviewHistory", "FileOutline", "Grep", "Glob", "ReadSkill", "RequestToolPack", "GetUsageStats", "AskQuestion"]);

export function canonicalOperand(value: string, cwd: string, root: string): string {
  let candidate = path.resolve(cwd, value);
  const missing: string[] = [];
  while (!fs.existsSync(candidate) && !fs.lstatSync(candidate, { throwIfNoEntry: false })) {
    const parent = path.dirname(candidate);
    if (parent === candidate) throw new Error("BLOCKED: invalid operand");
    missing.unshift(path.basename(candidate)); candidate = parent;
  }
  const resolved = path.join(fs.realpathSync.native(candidate), ...missing);
  assertContainedDirectory(root, resolved);
  return resolved;
}
export function compileReadonlyCommand(command: unknown, cwd: string, root: string): string[] | undefined {
  if (typeof command !== "string" || command.length > 4096 || /[\n\r\0;$`|&<>\\\\*?{}\[\]~!]/.test(command)) return undefined;
  const tokens: string[] = [];
  let token = "", quote = "", started = false;
  for (const char of command) {
    if (quote) { if (char === quote) quote = ""; else token += char; started = true; }
    else if (char === "'" || char === '"') { quote = char; started = true; }
    else if (/\s/.test(char)) { if (started) { tokens.push(token); token = ""; started = false; } }
    else { token += char; started = true; }
  }
  if (quote) return undefined;
  if (started) tokens.push(token);
  if (!tokens.length || tokens.length > 32 || tokens.some(value => !/^[A-Za-z0-9_./:@%+,= -]+$/.test(value))) return undefined;
  const [commandName, ...rest] = tokens;
  try {
    if (commandName === "pwd" && (!rest.length || canonicalJson(rest) === '["-P"]')) return ["/bin/pwd", "-P"];
    if (commandName === "ls") {
      const flags: string[] = [];
      while (["-a", "-l", "-la", "-al", "-1"].includes(rest[0])) flags.push(rest.shift()!);
      if (rest.length > 8 || rest.some(value => value.startsWith("-"))) return undefined;
      return ["/bin/ls", ...flags, "--", ...(rest.length ? rest : ["."]).map(value => canonicalOperand(value, cwd, root))];
    }
    if (["head", "tail"].includes(commandName)) {
      if (rest.length < 3 || rest.length > 6 || rest[0] !== "-n" || !/^\d+$/.test(rest[1])
        || Number(rest[1]) < 1 || Number(rest[1]) > 200 || rest.slice(2).some(value => value.startsWith("-"))) return undefined;
      return [`/usr/bin/${commandName}`, "-n", String(Number(rest[1])), ...rest.slice(2).map(value => canonicalOperand(value, cwd, root))];
    }
    if (commandName === "git") {
      if (cwd !== root || canonicalLocalDirectory(root) !== root) return undefined;
      const gitDirectory = path.join(root, '.git');
      const marker = fs.lstatSync(gitDirectory, { throwIfNoEntry: false });
      if (!marker?.isDirectory() || marker.isSymbolicLink() || fs.realpathSync.native(gitDirectory) !== gitDirectory) return undefined;
      const prefix = [...GIT_PREFIX, `--git-dir=${gitDirectory}`, `--work-tree=${root}`];
      if ([['status', '--short'], ['status', '--short', '--branch'], ['rev-parse', '--show-toplevel'], ['rev-parse', '--abbrev-ref', 'HEAD']]
        .some(value => canonicalJson(value) === canonicalJson(rest))) return [...prefix, ...rest];
      if (rest.length === 5 && rest[0] === 'log' && rest[1] === '-n' && /^\d+$/.test(rest[2]) && Number(rest[2]) >= 1
        && Number(rest[2]) <= 50 && rest[3] === '--oneline' && rest[4] === '--no-decorate') return [...prefix, ...rest];
    }
  } catch { return undefined; }
  return undefined;
}

export function validateExecutionAuthorization(auth: ExecutionAuthorization, call: { call_id: string; name: string; args: Record<string, unknown> }, root: string): void {
  assertValidStartupPolicy();
  auth.assertCurrent?.();
  const d = auth.descriptor, c = auth.context;
  if (auth.origin !== c.origin || !auth.lease.token || !Number.isFinite(auth.lease.expires_at) || auth.lease.expires_at * 1000 <= Date.now()
    || !Number.isFinite(d.expires_at) || c.expires_at * 1000 <= Date.now()) throw new Error("BLOCKED: expired or foreign execution lease");
  if (!d || typeof d !== 'object' || !d.args || typeof d.args !== 'object' || Array.isArray(d.args)) throw new Error('BLOCKED: invalid execution descriptor');
  if (['owner_id', 'session_id', 'visible_session_id', 'call_id', 'tool', 'source_turn_uid', 'repository_id', 'context_id', 'executor_id', 'local_root', 'local_cwd', 'policy_revision', 'manifest_digest']
    .some(key => typeof d[key as keyof ExecutionDescriptor] !== 'string' || !d[key as keyof ExecutionDescriptor])) throw new Error('BLOCKED: invalid execution descriptor identity');
  if (d.version !== 1 || !d.source_turn_uid || !Number.isSafeInteger(d.turn_id) || !(typeof d.context_epoch === 'string' && /^[A-Za-z0-9_-]+$/.test(d.context_epoch) || Number.isSafeInteger(d.context_epoch))
    || d.call_id !== call.call_id || d.tool !== call.name || canonicalJson(d.args) !== canonicalJson(call.args)) throw new Error("BLOCKED: execution descriptor call mismatch");
  for (const key of ['owner_id', 'session_id', 'visible_session_id', 'executor_id', 'repository_id', 'context_id', 'context_epoch', 'policy_revision', 'local_root'] as const) {
    if (d[key] !== c[key]) throw new Error(`BLOCKED: execution descriptor context mismatch: ${key}`);
  }
  if (canonicalLocalDirectory(root) !== d.local_root || canonicalLocalDirectory(d.local_root) !== d.local_root
    || canonicalLocalDirectory(d.local_cwd) !== d.local_cwd) throw new Error("BLOCKED: execution directory changed");
  assertContainedDirectory(d.local_root, d.local_cwd);
  if (d.args._execution_cwd !== undefined && canonicalOperand(String(d.args._execution_cwd), d.local_root, d.local_root) !== d.local_cwd) throw new Error("BLOCKED: unbound execution cwd");
  const { manifest_digest, expires_at: _expiry, ...manifest } = d;
  if (executionDigest(manifest) !== manifest_digest) throw new Error("BLOCKED: execution manifest digest mismatch");
  for (const key of ['env', 'environment', 'stdin', 'shell', 'executable']) if (d.args[key] !== undefined) throw new Error('BLOCKED: model-supplied execution profile');
  const e = d.execution;
  const github = githubTools.has(d.tool);
  if (!e || e.env_profile !== (github ? githubEnvProfile : 'tars-minimal-v1')
    || e.env_digest !== executionDigest(github ? githubEnvPolicy : executionEnvironment)
    || !Number.isInteger(e.timeout_seconds) || e.timeout_seconds < 1 || e.timeout_seconds > 3600
    || !Array.isArray(e.argv) || e.argv.some(value => typeof value !== 'string' || value.includes('\0'))) throw new Error("BLOCKED: invalid execution profile");
  let baseline = github ? 120 : d.tool === 'Shell' || d.tool === 'ReadLints' ? 300 : 60;
  if (d.args.timeout_class !== undefined) {
    const classes: Record<string, number> = { quick: 30, normal: 60, validation: 300, long: 900 };
    const cls = classes[String(d.args.timeout_class)];
    if (!cls) throw new Error("BLOCKED: invalid timeout class");
    baseline = cls;
  }
  const explicit = d.args.timeout_seconds ?? baseline;
  if (!Number.isInteger(explicit) || Number(explicit) < 1 || Number(explicit) > 3600) throw new Error("BLOCKED: invalid argument timeout");
  const timeout = Number(explicit);
  let readonly = READ_TOOLS.has(d.tool);
  if (d.tool === 'Shell') {
    if (typeof d.args.command !== 'string' || !d.args.command.trim() || d.args.command.includes('\0')) throw new Error('BLOCKED: invalid shell command');
    if (d.args.approval_required !== undefined && typeof d.args.approval_required !== 'boolean') throw new Error('BLOCKED: invalid approval decision');
    const argv = compileReadonlyCommand(d.args.command, d.local_cwd, d.local_root);
    readonly = !!argv;
    const expected = argv ?? ['/bin/sh', '-c', d.args.command];
    if (e.kind !== (argv ? 'argv' : 'shell') || e.executable !== expected[0] || canonicalJson(e.argv) !== canonicalJson(expected)
      || e.timeout_seconds !== (argv ? Math.min(Number(timeout), 30) : timeout)) throw new Error("BLOCKED: shell execution does not match approved manifest");
  } else if (d.tool === 'CheckoutCommand') {
    if (e.kind !== 'argv' || !e.executable || !path.isAbsolute(e.executable) || e.argv[0] !== e.executable
      || canonicalJson(e.argv) !== canonicalJson(d.args.argv) || e.timeout_seconds !== timeout) throw new Error("BLOCKED: checkout execution does not match approved manifest");
  } else if (e.kind !== 'tool' || e.executable !== null || e.argv.length || e.timeout_seconds !== timeout) throw new Error("BLOCKED: unexpected tool execution profile");
  if (!new Set(['Shell', 'CheckoutCommand', 'Read', 'ViewImage', 'Write', 'Delete', 'MultiFileBulkStrReplace', 'FileOutline', 'Grep', 'Glob', 'AskQuestion', 'ReadLints', 'GetPullRequestSnapshot', 'GetPullRequestFile', 'GetPullRequestReviewHistory']).has(d.tool)) throw new Error(`BLOCKED: ${d.tool} has no pinned IDE implementation`);
  if (d.args._execution_cwd !== undefined && d.tool !== 'CheckoutCommand') throw new Error('BLOCKED: model-supplied execution cwd');
  if (d.tool === 'Glob' && (typeof d.args.pattern !== 'string' || !d.args.pattern || path.isAbsolute(d.args.pattern)
    || d.args.pattern.split('/').includes('..') || /[\0\r\n;$`|&<>\\\\{}\[\]~!]/.test(d.args.pattern))) throw new Error('BLOCKED: unsafe glob pattern');
  if (d.tool === 'Grep') throw new Error('BLOCKED: Grep has no pinned IDE subprocess execution profile');
  if (d.tool === 'ReadLints') throw new Error("BLOCKED: ReadLints executes workspace linter configuration and has no pinned execution profile");
  if (startupExecutionPolicy.configured && (auth.policy.security !== startupExecutionPolicy.policy?.security || auth.policy.ask !== startupExecutionPolicy.policy?.ask
    || d.policy_revision !== executionDigest({ version: 1, configured: true, ...startupExecutionPolicy.policy, invalid: false }))) throw new Error('BLOCKED: local startup policy mismatch');
  if (auth.policy.security === 'deny' || (auth.policy.security === 'allowlist' && auth.policy.ask === 'off' && !readonly)) throw new Error("BLOCKED: execution denied by startup policy");
  if (d.tool !== 'GetPullRequestFile') {
    for (const key of ['path', 'file_path'] as const) if (d.args[key] !== undefined) canonicalOperand(String(d.args[key]), d.local_cwd, d.local_root);
  }
  if (d.tool === 'MultiFileBulkStrReplace') {
    if (!Array.isArray(d.args.files)) throw new Error('BLOCKED: invalid file edit manifest');
    for (const entry of d.args.files) {
      if (!entry || typeof entry !== 'object') throw new Error('BLOCKED: invalid file edit entry');
      const file = entry as Record<string, unknown>;
      canonicalOperand(String(file.path ?? file.file_path ?? ''), d.local_cwd, d.local_root);
    }
  }
  assertSafeExecutionArtifactPath(d.local_root, path.join(d.local_root, '.tars', 'operations'));
  if (d.tool === 'Shell') {
    const command = String(d.args.command);
    if (/(?:^|[;&|\n])\s*sleep\s+(?:(?:[1-9]\d{2,}|[6-9]\d)(?:\.\d+)?s?|\d+(?:\.\d+)?[mhd])\b/im.test(command)
      || /\b(?:while|until)\b[\s\S]{0,800}?\bsleep\b/i.test(command)) throw new Error('BLOCKED: foreground sleep polling is not allowed');
    assertSafeExecutionArtifactPath(d.local_root, path.join(d.local_root, '.tars', 'shell-output'));
  }
}

export function assertSafeExecutionArtifactPath(root: string, directory: string): void {
  assertContainedDirectory(root, directory);
  let current = root;
  for (const part of path.relative(root, directory).split(path.sep).filter(Boolean)) {
    current = path.join(current, part);
    const stat = fs.lstatSync(current, { throwIfNoEntry: false });
    if (stat && (!stat.isDirectory() || stat.isSymbolicLink())) throw new Error('BLOCKED: execution journal/log directory is not a local directory');
  }
}

export function immutableDescriptor(value: unknown): Readonly<ExecutionDescriptor> {
  const cloned = JSON.parse(JSON.stringify(value)) as ExecutionDescriptor;
  const freeze = (item: unknown): void => {
    if (item && typeof item === 'object') { for (const child of Object.values(item)) freeze(child); Object.freeze(item); }
  };
  freeze(cloned);
  return cloned;
}
