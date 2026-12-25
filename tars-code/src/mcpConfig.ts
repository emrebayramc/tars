import * as fs from "fs";
import * as os from "os";
import * as path from "path";

interface McpServerConfig {
  transport?: string;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  cwd?: string;
  url?: string;
  headers?: Record<string, string>;
}

interface McpConfig {
  mcpServers?: Record<string, McpServerConfig>;
  servers?: Record<string, McpServerConfig>;
}

export type McpServer = {
  name: string;
  /** Changes whenever the configuration does. */
  version: string;
} & (
  | { kind: "http"; url: string; sse: boolean; headers: Record<string, string> }
  | { kind: "stdio"; command: string; args: string[]; env: Record<string, string>; cwd: string }
);

const HEADER_FILE_REFERENCE_RE = /\$\{file:([^}]+)\}/g;

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string") ? value : [];
}

function asStringMap(value: unknown): Record<string, string> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return {};
  }
  return Object.fromEntries(Object.entries(value).filter(([, raw]) => typeof raw === "string"));
}

function resolveHeaderFilePath(root: string, rawPath: string): string {
  const trimmed = rawPath.trim();
  return trimmed.startsWith("~/") ? path.join(os.homedir(), trimmed.slice(2)) : path.resolve(root, trimmed);
}

function resolveHeaders(root: string, value: unknown): Record<string, string> {
  return Object.fromEntries(Object.entries(asStringMap(value)).map(([key, raw]) => [
    key,
    raw.replace(HEADER_FILE_REFERENCE_RE, (_match, rawPath: string) =>
      fs.readFileSync(resolveHeaderFilePath(root, rawPath), "utf-8").trim()),
  ]));
}

function readServers(root: string): Record<string, McpServerConfig> {
  const filePath = path.join(root, ".tars", "mcp.json");
  if (!fs.existsSync(filePath)) {
    return {};
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf-8")) as McpConfig | null;
    return parsed?.servers || parsed?.mcpServers || {};
  } catch {
    return {};
  }
}

/** Every configured entry, including ones without a usable command or URL. */
export function repositoryMcpVersions(root: string): { label: string; version: string }[] {
  return Object.entries(readServers(root)).map(([label, server]) => ({ label, version: JSON.stringify(server) }));
}

/** The MCP servers in this repository's `.tars/mcp.json`. */
export function repositoryMcpServers(root: string): McpServer[] {
  const servers: McpServer[] = [];
  for (const [name, server] of Object.entries(readServers(root))) {
    const version = JSON.stringify(server);
    if (server.url) {
      servers.push({
        name, version, kind: "http", url: server.url, sse: server.transport === "sse",
        headers: resolveHeaders(root, server.headers),
      });
      continue;
    }
    const command = (server.command || "").trim();
    if (!command) continue;
    servers.push({
      name, version, kind: "stdio", command,
      args: asStringArray(server.args), env: asStringMap(server.env), cwd: path.resolve(root, (server.cwd || "").trim()),
    });
  }
  return servers;
}
