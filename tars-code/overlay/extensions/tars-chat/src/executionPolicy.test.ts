import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { parseStartupExecutionPolicy, compileReadonlyCommand, executionDigest, executionEnvironment,
  immutableDescriptor, validateExecutionAuthorization, type ExecutionAuthorization, type ExecutionDescriptor, type ExecutionPolicy, type ExecutorContext } from './executionPolicy';
import { FileRemoteToolResultStore } from './remoteToolResultStore';
import { executeRemoteToolBatchOnce } from './remoteToolCoordinator';
import { ExecutorContextRegistry, RetryableExecutionPolicyError } from './executorContext';
import { executeBash } from './toolBashExecution';
import { githubEnvPolicy, githubEnvProfile } from './githubExecutionProfile';
import { toolCheckoutCommand } from './checkoutCommandTool';
import { EventEmitter } from 'events';
import { PassThrough } from 'stream';
import * as childProcess from 'child_process';

function authorization(root: string, overrides: Partial<ExecutionDescriptor> = {},
  policy: ExecutionPolicy = { security: 'allowlist', ask: 'off' }): ExecutionAuthorization {
  const context: ExecutorContext = { origin: 'http://tars.test', owner_id: 'owner', session_id: `permission-${Math.random()}`,
    visible_session_id: 'visible', executor_id: 'ide', repository_id: 'repo', local_root: root, local_cwd: root,
    policy_revision: executionDigest({ version: 1, configured: true, ...policy, invalid: false }),
    context_id: 'context', context_epoch: 1, expires_at: Date.now() / 1000 + 600 };
  const descriptor = { version: 1, ...context, source_turn_uid: 'turn-uid', turn_id: 7, call_id: 'call', tool: 'Shell', args: { command: 'pwd' },
    expires_at: Date.now() / 1000 + 60, execution: { kind: 'argv', executable: '/bin/pwd', argv: ['/bin/pwd', '-P'], timeout_seconds: 30,
      env_profile: 'tars-minimal-v1', env_digest: executionDigest(executionEnvironment) }, ...overrides } as ExecutionDescriptor & { origin?: string };
  delete descriptor.origin;
  const { manifest_digest: _digest, expires_at: _expiry, ...manifest } = descriptor;
  descriptor.manifest_digest = executionDigest(manifest);
  return { descriptor: immutableDescriptor(descriptor), context, policy, origin: context.origin, lease: { token: 'token', expires_at: descriptor.expires_at } };
}
function call(auth: ExecutionAuthorization) { return { call_id: auth.descriptor.call_id, name: auth.descriptor.tool, args: auth.descriptor.args }; }

suite('startup execution permission policy', () => {
  test('missing is legacy; all malformed explicit forms fail closed', () => {
    assert.deepStrictEqual(parseStartupExecutionPolicy(undefined), { configured: false });
    for (const value of ['', 'null', '[]', '{}', '{"security":"deny","security":"full","ask":"off"}',
      '{"security":"full","ask":"off","extra":true}', '{"security":"Full","ask":"off"}', '{"security":"full","ask":"off","ask":"always"}',
      '{"secur\\u0069ty":"full","ask":"off"}']) {
      assert.strictEqual(parseStartupExecutionPolicy(value).invalid, true, value);
      assert.deepStrictEqual(parseStartupExecutionPolicy(value).policy, { security: 'deny', ask: 'off' });
    }
    for (const security of ['deny', 'allowlist', 'full']) for (const ask of ['off', 'on-miss', 'always']) {
      const parsed = parseStartupExecutionPolicy(JSON.stringify({ ask, security }));
      assert.strictEqual(parsed.configured, true); assert.ok(!parsed.invalid); assert.ok(Object.isFrozen(parsed.policy));
    }
  });
});

