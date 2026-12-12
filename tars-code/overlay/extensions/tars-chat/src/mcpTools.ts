import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { setMcpRepositoryRoot } from "./mcpProvider";
import { waitForMcpDefinitions } from "./mcpDefinitionWait";
import { isMcpRateLimitedResponse, MCP_RATE_LIMIT_TERMINAL, mcpToolResultText } from "./mcpResult";

const MCP_SERVER_NAME_RE = /^[A-Za-z0-9_.-]{1,80}$/;

let mcpGateway: vscode.McpGateway | undefined;
let mcpGatewaySessionId: string | undefined;
let mcpGatewayInitialization: Promise<void> | undefined;
let mcpGatewayGeneration = 0;
let mcpGatewayRequestId = 0;

function mcpConfigPath(cwd: string): string {
  return path.join(cwd, ".tars", "mcp.json");
}

function emptyMcpConfig(): Record<string, any> {
  return { version: 1, mcpServers: {} };
}

function readMcpConfig(configPath: string): Record<string, any> {
  if (!fs.existsSync(configPath)) {
    return emptyMcpConfig();
  }
  const data = JSON.parse(fs.readFileSync(configPath, "utf-8"));
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("MCP config must be a JSON object");
  }
  if (!data.mcpServers) {
    data.mcpServers = {};
  }
  if (!data.mcpServers || typeof data.mcpServers !== "object" || Array.isArray(data.mcpServers)) {
    throw new Error("MCP config mcpServers must be an object");
  }
  if (!data.version) {
    data.version = 1;
  }
  return data;
}

function writeMcpConfig(configPath: string, data: Record<string, any>): void {
  fs.mkdirSync(path.dirname(configPath), { recursive: true });
  fs.writeFileSync(configPath, JSON.stringify(data, null, 2) + "\n", "utf-8");
}

function normalizeTransport(value: unknown): string {
  const transport = String(value || "stdio").trim().toLowerCase();
  if (transport === "streamable-http" || transport === "streamable_http") {
    return "http";
  }
  return transport;
}

function requireMcpName(name: unknown): string {
  const value = String(name || "").trim();
  if (!MCP_SERVER_NAME_RE.test(value)) {
    throw new Error("MCP server name must be 1-80 chars: letters, numbers, dot, dash, underscore");
  }
  return value;
}

function stringArray(value: unknown, field: string): string[] {
  if (value === undefined || value === null) {
    return [];
  }
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) {
    throw new Error(`${field} must be an array of strings`);
  }
  return value;
}

