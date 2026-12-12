export interface LatestRequestCoordinator<Key, Request> {
  run<Result>(
    key: Key,
    request: Request,
    execute: (signal: AbortSignal) => Promise<Result>,
    requestTimeoutMs?: number,
  ): Promise<Result | undefined>;
  cancel(key: Key): void;
}

interface PendingRequest<Request> {
  request: Request;
  abort: AbortController;
  promise: Promise<unknown | undefined>;
}

/** Coordinates bounded requests so only the latest request for a key can complete. */
export function createLatestRequestCoordinator<Key, Request>(timeoutMs: number): LatestRequestCoordinator<Key, Request> {
  const pendingByKey = new Map<Key, PendingRequest<Request>>();

  function cancel(key: Key): void {
    const pending = pendingByKey.get(key);
    if (!pending) {
      return;
    }
    pendingByKey.delete(key);
    pending.abort.abort();
  }

  function run<Result>(
    key: Key,
    request: Request,
    execute: (signal: AbortSignal) => Promise<Result>,
    requestTimeoutMs = timeoutMs,
  ): Promise<Result | undefined> {
    const existing = pendingByKey.get(key);
    if (existing?.request === request) {
      return existing.promise as Promise<Result | undefined>;
    }
    cancel(key);

    const abort = new AbortController();
    const pending: PendingRequest<Request> = {
      request,
      abort,
      promise: Promise.resolve(undefined),
    };
    pending.promise = (async () => {
      const timeout = setTimeout(() => abort.abort(), requestTimeoutMs);
      try {
        const result = await execute(abort.signal);
        return pendingByKey.get(key) === pending ? result : undefined;
      } catch (err) {
        if (pendingByKey.get(key) !== pending) {
          return undefined;
        }
        throw err;
      } finally {
        clearTimeout(timeout);
        if (pendingByKey.get(key) === pending) {
          pendingByKey.delete(key);
        }
      }
    })();
    pendingByKey.set(key, pending);
    return pending.promise as Promise<Result | undefined>;
  }

  return { run, cancel };
}