suite('positive readonly command grammar', () => {
  let root: string;
  setup(() => {
    root = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'permission-grammar-')));
    fs.mkdirSync(path.join(root, '.git'));
  });
  teardown(() => fs.rmSync(root, { recursive: true, force: true }));
  test('compiles literal commands to fixed argv rather than shell or PATH lookup', () => {
    assert.deepStrictEqual(compileReadonlyCommand('pwd', root, root), ['/bin/pwd', '-P']);
    assert.deepStrictEqual(compileReadonlyCommand('ls -la "a b"', root, root), ['/bin/ls', '-la', '--', path.join(root, 'a b')]);
    assert.deepStrictEqual(compileReadonlyCommand('head -n 002 file', root, root), ['/usr/bin/head', '-n', '2', path.join(root, 'file')]);
    assert.deepStrictEqual(compileReadonlyCommand('git status --short --branch', root, root)?.slice(-3), ['status', '--short', '--branch']);
  });
  test('pinned git log disables repository-controlled signature helpers and startup execution hooks', () => {
    const argv = compileReadonlyCommand('git log -n 2 --oneline --no-decorate', root, root)!;
    assert.ok(argv.includes('log.showSignature=false'));
    assert.ok(argv.includes('core.fsmonitor=false')); assert.ok(argv.includes('core.hooksPath=/dev/null'));
    assert.ok(argv.includes('diff.external=')); assert.ok(argv.includes('--no-pager'));
    assert.strictEqual(argv[0], '/usr/bin/git');
  });
  test('rejects canonical symlink escapes', () => {
    fs.symlinkSync(os.tmpdir(), path.join(root, 'escape'));
    assert.strictEqual(compileReadonlyCommand('ls escape', root, root), undefined);
  });
});

