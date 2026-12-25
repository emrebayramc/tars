import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { FileRemoteToolResultStore } from './remoteToolResultStore';

import { deliverRemoteToolResultsOnce, executeRemoteToolBatchOnce, type PersistentRemoteToolResultStore } from './remoteToolCoordinator';
import { normalizeToolExecutionTurnId } from './toolResultsTransport';

suite('Remote tool coordinator', () => {
  test('normalizes numeric string tool-execution turn IDs and rejects malformed values', () => {
    assert.strictEqual(normalizeToolExecutionTurnId('7'), 7);
    assert.strictEqual(normalizeToolExecutionTurnId(7), 7);
    assert.throws(() => normalizeToolExecutionTurnId('7.0'), /integer turn_id/);
    assert.throws(() => normalizeToolExecutionTurnId(undefined), /integer turn_id/);
  });


  test('deduplicates concurrent execution and delivery for the same call ID', async () => {
    const sessionId = `watch-takeover-${Date.now()}`;
    const batch = [{ call_id: 'call-1', name: 'Read', args: { path: 'README.md' } }];
    let executions = 0;
    let deliveries = 0;
    const execute = async () => {
      executions += 1;
      return [{ tool_call_id: 'call-1', content: 'contents' }];
    };

    const [first, second] = await Promise.all([
      executeRemoteToolBatchOnce(sessionId, batch, '/workspace', execute),
      executeRemoteToolBatchOnce(sessionId, batch, '/workspace', execute),
    ]);
    await Promise.all([
      deliverRemoteToolResultsOnce(sessionId, 8, first, async () => { deliveries += 1; }),
      deliverRemoteToolResultsOnce(sessionId, 8, second, async () => { deliveries += 1; }),
    ]);

    assert.deepStrictEqual({ executions, deliveries }, { executions: 1, deliveries: 1 });
  });


  test('redelivers a cached result after delivery fails without reexecuting the call', async () => {
    const sessionId = `redelivery-${Date.now()}`;
    const batch = [{ call_id: 'call-1', name: 'Shell', args: { command: 'gh pr create' } }];
    let executions = 0;
    let deliveries = 0;
    const execute = async () => {
      executions += 1;
      return [{ tool_call_id: 'call-1', content: 'https://github.com/example/repo/pull/1' }];
    };

    const first = await executeRemoteToolBatchOnce(sessionId, batch, '/workspace', execute);
    await assert.rejects(
      deliverRemoteToolResultsOnce(sessionId, 8, first, async () => {
        deliveries += 1;
        throw new Error('backend unavailable');
      }),
    );
    const replayed = await executeRemoteToolBatchOnce(sessionId, batch, '/workspace', execute);
    await deliverRemoteToolResultsOnce(sessionId, 8, replayed, async () => { deliveries += 1; });

    assert.deepStrictEqual({ executions, deliveries }, { executions: 1, deliveries: 2 });
  });


  test('persists completed results by session, turn, and call ID before redelivery', async () => {
    const sessionId = `persisted-result-${Date.now()}`;
    const turnId = 9;
    const batch = [{ call_id: 'call-1', name: 'Shell', args: { command: 'gh pr create' } }];
    const persisted = new Map<string, { tool_call_id: string; content: string }>();
    const key = (sid: string, tid: string | number | undefined, callId: string) => `${sid}\u0000${String(tid)}\u0000${callId}`;
    const store: PersistentRemoteToolResultStore = {
      load: async (sid, tid, callId) => persisted.get(key(sid, tid, callId)),
      save: async (sid, tid, results) => {
        for (const result of results) {
          persisted.set(key(sid, tid, result.tool_call_id), result);
        }
      },
    };
    let executions = 0;

    const results = await executeRemoteToolBatchOnce(
      sessionId,
      batch,
      '/workspace',
      async () => {
        executions += 1;
        return [{ tool_call_id: 'call-1', content: 'https://github.com/example/repo/pull/1' }];
      },
      undefined,
      store,
      turnId,
    );

    assert.deepStrictEqual(results, [{ tool_call_id: 'call-1', content: 'https://github.com/example/repo/pull/1' }]);
    assert.deepStrictEqual(persisted.get(key(sessionId, turnId, 'call-1')), results[0]);
    assert.strictEqual(executions, 1);
  });


  test('returns completed results when durable persistence fails', async () => {
    const sessionId = `persistence-failure-${Date.now()}`;
    const batch = [{ call_id: 'call-1', name: 'Shell', args: { command: 'gh pr create' } }];
    const store: PersistentRemoteToolResultStore = {
      load: async () => undefined,
      save: async () => { throw new Error('disk unavailable'); },
    };
    let executions = 0;

    const results = await executeRemoteToolBatchOnce(
      sessionId,
      batch,
      '/workspace',
      async () => {
        executions += 1;
        return [{ tool_call_id: 'call-1', content: 'https://github.com/example/repo/pull/1' }];
      },
      undefined,
      store,
      11,
    );
    const replayed = await executeRemoteToolBatchOnce(sessionId, batch, '/workspace', async () => {
      executions += 1;
      return [];
    }, undefined, store, 11);

    assert.deepStrictEqual(replayed, results);
    assert.strictEqual(executions, 1);
  });


  test('replaces an existing file when Windows rejects rename over the target', async () => {
    const storageDirectory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'tars-remote-tool-results-'));
    const originalRename = fs.promises.rename;
    const promises = fs.promises as { rename: typeof fs.promises.rename };
    try {
      const store = new FileRemoteToolResultStore(storageDirectory);
      await store.save('session', 13, [{ tool_call_id: 'call-1', content: 'first' }]);
      let rejectReplacement = true;
      promises.rename = async (oldPath, newPath) => {
        if (rejectReplacement) {
          rejectReplacement = false;
          throw Object.assign(new Error('target exists'), { code: 'EEXIST' });
        }
        return originalRename(oldPath, newPath);
      };

      await store.save('session', 13, [{ tool_call_id: 'call-1', content: 'replacement' }]);

      assert.deepStrictEqual(await store.load('session', 13, 'call-1'), { tool_call_id: 'call-1', content: 'replacement' });
    } finally {
      promises.rename = originalRename;
      await fs.promises.rm(storageDirectory, { recursive: true, force: true });
    }
  });

});
