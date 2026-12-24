import { host } from "./host";

const pendingSwitches = new Map<string, Set<AbortController>>();

export function cancelWorkspaceBrowserSwitches(sessionId: string | undefined): void {
  for (const pending of (sessionId ? [pendingSwitches.get(sessionId)] : pendingSwitches.values())) {
    for (const confirmation of pending ?? []) confirmation.abort();
  }
}

export async function confirmWorkspaceBrowserSwitch(
  sessionId: string, verifyActive: () => Promise<boolean>,
): Promise<boolean> {
  const cancellation = new AbortController();
  const pending = pendingSwitches.get(sessionId) ?? new Set<AbortController>();
  pending.add(cancellation);
  pendingSwitches.set(sessionId, pending);
  const timer = setTimeout(() => cancellation.abort(), 20_000);
  try {
    const switchLabel = "Switch to workspace browser";
    const choice = await host().ui.pick(
      [{ label: "Keep Chrome" }, { label: switchLabel }],
      {
        title: "TARS: Switch browser profiles?",
        placeHolder: "The workspace browser does not share your Chrome sign-in.",
      },
      cancellation.signal,
    );
    if (choice?.label !== switchLabel || cancellation.signal.aborted) return false;
    const active = await verifyActive();
    return active && !cancellation.signal.aborted;
  } finally {
    clearTimeout(timer);
    pending.delete(cancellation);
    if (pending.size === 0) pendingSwitches.delete(sessionId);
  }
}