suite('authenticated execution descriptor authority', () => {
  let root: string;
  setup(() => { root = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'permission-auth-'))); });
  teardown(() => fs.rmSync(root, { recursive: true, force: true }));
  test('accepts an exact lease manifest and freezes every nested argument', () => {
    const auth = authorization(root); validateExecutionAuthorization(auth, call(auth), root);
    assert.ok(Object.isFrozen(auth.descriptor.args)); assert.ok(Object.isFrozen(auth.descriptor.execution.argv));
  });
  test('pinned PR source reads pass the approved read-only descriptor', () => {
    const execution = { kind: 'tool' as const, executable: null, argv: [], timeout_seconds: 120,
      env_profile: githubEnvProfile, env_digest: executionDigest(githubEnvPolicy) };
    const auth = authorization(root, { tool: 'GetPullRequestFile',
      args: { pr: 'https://github.com/acme/widgets/pull/42', revision: 'a'.repeat(40),
        path: 'src/loader.js', start_line: 1, end_line: 50 }, execution });
    validateExecutionAuthorization(auth, call(auth), root);
  });
  test('does not override skill-selected shell commands', () => {
    const command = 'bq ls -m dataset';
    const auth = authorization(root, { args: { command }, execution: { kind: 'shell', executable: '/bin/sh',
      argv: ['/bin/sh', '-c', command], timeout_seconds: 300, env_profile: 'tars-minimal-v1',
      env_digest: executionDigest(executionEnvironment) } });
    auth.policy = { security: 'full', ask: 'off' };
    validateExecutionAuthorization(auth, call(auth), root);
  });
  test('rejects origin, owner, policy, context, cwd, command, env, timeout and expiry substitutions before execution', () => {
    for (const change of [
      (auth: ExecutionAuthorization) => { auth.origin = 'http://other.test'; },
      (auth: ExecutionAuthorization) => { auth.context = { ...auth.context, owner_id: 'other' }; },
      (auth: ExecutionAuthorization) => { auth.context = { ...auth.context, context_epoch: 2 }; },
      (auth: ExecutionAuthorization) => { auth.context = { ...auth.context, policy_revision: 'changed' }; },
      (auth: ExecutionAuthorization) => { auth.lease.expires_at = 0; },
      (auth: ExecutionAuthorization) => { auth.lease.expires_at = NaN; },
      (auth: ExecutionAuthorization) => { auth.policy = { security: 'deny', ask: 'always' }; },
      (auth: ExecutionAuthorization) => { auth.assertCurrent = () => { throw new Error('changed'); }; },
    ]) { const auth = authorization(root); change(auth); assert.throws(() => validateExecutionAuthorization(auth, call(auth), root)); }
    const auth = authorization(root);
    assert.throws(() => validateExecutionAuthorization(auth, { ...call(auth), args: { command: 'pwd;touch x' } }, root));
    for (const override of [ { manifest_digest: 'tampered' }, { local_cwd: os.tmpdir() }, { tool: 'ReadLints', args: { paths: ['x.ts'] } },
      { args: { command: 'pwd', env: { BASH_ENV: 'pwn' } } }, { args: { command: 'pwd', _execution_cwd: root } },
      { execution: { ...auth.descriptor.execution, argv: ['/bin/sh', '-c', 'pwd'] } },
      { execution: { ...auth.descriptor.execution, env_digest: 'changed' } },
      { execution: { ...auth.descriptor.execution, timeout_seconds: 31 } } ] as Array<Partial<ExecutionDescriptor>>) {
      const changed = authorization(root, override);
      if (override.manifest_digest) changed.descriptor = { ...changed.descriptor, manifest_digest: override.manifest_digest };
      assert.throws(() => validateExecutionAuthorization(changed, call(changed), root));
    }
  });
  test('completed exact calls are reused, changed descriptor under same ID never replays', async () => {
    const auth = authorization(root); let executions = 0;
    const execute = async () => { executions++; return [{ tool_call_id: 'call', content: 'done' }]; };
    await executeRemoteToolBatchOnce(auth.context.session_id, [call(auth)], root, execute, undefined, undefined, 7, new Map([['call', auth]]));
    await executeRemoteToolBatchOnce(auth.context.session_id, [call(auth)], root, execute, undefined, undefined, 7, new Map([['call', auth]]));
    const changed = authorization(root, { ...auth.descriptor, args: { command: 'pwd -P' } });
    changed.context = auth.context;
    await assert.rejects(executeRemoteToolBatchOnce(auth.context.session_id, [call(changed)], root, execute,
      undefined, undefined, 7, new Map([['call', changed]])), /different execution descriptor/);
    assert.strictEqual(executions, 1);
  });
  test('durable global acceptance prevents restart replay even when the repository mapping changes', async () => {
    const store = new FileRemoteToolResultStore(path.join(root, 'global-store'));
    assert.strictEqual(await store.accept('session', 'call', 'identity-one'), true);
    const restarted = new FileRemoteToolResultStore(path.join(root, 'global-store'));
    assert.strictEqual(await restarted.accept('session', 'call', 'identity-one'), false);
    await assert.rejects(restarted.accept('session', 'call', 'identity-two'), /different durable execution identity/);
  });
  test('leaf execution spawns only authenticated argv with the exact pinned environment and timeout', async () => {
    const auth = authorization(root);
    const childProcessModule = require('child_process') as typeof childProcess;
    const spawn = childProcessModule.spawn;
    const observed: Array<{ executable: string; argv: string[]; options: childProcess.SpawnOptions }> = [];
    const shellReceipts: Array<import('./shellProcessRegistry').ShellExecutionReceipt> = [];
    (childProcessModule as { spawn: unknown }).spawn = (executable: string, argv: string[], options: childProcess.SpawnOptions) => {
      observed.push({ executable, argv, options });
      const proc = new EventEmitter() as EventEmitter & { stdout: PassThrough; stderr: PassThrough; kill: () => void };
      proc.stdout = new PassThrough(); proc.stderr = new PassThrough(); proc.kill = () => undefined;
      queueMicrotask(() => { proc.emit('spawn'); proc.stdout.write('done'); proc.emit('close', observed.length >= 3 ? 7 : 0, null); });
      return proc;
    };
    try {
      assert.strictEqual(await executeBash('pwd', auth.descriptor.args, root,
        { sessionId: auth.context.session_id, callId: 'call', authorization: auth,
          onReceipt: receipt => shellReceipts.push(receipt) }, { write: () => undefined }), 'done');
      assert.deepStrictEqual(shellReceipts, [{ state: 'exited', code: 0, output_truncated: false }]);
      assert.strictEqual(observed.length, 1); assert.strictEqual(observed[0].executable, '/bin/pwd');
      assert.deepStrictEqual(observed[0].argv, ['-P']); assert.deepStrictEqual(observed[0].options.env, executionEnvironment);
      const checkout = authorization(root, { call_id: 'checkout', tool: 'CheckoutCommand', args: { argv: ['/usr/bin/git', 'status'], timeout_seconds: 60 },
        execution: { kind: 'argv', executable: '/usr/bin/git', argv: ['/usr/bin/git', 'status'], timeout_seconds: 60, env_profile: 'tars-minimal-v1', env_digest: executionDigest(executionEnvironment) } });
      checkout.policy = { security: 'full', ask: 'off' };
      const result = JSON.parse(await toolCheckoutCommand(checkout.descriptor.args, root, { sessionId: checkout.context.session_id, callId: 'checkout', authorization: checkout }));
      assert.strictEqual(result.stdout, 'done'); assert.deepStrictEqual(observed[1].argv, ['status']); assert.deepStrictEqual(observed[1].options.env, executionEnvironment);
      const failed = authorization(root, { call_id: 'failed' });
      const failureReceipts: Array<import('./shellProcessRegistry').ShellExecutionReceipt> = [];
      assert.match(await executeBash('pwd', failed.descriptor.args, root,
        { sessionId: failed.context.session_id, callId: 'failed', authorization: failed,
          onReceipt: receipt => failureReceipts.push(receipt) }, { write: () => undefined }), /\(exit code: 7\)/);
      assert.deepStrictEqual(failureReceipts, [{ state: 'exited', code: 7, output_truncated: false }]);
      const Module = require('module') as { _load: (name: string, parent: unknown, isMain: boolean) => unknown };
      const load = Module._load;
      Module._load = function (name, parent, isMain) { return name === 'vscode' ? {
        EventEmitter: class { event = () => ({ dispose: () => undefined }); fire() { } },
        window: { createTerminal: () => ({ show: () => undefined }),
          onDidCloseTerminal: () => ({ dispose: () => undefined }) },
      } : load.call(this, name, parent, isMain); };
      let execute: typeof import('./toolExecutor').executeToolBatchLocally;
      try { execute = (require('./toolExecutor') as typeof import('./toolExecutor')).executeToolBatchLocally; }
      finally { Module._load = load; }
      const batchAuth = authorization(root, { call_id: 'batch-failed' });
      const batch = await execute([{ call_id: 'batch-failed', name: 'Shell', args: batchAuth.descriptor.args }], root,
        { sessionId: batchAuth.context.session_id, authorizations: new Map([['batch-failed', batchAuth]]) });
      assert.deepStrictEqual(batch[0].shell_execution, { state: 'exited', code: 7, output_truncated: false }, JSON.stringify(batch[0]));
    } finally { (childProcessModule as { spawn: unknown }).spawn = spawn; }
  });
  test('deny cannot be approved away and allowlist off admits only positively compiled calls', () => {
    const readonly = authorization(root);
    for (const ask of ['off', 'on-miss', 'always'] as const) {
      readonly.policy = { security: 'deny', ask };
      assert.throws(() => validateExecutionAuthorization(readonly, call(readonly), root), /denied/);
    }
    const shell = authorization(root, { args: { command: 'printf approved' }, execution: { kind: 'shell', executable: '/bin/sh',
      argv: ['/bin/sh', '-c', 'printf approved'], timeout_seconds: 300, env_profile: 'tars-minimal-v1', env_digest: executionDigest(executionEnvironment) } });
    assert.throws(() => validateExecutionAuthorization(shell, call(shell), root), /denied/);
    for (const policy of [{ security: 'allowlist', ask: 'on-miss' }, { security: 'allowlist', ask: 'always' },
      { security: 'full', ask: 'off' }, { security: 'full', ask: 'always' }] as const) {
      shell.policy = policy; validateExecutionAuthorization(shell, call(shell), root);
    }
  });
  test('rejects workspace-controlled journal/log symlinks before effects', () => {
    fs.symlinkSync(os.tmpdir(), path.join(root, '.tars'));
    const auth = authorization(root);
    assert.throws(() => validateExecutionAuthorization(auth, call(auth), root), /journal\/log/);
  });
  test('transient context registration failures retry without weakening authorization failures', async () => {
    const auth = authorization(root);
    const policy = { version: 1, configured: true, invalid: false, ...auth.policy, revision: auth.context.policy_revision, owner_id: 'owner' } as const;
    const deps = { headers: () => ({}), updateCookie: () => undefined, currentOrigin: () => auth.origin,
      selectedLocalRoot: () => root, executorId: 'ide' };
    const registry = (fetch: typeof globalThis.fetch) => new ExecutorContextRegistry({ ...deps, fetch });
    await assert.rejects(registry(async () => new Response('', { status: 503 }))
      .register(auth.origin, 'session', 'visible', policy), RetryableExecutionPolicyError);
    const interruptedJson = () => new Response(new ReadableStream<Uint8Array>({ start(controller) { controller.error(new Error('body interrupted')); } }));
    await assert.rejects(registry(async () => interruptedJson())
      .register(auth.origin, 'session', 'visible', policy), RetryableExecutionPolicyError);
    await assert.rejects(registry(async (url) => String(url).endsWith('/state')
      ? new Response(JSON.stringify({ session_id: 'visible', repository_id: 'repo' })) : interruptedJson())
      .register(auth.origin, 'session', 'visible', policy), RetryableExecutionPolicyError);
    await assert.rejects(registry(async () => interruptedJson()).policy(auth.origin), RetryableExecutionPolicyError);
    await assert.rejects(registry(async (url) => {
      if (String(url).endsWith('/state')) return new Response(JSON.stringify({ session_id: 'visible', repository_id: 'repo' }));
      throw new DOMException('The operation was aborted due to timeout', 'TimeoutError');
    }).register(auth.origin, 'session', 'visible', policy), RetryableExecutionPolicyError);
    await assert.rejects(registry(async () => new Response('', { status: 403 }))
      .register(auth.origin, 'session', 'visible', policy), /owned session state unavailable/);
  });
  test('Glob uses only filesystem matching and cannot interpret shell metacharacters', async () => {
    const { executeToolBatchLocally } = require('./toolExecutor') as typeof import('./toolExecutor');
    fs.mkdirSync(path.join(root, 'nested')); fs.writeFileSync(path.join(root, 'nested', 'literal.txt'), 'content');
    const results = await executeToolBatchLocally([{ call_id: 'glob', name: 'Glob', args: { pattern: '**/*.txt' } }], root);
    assert.match(results[0].content, /nested\/literal.txt/);
    fs.mkdirSync(path.join(root, 'src')); fs.writeFileSync(path.join(root, 'src', 'index.ts'), 'content');
    fs.writeFileSync(path.join(root, 'README.txt'), 'content');
    const relative = await executeToolBatchLocally([{ call_id: 'glob-relative', name: 'Glob', args: { pattern: './src/**/*.ts' } }], root);
    assert.match(relative[0].content, /src\/index.ts/);
    const recursive = await executeToolBatchLocally([{ call_id: 'glob-all', name: 'Glob', args: { pattern: '**' } }], root);
    assert.match(recursive[0].content, /README.txt/); assert.match(recursive[0].content, /src\/index.ts/);
    const rejected = await executeToolBatchLocally([{ call_id: 'glob-danger', name: 'Glob', args: { pattern: '$(touch pwn)' } }], root);
    assert.match(rejected[0].content, /BLOCKED/); assert.strictEqual(fs.existsSync(path.join(root, 'pwn')), false);
  });
  test('failed source edits cannot be followed by delete in the same batch', async () => {
    const { executeToolBatchLocally } = require('./toolExecutor') as typeof import('./toolExecutor');
    const dependency = path.join(root, 'dependency.py');
    fs.writeFileSync(dependency, 'value = 1\n');
    for (const editTool of ['Write', 'StrReplace']) {
      const results = await executeToolBatchLocally([
        { call_id: 'edit', name: editTool, args: { path: path.join(root, 'missing', 'source.py'), content: 'value = 2\n' } },
        { call_id: 'delete', name: 'Delete', args: { path: dependency } },
      ], root);
      assert.ok(results.every(result => result.content.startsWith('BLOCKED:')));
      assert.strictEqual(fs.readFileSync(dependency, 'utf8'), 'value = 1\n');
    }
  });
  test('unconfigured startup still validates the backend execution policy', async () => {
    const policy = { version: 1, configured: true, security: 'allowlist', ask: 'off', invalid: false } as const;
    const registry = new ExecutorContextRegistry({ headers: () => ({}), updateCookie: () => undefined,
      currentOrigin: () => 'http://tars.test', selectedLocalRoot: () => root, executorId: 'ide',
      fetch: async () => new Response(JSON.stringify({ ...policy, owner_id: 'owner', revision: executionDigest(policy) })) });
    await assert.rejects(registry.prepare('http://tars.test', 'visible'), /startup policies do not match/);
    const legacyRegistry = new ExecutorContextRegistry({ headers: () => ({}), updateCookie: () => undefined,
      currentOrigin: () => 'http://tars.test', selectedLocalRoot: () => root, executorId: 'ide',
      fetch: async () => new Response('{}', { status: 404 }) });
    await legacyRegistry.prepare('http://tars.test', 'visible');
  });
});
