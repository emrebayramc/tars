import * as assert from 'assert';

import { createHandleRemoteToolExecute, repositoryPathForRemoteToolExecution } from './remoteToolExecutionController';

suite('Remote tool execution controller', () => {
  test('uses the stream session repository for remote execution', () => {
    const lookups: string[] = [];
    const repositoryPath = repositoryPathForRemoteToolExecution('session-1', sessionId => {
      lookups.push(sessionId);
      return sessionId === 'session-1' ? '/workspace/repository' : undefined;
    });

    assert.strictEqual(repositoryPath, '/workspace/repository');
    assert.deepStrictEqual(lookups, ['session-1']);
  });
});


suite('Lease-acknowledged terminal result delivery', () => {
  test('read-only observation deadline leaves time to post before the server deadline', () => {
    const { readOnlyObservationDeadlineMs } = require('./remoteToolExecutionWatchdog') as typeof import('./remoteToolExecutionWatchdog');
    assert.strictEqual(readOnlyObservationDeadlineMs([{ call_id: 'read', name: 'Read', args: {} }]), 65_000);
    assert.strictEqual(readOnlyObservationDeadlineMs([{ call_id: 'write', name: 'Write', args: {} }]), undefined);
  });


  test('retains a result without cancelling a turn when delivery is rejected', async () => {
    const sessionId = `session-${Math.random()}`;
    const requestedUrls: string[] = [];
    const savedResults: Array<{ sessionId: string; turnId: string | number | undefined; results: Array<{ tool_call_id: string; content: string }> }> = [];
    const messages: unknown[] = [];
    const handler = createHandleRemoteToolExecute({
      currentToolExecutionSessionId: () => sessionId,
      repositoryPathForSession: candidate => candidate === sessionId ? '/workspace' : undefined,
      executeToolBatchLocally: async () => [{ tool_call_id: 'call-1', content: 'contents' }],
      requestHeaders: () => ({}),
      updateCookie: () => undefined,
      nodeFetch: async url => {
        requestedUrls.push(String(url));
        if (String(url).endsWith('/api/execution-policy')) return new Response('{}', { status: 404 });
        if (String(url).endsWith('/api/tool-execution-leases')) {
          return new Response(JSON.stringify({
            ok: true,
            leases: { 'call-1': { token: 'lease-1', expires_at: Date.now() / 1000 + 60 } },
          }));
        }
        if (String(url).endsWith('/api/tool-results')) {
          return new Response(JSON.stringify({ ok: false, reason: 'forbidden' }));
        }
        throw new Error(`unexpected URL: ${url}`);
      },
      serverUrl: () => 'http://tars.test',
      tarsDiagLine: () => undefined,
      executorId: 'ide-1',
      completedResultStore: {
        load: async () => undefined,
        save: async (sessionId, turnId, results) => { savedResults.push({ sessionId, turnId, results }); },
      },
    });
    const webview = { postMessage: (message: unknown) => messages.push(message) } as unknown as import('./host').ChatSurface;

    await handler(webview, 'http://tars.test', sessionId, JSON.stringify({
      batch: [{ call_id: 'call-1', name: 'Read', args: { path: 'README.md' } }],
      turn_id: 11,
      target_session_id: 'ignored-target-session',
    }), 'chat');

    assert.ok(!requestedUrls.some(url => url.includes('/cancel')));
    assert.deepStrictEqual(savedResults, [{
      sessionId, turnId: 11, results: [{ tool_call_id: 'call-1', content: 'contents' }],
    }]);
    assert.ok(messages.some(message => JSON.stringify(message).includes('retained for redelivery')));
  });
});
