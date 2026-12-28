import * as fs from "fs";
import * as os from "os";
import * as path from "path";

export type McpServer = {
  name: string;
  /** Changes whenever the configuration does. */
  version: string;
  /** Why it cannot be used as configured. */
  problem?: string;
} & (
  | { kind: "http"; url: string; sse: boolean; headers: Record<string, string> }
  | { kind: "stdio"; command: string; args: string[]; env: Record<string, string>; cwd: string }
);

const MAX_HEADER_FILE_BYTES = 64 * 1024;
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

function readHeaderFile(root: string, rawPath: string): string {
  const filePath = resolveHeaderFilePath(root, rawPath);
  const within = (folder: string, file: string) => {
    const relative = path.relative(folder, file);
    return relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
  };
  // The user allowed a file of the repository, which must not be a link to another one.
  if (within(root, filePath) && !within(fs.realpathSync(root), fs.realpathSync(filePath))) {
    throw new Error(`${filePath} links to a file outside the repository.`);
  }
  const found = fs.statSync(filePath);
  if (!found.isFile() || found.size > MAX_HEADER_FILE_BYTES) throw new Error(`${filePath} is not a small text file.`);
  return fs.readFileSync(filePath, "utf-8").trim();
}

/** Puts the files that headers name in place. Call it only for a server the user allowed. */
export function resolveHeaders(root: string, headers: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(headers).map(([key, raw]) => [
    key, raw.replace(HEADER_FILE_REFERENCE_RE, (_match, rawPath: string) => readHeaderFile(root, rawPath)),
  ]));
}

export function headerFiles(headers: Record<string, string>): string[] {
  return Object.values(headers).flatMap(raw => [...raw.matchAll(HEADER_FILE_REFERENCE_RE)].map(match => match[1].trim()));
}

/** Both names are in use for the list of servers. */
function readServers(text: string): Record<string, unknown> {
  const parsed = JSON.parse(text);
  return { ...parsed?.mcpServers, ...parsed?.servers };
}

const isText = (value: unknown): value is string | undefined => value === undefined || value === null || typeof value === "string";

/** The MCP servers in this repository's `.tars/mcp.json`. */
export function repositoryMcpServers(root: string): McpServer[] {
  const filePath = path.join(root, ".tars", "mcp.json");
  if (!fs.existsSync(filePath)) return [];
  const text = fs.readFileSync(filePath, "utf-8");
  let servers: Record<string, unknown>;
  try {
    servers = readServers(text);
  } catch (error) {
    // The rest of the message can quote the file, which can hold keys.
    const place = /line \d+ column \d+/.exec(String(error));
    // Listed like a server, so that the user and the model see why the others are missing.
    return [{
      name: ".tars/mcp.json", version: text, kind: "stdio", command: "", args: [], env: {}, cwd: root,
      problem: `This file is not valid JSON${place ? ` (${place[0]})` : ""}, so none of its servers work.`,
    }];
  }
  return Object.entries(servers).map(([name, entry]) => {
    const version = JSON.stringify(entry);
    const { url, command, cwd, transport, args, env, headers } = (entry ?? {}) as Record<string, unknown>;
    if (url && typeof url === "string") {
      return { name, version, kind: "http", url, sse: transport === "sse", headers: asStringMap(headers) };
    }
    const valid = !url && typeof command === "string" && command.trim() && isText(cwd);
    return {
      name, version, kind: "stdio", command: valid ? command.trim() : "", args: asStringArray(args), env: asStringMap(env),
      cwd: path.resolve(root, valid ? (cwd || "").trim() : ""),
      problem: valid ? undefined : "Its entry in .tars/mcp.json needs a command or a url.",
    };
  });
}
