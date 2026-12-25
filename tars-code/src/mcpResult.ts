export const MCP_RATE_LIMIT_TERMINAL =
  "RATE_LIMITED: do not retry this MCP call again this turn. Back off, continue other work, or ask the user to wait.";

/** The code is an HTTP status or one the server chose. */
export function isMcpRateLimited(error: unknown): boolean {
  return (error as { code?: unknown } | undefined)?.code === 429;
}

export function mcpToolResultText(result: unknown): string {
  return JSON.stringify(result ?? {}, null, 2);
}
