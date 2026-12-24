import { strict as assert } from 'assert';
import type { ChatSurface } from './host';
import { cancelQueuedChatForSession, clearQueuedChatForBackend, queueChatUntilBackendReady } from './chatRetryQueue';

const originalSetTimeout = global.setTimeout;

async function waitFor(condition: () => boolean): Promise<void> {
  await new Promise<void>((resolve, reject) => {
    let finished = false;
    const deadline = originalSetTimeout(() => {
      finished = true;
      reject(new Error('queued chat retry did not complete'));
    }, 500);
    function check(): void {
      if (finished) return;
      if (condition()) {
        finished = true;
        clearTimeout(deadline);
        resolve();
      } else originalSetTimeout(check, 2);
    }
    check();
  });
}

suite('Queued chat retry', () => {




  test('cancel removes only the selected session from the pending retry queue', async () => {
    const webview = { postMessage: () => undefined } as unknown as ChatSurface;
    let selected = 'first';
    const deliveries: string[] = [];
    global.setTimeout = ((callback: (...args: unknown[]) => void, _delay: number, ...args: unknown[]) =>
      originalSetTimeout(callback, 1, ...args)) as typeof setTimeout;
    try {
      const deps = {
        diag: () => undefined,
        fetchImpl: async () => new Response('{}', { status: 200 }),
        headers: () => ({}),
        activeSessionId: () => selected,
        activeBackendUrl: () => 'http://tars.test',
        retry: async (request: { sessionId: string }) => { deliveries.push(request.sessionId); },
      };
      queueChatUntilBackendReady(webview, 'http://tars.test', { sessionId: 'first', text: 'cancel me' }, deps);
      queueChatUntilBackendReady(webview, 'http://tars.test', { sessionId: 'other', text: 'keep me' }, deps);
      cancelQueuedChatForSession(webview, 'first');
      await new Promise(resolve => originalSetTimeout(resolve, 15));
      assert.deepEqual(deliveries, []);
      selected = 'other';
      await waitFor(() => deliveries.length === 1);
      assert.deepEqual(deliveries, ['other']);
    } finally {
      clearQueuedChatForBackend(webview);
      global.setTimeout = originalSetTimeout;
    }
  });
});
