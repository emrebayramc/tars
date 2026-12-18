import { ExtensionBrowserNative, type NativePairingScope } from "./extensionBrowserNative";

// Pin consent to the pending code, but allow recovery from a lost native reply.
export class ExtensionBrowserPendingPairing {
  private scope?: NativePairingScope;
  private listener: ExtensionBrowserNative;

  constructor(code: () => string | undefined, failed: () => void) {
    this.listener = new ExtensionBrowserNative(scope => {
      const pendingCode = code();
      if (!pendingCode || (this.scope && !this.matches(scope.origins, scope.allowFills))) return undefined;
      this.scope ??= Object.freeze({ origins: Object.freeze([...scope.origins]), allowFills: scope.allowFills });
      return pendingCode;
    }, failed);
  }

  start(): Promise<void> { return this.listener.start(); }

  matches(origins: readonly string[] | undefined, fills: unknown): boolean {
    return !!this.scope && !!origins && fills === this.scope.allowFills
      && origins.length === this.scope.origins.length
      && origins.every((origin, index) => origin === this.scope!.origins[index]);
  }

  close(): void {
    this.listener.close();
    this.scope = undefined;
  }
}
