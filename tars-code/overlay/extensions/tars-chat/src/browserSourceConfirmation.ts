import * as vscode from "vscode";

const pendingSwitches = new Map<string, Set<vscode.CancellationTokenSource>>();

export function cancelWorkspaceBrowserSwitches(sessionId: string | undefined): void {
  for (const pending of (sessionId ? [pendingSwitches.get(sessionId)] : pendingSwitches.values())) {
    for (const confirmation of pending ?? []) confirmation.cancel();
  }
}

export async function confirmWorkspaceBrowserSwitch(
  sessionId: string, verifyActive: () => Promise<boolean>,
): Promise<boolean> {
  const cancellation = new vscode.CancellationTokenSource();
  const pending = pendingSwitches.get(sessionId) ?? new Set<vscode.CancellationTokenSource>();
  pending.add(cancellation);
  pendingSwitches.set(sessionId, pending);
  const timer = setTimeout(() => cancellation.cancel(), 20_000);
  try {
    const switchLabel = "Switch to workspace browser";
    const choice = await vscode.window.showQuickPick(
      ["Keep Chrome", switchLabel],
      {
        title: "TARS: Switch browser profiles?",
        placeHolder: "The workspace browser does not share your Chrome sign-in.",
      },
      cancellation.token,
    );
    if (choice !== switchLabel || cancellation.token.isCancellationRequested) return false;
    const active = await verifyActive();
    return active && !cancellation.token.isCancellationRequested;
  } finally {
    clearTimeout(timer);
    pending.delete(cancellation);
    if (pending.size === 0) pendingSwitches.delete(sessionId);
    cancellation.dispose();
  }
}
