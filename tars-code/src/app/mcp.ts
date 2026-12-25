import { UnauthorizedError } from "@modelcontextprotocol/sdk/client/auth.js";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { SSEClientTransport } from "@modelcontextprotocol/sdk/client/sse.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { McpError, type Tool } from "@modelcontextprotocol/sdk/types.js";
import { createHash, randomUUID } from "node:crypto";
import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";
import * as path from "node:path";

import type { HostMcp, KeyValueStore, McpGateway } from "../host";
import { repositoryMcpServers, type McpServer } from "../mcpConfig";
import { enrichedEnv } from "../shellEnv";
import {
  ClientNeededError, createSignIn, isSignedIn, signOut, SignInNeededError, SLACK_URL, startSignIn, type SignInAttempt, type SignInServices,
} from "./mcpSignIn";

const CONNECT_TIMEOUT_MS = 20_000;
const SLACK_KEY = "desktop.slack";
const ALLOWED_KEY = "desktop.mcpAllowed";
/** Offered in every repository once the user connects it. */
const SLACK: McpServer = { name: "Slack", version: "1", kind: "http", url: SLACK_URL, sse: false, headers: {}, headerFiles: [] };

interface Connection {
  client: Client;
  tools: Tool[];
}

interface Repository {
  root: string;
  version: string;
  /** A connection that closes leaves this list, and the next use starts a new one. */
  servers: Map<string, Promise<Connection>>;
}

class NotAllowedError extends Error {
  constructor(server: string) {
    super(`${server} is not allowed to run. Connect it in Settings to allow it.`);
  }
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
  state: "connected" | "connecting" | "sign-in" | "blocked" | "failed" | "unused";
  signedIn: boolean;
  tools?: number;
  problem?: string;
}

