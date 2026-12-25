export function shouldRequestPanelInputFocus(openOpts: { preserveFocus?: boolean }): boolean {
  return openOpts.preserveFocus !== true;
}

/** Options for a delegated executor surface, which must never interrupt the active editor. */
export function executorPanelOpenOptions(sessionId: string) {
  return {
    pinnedSessionId: sessionId,
    initializePinnedSession: true,
    preserveFocus: true,
  } as const;
}
