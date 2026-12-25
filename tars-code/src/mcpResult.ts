export const MCP_RATE_LIMIT_TERMINAL =
  "RATE_LIMITED: do not retry this MCP call again this turn. Back off, continue other work, or ask the user to wait.";

export function isMcpRateLimitedResponse(httpStatus: number, rpcErrorCode?: number): boolean {
  return httpStatus === 429 || rpcErrorCode === 429;
}

export function mcpToolResultText(result: unknown): string {
  return JSON.stringify(result ?? {}, null, 2);
}
