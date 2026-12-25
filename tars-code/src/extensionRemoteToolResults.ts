import type { FileRemoteToolResultStore } from "./remoteToolResultStore";
import type { PersistentRemoteToolResultStore } from "./remoteToolCoordinator";

export function createCompletedRemoteToolResultStore(
  getStore: () => FileRemoteToolResultStore | undefined,
): PersistentRemoteToolResultStore {
  return {
    async accept(sessionId, callId, executionIdentity) {
      const store = getStore();
      if (!store) throw new Error('BLOCKED: durable execution acceptance unavailable');
      return store.accept(sessionId, callId, executionIdentity);
    },
    async load(sessionId, turnId, callId) {
      return getStore()?.load(sessionId, turnId, callId);
    },
    async save(sessionId, turnId, results) {
      const store = getStore();
      if (!store) {
        throw new Error("Remote tool result storage is unavailable before extension activation");
      }
      await store.save(sessionId, turnId, results);
    },
  };
}
