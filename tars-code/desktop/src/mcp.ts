import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { SSEClientTransport } from "@modelcontextprotocol/sdk/client/sse.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import type { Tool } from "@modelcontextprotocol/sdk/types.js";
import { randomUUID } from "node:crypto";
import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";
import * as path from "node:path";

import type { HostMcp, McpGateway } from "../../overlay/extensions/tars-chat/src/host";
import { repositoryMcpServers, type McpServer } from "../../overlay/extensions/tars-chat/src/mcpConfig";
import { enrichedEnv } from "../../overlay/extensions/tars-chat/src/shellEnv";

const CONNECT_TIMEOUT_MS = 20_000;

interface Connection {
  client: Client;
  tools: Tool[];
}

interface Repository {
  root: string;
  version: string;
  servers: Map<string, Promise<Connection>>;
}

interface JsonRpcRequest {
  id?: string | number;
  method?: string;
  params?: Record<string, unknown>;
}

function createTransport(server: McpServer) {
  if (server.kind === "stdio") {
    const env = Object.fromEntries(
      Object.entries({ ...enrichedEnv(), ...server.env }).filter((entry): entry is [string, string] => entry[1] !== undefined),
    );
    return new StdioClientTransport({
      command: server.command, args: server.args, env, cwd: server.cwd, stderr: "ignore",
    });
  }
  const options = { requestInit: { headers: server.headers } };
  return server.sse
    ? new SSEClientTransport(new URL(server.url), options)
    : new StreamableHTTPClientTransport(new URL(server.url), options);
}

async function connect(server: McpServer): Promise<Connection> {
  const client = new Client({ name: "TARS", version: "1.0.0" });
  try {
    await client.connect(createTransport(server), { timeout: CONNECT_TIMEOUT_MS });
    const tools: Tool[] = [];
    let cursor: string | undefined;
    do {
      const page = await client.listTools(cursor ? { cursor } : undefined, { timeout: CONNECT_TIMEOUT_MS });
      tools.push(...page.tools);
      cursor = page.nextCursor;
    } while (cursor);
    return { client, tools };
  } catch (error) {
    await client.close();
    throw error;
  }
}

function close(repository: Repository | undefined): void {
  for (const connection of repository?.servers.values() ?? []) {
    // A server that never connected was already closed and reported.
    connection.then(({ client }) => client.close()).catch(() => { });
  }
}

async function readBody(request: IncomingMessage): Promise<JsonRpcRequest> {
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(chunk as Buffer);
  return JSON.parse(Buffer.concat(chunks).toString("utf8")) as JsonRpcRequest;
}

/** Runs the selected repository's MCP servers and offers their tools through one local endpoint. */
export function createMcp(warn: (message: string) => void): HostMcp & { dispose(): void } {
  let repository: Repository | undefined;

  async function connections(): Promise<[string, Connection][]> {
    const found: [string, Connection][] = [];
    for (const [name, connection] of repository?.servers ?? []) {
      try {
        found.push([name, await connection]);
      } catch {
        // Reported once when the repository was selected.
      }
    }
    return found;
  }

  async function handle({ method, params = {} }: JsonRpcRequest): Promise<unknown> {
    if (method === "initialize") {
      return {
        protocolVersion: params.protocolVersion,
        capabilities: { tools: {} },
        serverInfo: { name: "TARS MCP gateway", version: "1.0.0" },
      };
    }
    if (method === "tools/list") {
      const tools: Tool[] = [];
      for (const [server, connection] of await connections()) {
        for (const tool of connection.tools) tools.push({ ...tool, name: `${server}_${tool.name}` });
      }
      return { tools };
    }
    if (method === "tools/call") {
      for (const [server, connection] of await connections()) {
        const tool = connection.tools.find(candidate => `${server}_${candidate.name}` === params.name);
        if (!tool) continue;
        return connection.client.callTool({
          name: tool.name, arguments: params.arguments as Record<string, unknown> | undefined,
        });
      }
      throw new Error(`Unknown MCP tool: ${String(params.name)}`);
    }
    throw new Error(`Unsupported MCP method: ${String(method)}`);
  }

  async function startGateway(): Promise<McpGateway> {
    // The path is a secret, so other programs on this computer cannot use the tools.
    const endpoint = `/${randomUUID()}`;
    const session = randomUUID();
    const server = createServer((request, response) => {
      void (async () => {
        if (request.method !== "POST" || request.url !== endpoint) {
          response.writeHead(404).end();
          return;
        }
        const message = await readBody(request);
        if (message.id === undefined) {
          response.writeHead(202).end();
          return;
        }
        let reply: Record<string, unknown>;
        try {
          reply = { result: await handle(message) };
        } catch (error) {
          reply = { error: { code: -32000, message: error instanceof Error ? error.message : String(error) } };
        }
        response.writeHead(200, { "Content-Type": "application/json", "Mcp-Session-Id": session });
        response.end(JSON.stringify({ jsonrpc: "2.0", id: message.id, ...reply }));
      })().catch(error => { response.writeHead(400).end(String(error)); });
    });
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", resolve);
    });
    return {
      address: `http://127.0.0.1:${(server.address() as AddressInfo).port}${endpoint}`,
      dispose: () => { server.close(); },
    };
  }

  return {
    setRepositoryRoot: async requestedRoot => {
      const root = path.resolve(requestedRoot);
      const servers = repositoryMcpServers(root);
      const version = JSON.stringify(servers);
      const changed = repository?.root !== root || repository.version !== version;
      if (changed) {
        close(repository);
        repository = { root, version, servers: new Map(servers.map(server => [server.name, connect(server)])) };
        for (const [name, connection] of repository.servers) {
          connection.catch(error => warn(`Could not connect to the MCP server "${name}": ${String(error)}`));
        }
      }
      return { changed, ready: async () => { await connections(); } };
    },
    startGateway,
    dispose: () => { close(repository); repository = undefined; },
  };
}