function stringMap(value: unknown, field: string): Record<string, string> {
  if (value === undefined || value === null) {
    return {};
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${field} must be an object of string keys and string values`);
  }
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(value)) {
    if (typeof v !== "string") {
      throw new Error(`${field} must be an object of string keys and string values`);
    }
    out[k] = v;
  }
  return out;
}

function redactKeyValues(value: unknown): Record<string, string> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return {};
  }
  return Object.fromEntries(Object.keys(value).sort().map((k) => [k, "<redacted>"]));
}

function redactedMcpConfig(data: Record<string, any>): Record<string, any> {
  const out = JSON.parse(JSON.stringify(data));
  for (const server of Object.values(out.mcpServers || {})) {
    if (!server || typeof server !== "object") {
      continue;
    }
    const rec = server as Record<string, any>;
    if (rec.env) {
      rec.env = redactKeyValues(rec.env);
    }
    if (rec.headers) {
      rec.headers = redactKeyValues(rec.headers);
    }
  }
  return out;
}

function mcpServerDefinition(args: Record<string, any>): Record<string, any> {
  const transport = normalizeTransport(args.transport);
  if (!["stdio", "http", "sse"].includes(transport)) {
    throw new Error("transport must be one of: stdio, http, sse, streamable-http");
  }
  if (transport === "stdio") {
    const command = String(args.command || "").trim();
    if (!command) {
      throw new Error("stdio MCP servers require command");
    }
    const server: Record<string, any> = {
      transport,
      command,
      args: stringArray(args.args, "args"),
      env: stringMap(args.env, "env"),
    };
    if (args.cwd && String(args.cwd).trim()) {
      server.cwd = String(args.cwd).trim();
    }
    return server;
  }

  const url = String(args.url || "").trim();
  if (!url) {
    throw new Error("http/sse MCP servers require url");
  }
  if (!url.startsWith("http://") && !url.startsWith("https://")) {
    throw new Error("url must start with http:// or https://");
  }
  return {
    transport,
    url,
    headers: stringMap(args.headers, "headers"),
  };
}

export async function toolManageMcpServers(args: Record<string, any>, cwd: string): Promise<string> {
  const operation = String(args.operation || "").trim().toLowerCase();
  const configPath = mcpConfigPath(cwd);
  const data = readMcpConfig(configPath);
  const servers = data.mcpServers as Record<string, any>;

  if (operation === "list") {
    return JSON.stringify({
      path: configPath,
      config: redactedMcpConfig(data),
    }, null, 2);
  }

  const name = requireMcpName(args.name);
  if (operation === "remove") {
    const removed = Object.prototype.hasOwnProperty.call(servers, name);
    delete servers[name];
    data.updatedAt = new Date().toISOString();
    writeMcpConfig(configPath, data);
    return JSON.stringify(
      { ok: true, operation, removed, name, path: configPath, config: redactedMcpConfig(data) },
      null,
      2,
    );
  }

  if (operation === "add") {
    const server = mcpServerDefinition(args);
    servers[name] = server;
    data.updatedAt = new Date().toISOString();
    writeMcpConfig(configPath, data);
    return JSON.stringify(
      { ok: true, operation, name, path: configPath, config: redactedMcpConfig(data) },
      null,
      2,
    );
  }

  throw new Error("operation must be one of: list, add, remove");
}

interface McpJsonRpcResponse {
  jsonrpc: string;
  id: string | number | null;
  result?: any;
  error?: { code?: number; message?: string; data?: unknown };
}

async function ensureMcpGateway(): Promise<vscode.McpGateway> {
  if (mcpGateway) {
    return mcpGateway;
  }
  const generation = mcpGatewayGeneration;
  const gateway = await vscode.lm.startMcpGateway();
  if (generation !== mcpGatewayGeneration) {
    gateway?.dispose();
    throw new Error("MCP gateway context changed during startup");
  }
  if (!gateway) {
    throw new Error("TARS Code could not start the MCP gateway");
  }
  mcpGateway = gateway;
  return gateway;
}

async function postMcpGateway(
  method: string,
  params?: Record<string, unknown>,
  options?: { notification?: boolean; generation?: number },
): Promise<McpJsonRpcResponse | undefined> {
  const notification = options?.notification === true;
  const generation = options?.generation ?? mcpGatewayGeneration;
  if (generation !== mcpGatewayGeneration) {
    throw new Error("MCP gateway context changed before request");
  }
  const gateway = await ensureMcpGateway();
  const assertCurrentGateway = () => {
    if (generation !== mcpGatewayGeneration || mcpGateway !== gateway) {
      throw new Error("MCP gateway context changed during request");
    }
  };
  const headersBase: Record<string, string> = {
    "Content-Type": "application/json",
    "Accept": "application/json",
  };
  const body: Record<string, unknown> = {
    jsonrpc: "2.0",
    method,
  };
  if (!notification) {
    body.id = ++mcpGatewayRequestId;
  }
  if (params !== undefined) {
    body.params = params;
  }

  const sendOnce = async (): Promise<Response> => {
    assertCurrentGateway();
    const headers = { ...headersBase };
    if (mcpGatewaySessionId) {
      headers["Mcp-Session-Id"] = mcpGatewaySessionId;
    }
    return fetch(gateway.address.toString(), {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(60_000),
    });
  };

  let response = await sendOnce();
  let sessionId = response.headers.get("Mcp-Session-Id");
  if (sessionId && generation === mcpGatewayGeneration && mcpGateway === gateway) {
    mcpGatewaySessionId = sessionId;
  }
  if (isMcpRateLimitedResponse(response.status) && !notification) {
    const retryAfter = response.headers.get("Retry-After");
    let waitMs = 2_000;
    if (retryAfter) {
      const asSeconds = Number(retryAfter);
      if (Number.isFinite(asSeconds) && asSeconds >= 0) {
        waitMs = Math.min(Math.max(asSeconds * 1000, 500), 15_000);
      }
    }
    await new Promise((resolve) => setTimeout(resolve, waitMs));
    response = await sendOnce();
    sessionId = response.headers.get("Mcp-Session-Id");
    if (sessionId && generation === mcpGatewayGeneration && mcpGateway === gateway) {
      mcpGatewaySessionId = sessionId;
    }
  }
  if (notification) {
    if (!response.ok) {
      throw new Error(`MCP gateway HTTP ${response.status} for ${method}`);
    }
    return undefined;
  }
  if (response.status === 202) {
    throw new Error(`MCP gateway returned no JSON-RPC response for ${method}`);
  }
  if (isMcpRateLimitedResponse(response.status)) {
    throw new Error(MCP_RATE_LIMIT_TERMINAL);
  }
  const payload = await response.json() as McpJsonRpcResponse;
  if (!payload || Array.isArray(payload) || payload.jsonrpc !== "2.0" || payload.id !== body.id) {
    throw new Error(`MCP gateway returned a mismatched JSON-RPC response for ${method}`);
  }
  if (!response.ok || payload.error) {
    const message = payload.error?.message || `MCP gateway HTTP ${response.status}`;
    if (isMcpRateLimitedResponse(response.status, payload.error?.code)) {
      throw new Error(MCP_RATE_LIMIT_TERMINAL);
    }
    throw new Error(message);
  }
  if (!Object.prototype.hasOwnProperty.call(payload, "result")) {
    throw new Error(`MCP gateway returned no result for ${method}`);
  }
  return payload;
}

async function ensureMcpGatewaySession(): Promise<void> {
  if (mcpGatewayInitialization) {
    return mcpGatewayInitialization;
  }
  if (mcpGatewaySessionId) {
    return;
  }
  const generation = mcpGatewayGeneration;
  const initialization = (async () => {
    await postMcpGateway("initialize", {
      protocolVersion: "2025-11-25",
      clientInfo: { name: "TARS", version: "1.0.0" },
      capabilities: {},
    }, { generation });
    await postMcpGateway("notifications/initialized", undefined, { notification: true, generation });
  })();
  mcpGatewayInitialization = initialization;
  try {
    await initialization;
  } catch (error) {
    if (generation === mcpGatewayGeneration) {
      resetMcpGateway();
    }
    throw error;
  } finally {
    if (mcpGatewayInitialization === initialization) {
      mcpGatewayInitialization = undefined;
    }
  }
}

function resetMcpGateway(): void {
  mcpGatewayGeneration++;
  const gateway = mcpGateway;
  mcpGateway = undefined;
  mcpGatewaySessionId = undefined;
  mcpGatewayInitialization = undefined;
  gateway?.dispose();
}

async function prepareMcpGateway(cwd: string): Promise<number> {
  const repositoryUpdate = await setMcpRepositoryRoot(cwd);
  if (repositoryUpdate.changed) {
    resetMcpGateway();
  }
  const generation = mcpGatewayGeneration;
  await waitForMcpDefinitions(
    {
      definitions: () => vscode.lm.mcpServerDefinitions,
      onDidChange: listener => vscode.lm.onDidChangeMcpServerDefinitions(listener),
    },
    repositoryUpdate.expectedDefinitions,
  );
  if (generation !== mcpGatewayGeneration) {
    throw new Error("MCP gateway context changed while loading definitions");
  }
  await ensureMcpGatewaySession();
  if (generation !== mcpGatewayGeneration) {
    throw new Error("MCP gateway context changed during initialization");
  }
  return generation;
}

export async function toolMcpListTools(args: Record<string, any>, cwd: string): Promise<string> {
  const toolName = String(args.tool_name || "").trim();
  const query = String(args.query || "").trim().toLowerCase();
  if (toolName && query) {
    throw new Error("MCPListTools accepts either tool_name or query, not both");
  }
  const generation = await prepareMcpGateway(cwd);
  if (toolName) {
    let cursor: string | undefined = args.cursor || undefined;
    const visited = new Set<string>();
    while (true) {
      if (cursor) {
        if (visited.has(cursor)) throw new Error("MCP tools/list repeated a pagination cursor");
        visited.add(cursor);
      }
      const response = await postMcpGateway("tools/list", cursor ? { cursor } : undefined, { generation });
      const result = response?.result;
      if (!result || !Array.isArray(result.tools)) throw new Error("MCP tools/list returned no tools array");
      const tool = result.tools.find((entry: any) => entry.name === toolName);
      if (tool) return JSON.stringify({ tools: [tool] }, null, 2);
      if (!result.nextCursor) return JSON.stringify({ tools: [] }, null, 2);
      cursor = result.nextCursor;
    }
  }
  const response = await postMcpGateway(
    "tools/list", args.cursor ? { cursor: args.cursor } : undefined, { generation },
  );
  const result = response?.result;
  if (!result || !Array.isArray(result.tools)) throw new Error("MCP tools/list returned no tools array");
  const terms = query.split(/\s+/).filter(Boolean);
  const tools = result.tools
    .filter((tool: any) => terms.every(term => `${tool.name} ${tool.description || ""}`.toLowerCase().includes(term)))
    .map((tool: any) => ({
      name: tool.name,
      description: String(tool.description || "").replace(/\s+/g, " ").trim().slice(0, 160),
    }));
  return JSON.stringify({ tools, nextCursor: result.nextCursor }, null, 2);
}

export async function toolMcpCallTool(args: Record<string, any>, cwd: string): Promise<string> {
  const toolName = String(args.tool_name || "").trim();
  if (!toolName) {
    throw new Error("MCPCallTool requires tool_name");
  }
  const generation = await prepareMcpGateway(cwd);
  const response = await postMcpGateway("tools/call", {
    name: toolName,
    arguments: args.arguments && typeof args.arguments === "object" ? args.arguments : {},
  }, { generation });
  return mcpToolResultText(response?.result);
}
