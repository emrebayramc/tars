export interface RemoteToolExecutionDispatchOptions {
  execute: () => Promise<void>;
  formatError: (error: unknown) => string;
  tarsDiagLine: (line: string) => void;
  context: string;
}

/** Starts a remote tool operation without blocking its SSE reader. */
export function dispatchRemoteToolExecute(options: RemoteToolExecutionDispatchOptions): void {
  void options.execute().catch(error => {
    options.tarsDiagLine(`${options.context}: ${options.formatError(error)}`);
  });
}