const targetOf = (server: McpServer) => server.kind === "http" ? server.url : [server.command, ...server.args].join(" ");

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
  if (server.problem) throw new Error(server.problem);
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
    if (attempt && error instanceof ClientNeededError) {
      await error.enter();
      return connect(server, services, attempt);
    }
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
  /** Resolves to true when the user lets this repository use these servers. */
  allowServers(root: string, servers: string[]): Promise<boolean>;
}) {
  let repository: Repository | undefined;
  let attempt: SignInAttempt | undefined;
  /** How many tools each server had when the user connected it, by configuration version. */
  const checked = new Map<string, number>();
  /** What the user was asked since the app started. */
  const asked = new Map<string, Promise<boolean>>();

  function serversFor(root: string | undefined): McpServer[] {
    const servers = root ? repositoryMcpServers(root) : [];
    return state.get(SLACK_KEY) && !servers.some(server => server.name === SLACK.name) ? [...servers, SLACK] : servers;
  }

  /** Only a digest is saved, because the configuration can hold keys. */
  const fingerprint = (root: string, { name, version }: McpServer) =>
    createHash("sha256").update(JSON.stringify([root, name, version])).digest("hex");
  const allowedServers = () => state.get<string[]>(ALLOWED_KEY) ?? [];
  const isAllowed = (root: string, server: McpServer) => server === SLACK || allowedServers().includes(fingerprint(root, server));

  async function allow(root: string, servers: McpServer[]): Promise<void> {
    await state.update(ALLOWED_KEY, [...new Set([...allowedServers(), ...servers.map(server => fingerprint(root, server))])]);
  }

  /** A cloned repository can name any program, so the user decides before its servers start. */
  function askToAllow(root: string, servers: McpServer[]): Promise<boolean> {
    const key = servers.map(server => fingerprint(root, server)).join();
    const answer = asked.get(key) ?? notify.allowServers(root, servers.map(server => {
      const files = server.kind === "http" && server.headerFiles.length ? ` (receives ${server.headerFiles.join(", ")})` : "";
      // On one line, so that a name cannot push the real command out of sight.
      return `${server.name}: ${targetOf(server)}${files}`.replace(/\s+/g, " ");
    })).then(async accepted => {
      if (accepted) await allow(root, servers);
      return accepted;
    });
    asked.set(key, answer);
    return answer;
  }

  function keep(target: Repository, server: McpServer, connection: Promise<Connection>): void {
    target.servers.set(server.name, connection);
    connection.then(({ client }) => {
      client.onclose = () => {
        if (repository !== target || target.servers.get(server.name) !== connection) return;
        target.servers.delete(server.name);
        checked.delete(server.version);
      };
    }).catch(() => { }); // Whoever started the connection reports this.
  }

  const inUse = (root: string | undefined) => root && repository?.root === path.resolve(root) ? repository : undefined;

  /** Connect a server the user chose, opening the browser if it needs a sign-in. */
  async function signInAndConnect(server: McpServer, root: string | undefined): Promise<void> {
    if (root && !isAllowed(path.resolve(root), server)) await allow(path.resolve(root), [server]);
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
    const target = inUse(root);
    if (!target) {
      await connection.client.close();
      return;
    }
    const previous = target.servers.get(server.name);
    keep(target, server, Promise.resolve(connection));
    previous?.then(({ client }) => client.close()).catch(() => { });
  }

  function report(root: string, server: McpServer, error: unknown): void {
    if (error instanceof NotAllowedError) return;
    if (!(error instanceof SignInNeededError)) {
      notify.warn(`Could not connect to the MCP server "${server.name}": ${String(error)}`);
      return;
    }
    void notify.offerSignIn(error.message).then(async accepted => {
      if (accepted) await signInAndConnect(server, root);
    }).catch(problem => notify.warn(`Could not sign in to ${server.name}: ${String(problem)}`));
  }

  async function status(server: McpServer, root: string | undefined): Promise<McpServerStatus> {
    const shown = {
      name: server.name, target: targetOf(server),
      signedIn: server.kind === "http" && await isSignedIn(services.secrets, server.url),
    };
    const connection = inUse(root)?.servers.get(server.name);
    if (!connection) return { ...shown, state: "unused", tools: checked.get(server.version) };
    const pending = Symbol();
    try {
      const settled = await Promise.race([connection, Promise.resolve(pending)]);
      return typeof settled === "symbol" ? { ...shown, state: "connecting" } : { ...shown, state: "connected", tools: settled.tools.length };
    } catch (error) {
      if (error instanceof SignInNeededError) return { ...shown, state: "sign-in" };
      return { ...shown, state: error instanceof NotAllowedError ? "blocked" : "failed", problem: String(error) };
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
        try {
          return await connection.client.callTool({
            name: tool.name, arguments: params.arguments as Record<string, unknown> | undefined,
          });
        } catch (error) {
          // An error the server itself sent means the connection works. After any other, start a new one.
          if (!(error instanceof McpError)) await connection.client.close();
          throw error;
        }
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
      })().catch(error => {
        console.error(`MCP request failed: ${String(error)}`);
        response.writeHead(400).end("Invalid request");
      });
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
        repository = { root, version, servers: new Map() };
      }
      const target = repository!;
      const missing = servers.filter(server => !target.servers.has(server.name));
      const unknown = missing.filter(server => !isAllowed(root, server));
      const allowed = unknown.length ? askToAllow(root, unknown) : undefined;
      for (const server of missing) {
        const connection = unknown.includes(server) ? allowed!.then(accepted => {
          if (!accepted) throw new NotAllowedError(server.name);
          return connect(server, services);
        }) : connect(server, services);
        keep(target, server, connection);
        connection.catch(error => report(root, server, error));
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
    connect: (name: string, root: string | undefined) => signInAndConnect(find(name, root), root),
    cancelSignIn: () => attempt?.cancel(),
    /** Forget a sign-in. Slack is also taken off the list. */
    signOut: async (name: string, root: string | undefined): Promise<void> => {
      const server = find(name, root);
      checked.delete(server.version);
      if (server.kind === "http") await signOut(services.secrets, server.url);
      if (server === SLACK) await state.update(SLACK_KEY, undefined);
      const target = inUse(root);
      const connection = target?.servers.get(name);
      if (!target || !connection) return;
      keep(target, server, Promise.reject(new SignInNeededError(name)));
      connection.then(({ client }) => client.close()).catch(() => { });
    },
    dispose: () => { attempt?.cancel(); close(repository); repository = undefined; },
  };
}

export type Mcp = ReturnType<typeof createMcp>;
