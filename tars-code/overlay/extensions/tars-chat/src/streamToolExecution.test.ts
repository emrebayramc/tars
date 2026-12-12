import { strict as assert } from 'assert';

import { dispatchRemoteToolExecute } from './streamToolExecution';

suite('Remote tool execution stream dispatch', () => {
  test('does not block subsequent stream work while a command is deferred', async () => {
    let releaseCommand: (() => void) | undefined;
    let started = false;
    let subsequentEventConsumed = false;
    const command = new Promise<void>(resolve => { releaseCommand = resolve; });

    dispatchRemoteToolExecute({
      execute: async () => {
        started = true;
        await command;
      },
      formatError: String,
      tarsDiagLine: () => undefined,
      context: 'test',
    });
    subsequentEventConsumed = true;

    assert.equal(started, true);
    assert.equal(subsequentEventConsumed, true);
    releaseCommand!();
    await command;
  });

});
