import { ExtensionBrowserNative, type NativePairingScope } from "./extensionBrowserNative";

// Pin consent to the pending code, but allow recovery from a lost native reply.
export class ExtensionBrowserPendingPairing {
  private scope?: NativePairingScope;
  private listener: ExtensionBrowserNative;

  constructor(code: () => string | undefined, failed: () => void) {
    this.listener = new ExtensionBrowserNative(scope => {
      const pendingCode = code();
      if (!pendingCode || (this.scope && !this.matches(scope.scope, scope.autoActions))) return undefined;
      this.scope ??= Object.freeze({ scope: scope.scope, autoActions: scope.autoActions });
      return pendingCode;
    }, failed);
  }

  start(): Promise<void> { return this.listener.start(); }

  matches(scope: "all-https" | undefined, autoActions: unknown): boolean {
    return !!this.scope && scope === this.scope.scope && autoActions === this.scope.autoActions;
  }

  close(): void {
    this.listener.close();
    this.scope = undefined;
  }
}
