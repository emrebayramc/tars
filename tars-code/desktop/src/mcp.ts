import { UnauthorizedError } from "@modelcontextprotocol/sdk/client/auth.js";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { SSEClientTransport } from "@modelcontextprotocol/sdk/client/sse.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import type { Tool } from "@modelcontextprotocol/sdk/types.js";
import { randomUUID } from "node:crypto";
import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";
import * as path from "node:path";

import type { HostMcp, KeyValueStore, McpGateway } from "../../overlay/extensions/tars-chat/src/host";
import { repositoryMcpServers, type McpServer } from "../../overlay/extensions/tars-chat/src/mcpConfig";
import { enrichedEnv } from "../../overlay/extensions/tars-chat/src/shellEnv";
import {
  createSignIn, isSignedIn, signOut, SignInNeededError, SLACK_URL, startSignIn, type SignInAttempt, type SignInServices,
} from "./mcpSignIn";

const CONNECT_TIMEOUT_MS = 20_000;
const SLACK_KEY = "desktop.slack";
/** Offered in every repository once the user connects it. */
const SLACK: McpServer = { name: "Slack", version: "1", kind: "http", url: SLACK_URL, sse: false, headers: {} };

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

export interface McpServerStatus {
  name: string;
  /** The address or command it runs at. */
  target: string;
  state: "connected" | "connecting" | "sign-in" | "failed" | "unused";
  signedIn: boolean;
  tools?: number;
  problem?: string;
}

function createTransport(server: McpServer, services: SignInServices, attempt?: SignInAttempt) {
  if (server.kind === "stdio") {
    const env = Object.fromEntries(
      Object.entries({ ...enrichedEnv(), ...server.env }).filter((entry): entry is [string, string] => entry[1] !== undefined),
    );
    return new StdioClientTransport({
      command: server.command, args: server.args, env, cwd: server.cwd, stderr: "ignore",
    });
  }
  // A server with its own credentials in the configuration does not need a sign-in.
  const configured = Object.keys(server.headers).some(name => name.toLowerCase() === "authorization");
  const options = {
    requestInit: { headers: server.headers },
    authProvider: configured ? undefined : createSignIn(server, services, attempt),
  };
  return server.sse
    ? new SSEClientTransport(new URL(server.url), options)
    : new StreamableHTTPClientTransport(new URL(server.url), options);
}

async function connect(server: McpServer, services: SignInServices, attempt?: SignInAttempt): Promise<Connection> {
  const client = new Client({ name: "TARS", version: "1.0.0" });
  const transport = createTransport(server, services, attempt);
  try {
    await client.connect(transport, { timeout: CONNECT_TIMEOUT_MS });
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
    if (!attempt || !(error instanceof UnauthorizedError) || transport instanceof StdioClientTransport) throw error;
    await transport.finishAuth(await attempt.code);
    return connect(server, services);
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
export function createMcp(services: SignInServices, state: KeyValueStore, notify: {
  warn(message: string): void;
  /** Resolves to true when the user wants to sign in now. */
  offerSignIn(message: string): Promise<boolean>;
}) {
  let repository: Repository | undefined;
  let attempt: SignInAttempt | undefined;
  /** How many tools each server had when the user connected it, by configuration version. */
  const checked = new Map<string, number>();

  function serversFor(root: string | undefined): McpServer[] {
    const servers = root ? repositoryMcpServers(root) : [];
    return state.get(SLACK_KEY) && !servers.some(server => server.name === SLACK.name) ? [...servers, SLACK] : servers;
  }

  /** Connect a server the user chose, opening the browser if it needs a sign-in. */
  async function signInAndConnect(server: McpServer): Promise<void> {
    attempt?.cancel();
    const started = attempt = await startSignIn();
    let connection: Connection;
    try {
      connection = await connect(server, services, started);
    } finally {
      started.cancel(); // Has no effect after a completed sign-in.
      if (attempt === started) attempt = undefined;
    }
    checked.set(server.version, connection.tools.length);
    if (server === SLACK) await state.update(SLACK_KEY, true);
    // A repository that is in use gets the tools right away.
    const previous = repository?.servers.get(server.name);
    if (!repository || !previous) {
      await connection.client.close();
      return;
    }
    previous.then(({ client }) => client.close()).catch(() => { });
    repository.servers.set(server.name, Promise.resolve(connection));
  }

  function report(server: McpServer, error: unknown): void {
    if (!(error instanceof SignInNeededError)) {
      notify.warn(`Could not connect to the MCP server "${server.name}": ${String(error)}`);
      return;
    }
    void notify.offerSignIn(error.message).then(async accepted => {
      if (accepted) await signInAndConnect(server);
    }).catch(problem => notify.warn(`Could not sign in to ${server.name}: ${String(problem)}`));
  }

  async function status(server: McpServer, root: string | undefined): Promise<McpServerStatus> {
    const shown = {
      name: server.name, target: server.kind === "http" ? server.url : [server.command, ...server.args].join(" "),
      signedIn: server.kind === "http" && await isSignedIn(services.secrets, server.url),
    };
    const connection = repository?.root === (root && path.resolve(root)) ? repository?.servers.get(server.name) : undefined;
    if (!connection) return { ...shown, state: "unused", tools: checked.get(server.version) };
    const pending = Symbol();
    try {
      const settled = await Promise.race([connection, Promise.resolve(pending)]);
      return typeof settled === "symbol" ? { ...shown, state: "connecting" } : { ...shown, state: "connected", tools: settled.tools.length };
    } catch (error) {
      return error instanceof SignInNeededError
        ? { ...shown, state: "sign-in" } : { ...shown, state: "failed", problem: String(error) };
    }
  }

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

  const hostMcp: HostMcp = {
    setRepositoryRoot: async requestedRoot => {
      const root = path.resolve(requestedRoot);
      const servers = serversFor(root);
      const version = JSON.stringify(servers);
      const changed = repository?.root !== root || repository.version !== version;
      if (changed) {
        close(repository);
        repository = { root, version, servers: new Map(servers.map(server => [server.name, connect(server, services)])) };
        for (const server of servers) repository.servers.get(server.name)?.catch(error => report(server, error));
      }
      return { changed, ready: async () => { await connections(); } };
    },
    startGateway,
  };

  const find = (name: string, root: string | undefined): McpServer => {
    const server = name === SLACK.name && !serversFor(root).some(other => other.name === name)
      ? SLACK : serversFor(root).find(other => other.name === name);
    if (!server) throw new Error(`There is no MCP server named "${name}" here anymore.`);
    return server;
  };

  return {
    ...hostMcp,
    /** The servers available in a repository. */
    list: (root: string | undefined) => Promise.all(serversFor(root).map(server => status(server, root))),
    connect: (name: string, root: string | undefined) => signInAndConnect(find(name, root)),
    cancelSignIn: () => attempt?.cancel(),
    /** Forget a sign-in. Slack is also taken off the list. */
    signOut: async (name: string, root: string | undefined): Promise<void> => {
      const server = find(name, root);
      checked.delete(server.version);
      if (server.kind === "http") await signOut(services.secrets, server.url);
      if (server === SLACK) await state.update(SLACK_KEY, undefined);
      const connection = repository?.servers.get(name);
      if (!connection) return;
      connection.then(({ client }) => client.close()).catch(() => { });
      const signedOut = Promise.reject<Connection>(new SignInNeededError(name));
      signedOut.catch(() => { });
      repository?.servers.set(name, signedOut);
    },
    dispose: () => { attempt?.cancel(); close(repository); repository = undefined; },
  };
}

export type Mcp = ReturnType<typeof createMcp>;
