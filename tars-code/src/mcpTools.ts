import * as fs from "fs";
import * as path from "path";
import { host } from "./host";
import { isMcpRateLimited, MCP_RATE_LIMIT_TERMINAL, mcpToolResultText } from "./mcpResult";

/** Both names are in use for the list of servers. */
const SERVER_KEYS = ["mcpServers", "servers"];
const MCP_SERVER_NAME_RE = /^[A-Za-z0-9_.-]{1,80}$/;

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
  data.mcpServers ||= {};
  for (const key of SERVER_KEYS) {
    if (data[key] && (typeof data[key] !== "object" || Array.isArray(data[key]))) {
      throw new Error(`MCP config ${key} must be an object`);
    }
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
  for (const server of SERVER_KEYS.flatMap(key => Object.values(out[key] || {}))) {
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

  if (operation === "list") {
    return JSON.stringify({
      path: configPath,
      config: redactedMcpConfig(data),
    }, null, 2);
  }

  const name = requireMcpName(args.name);
  if (operation === "remove") {
    const holders = SERVER_KEYS.map(key => data[key]).filter(servers => servers && Object.hasOwn(servers, name));
    const removed = holders.length > 0;
    for (const servers of holders) delete servers[name];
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
    const key = data.servers && Object.hasOwn(data.servers, name) ? "servers" : "mcpServers";
    data[key][name] = server;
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

export async function toolMcpListTools(args: Record<string, any>, cwd: string): Promise<string> {
  const toolName = String(args.tool_name || "").trim();
  const query = String(args.query || "").trim().toLowerCase();
  if (toolName && query) {
    throw new Error("MCPListTools accepts either tool_name or query, not both");
  }
  const { tools: available, unavailable } = await host().mcp.listTools(cwd);
  if (toolName) {
    return JSON.stringify({ tools: available.filter(tool => tool.name === toolName), unavailable }, null, 2);
  }
  const terms = query.split(/\s+/).filter(Boolean);
  const matches = (tool: { name: string; description?: string }) => {
    const text = `${tool.name} ${tool.description || ""}`.toLowerCase();
    return terms.filter(term => text.includes(term)).length;
  };
  // Best match first: a search rarely uses exactly the words of a tool's description.
  const tools = available
    .map(tool => ({ tool, score: matches(tool) }))
    .filter(({ score }) => !terms.length || score > 0)
    .sort((a, b) => b.score - a.score)
    .map(({ tool }) => ({
      name: tool.name,
      description: String(tool.description || "").replace(/\s+/g, " ").trim().slice(0, 160),
    }));
  const note = !tools.length && available.length
    ? { note: `None of the ${available.length} available tools match this query. List them without a query.` } : {};
  return JSON.stringify({ tools, ...note, unavailable }, null, 2);
}

export async function toolMcpCallTool(args: Record<string, any>, cwd: string): Promise<string> {
  const toolName = String(args.tool_name || "").trim();
  if (!toolName) {
    throw new Error("MCPCallTool requires tool_name");
  }
  const input = args.arguments && typeof args.arguments === "object" ? args.arguments : {};
  try {
    return mcpToolResultText(await host().mcp.callTool(cwd, toolName, input));
  } catch (error) {
    if (isMcpRateLimited(error)) throw new Error(MCP_RATE_LIMIT_TERMINAL);
    throw error;
  }
}
