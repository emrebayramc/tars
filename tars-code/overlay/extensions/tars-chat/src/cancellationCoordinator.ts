export interface CancellationCoordinator {
  run(sessionId: string, cancel: () => Promise<void>): boolean;
}

export function createCancellationCoordinator(): CancellationCoordinator {
  const inFlightBySession = new Map<string, Promise<void>>();

  return {
    run(sessionId, cancel) {
      if (inFlightBySession.has(sessionId)) {
        return false;
      }

      const pending = Promise.resolve().then(cancel);
      inFlightBySession.set(sessionId, pending);
      void pending.then(
        () => inFlightBySession.delete(sessionId),
        () => inFlightBySession.delete(sessionId),
      );
      return true;
    },
  };
}
