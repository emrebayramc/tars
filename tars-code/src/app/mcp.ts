import { UnauthorizedError } from "@modelcontextprotocol/sdk/client/auth.js";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { SSEClientTransport } from "@modelcontextprotocol/sdk/client/sse.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { McpError, type Tool } from "@modelcontextprotocol/sdk/types.js";
import { createHash } from "node:crypto";
import * as path from "node:path";

import { describeError } from "../backendConfig";
import type { HostMcp, KeyValueStore } from "../host";
import { headerFiles, repositoryMcpServers, resolveHeaders, type McpServer } from "../mcpConfig";
import { isMcpRateLimited } from "../mcpResult";
import { enrichedEnv } from "../shellEnv";
import {
  ClientNeededError, createSignIn, isSignedIn, signOut, SignInNeededError, SLACK_URL, startSignIn, type SignInAttempt, type SignInServices,
} from "./mcpSignIn";

/** What a failed connection to an MCP server means to the user. */
export const UNREACHABLE = "its address can’t be reached.";
const CONNECT_TIMEOUT_MS = 20_000;
const RETRY_AFTER_MS = 60_000;
const SLACK_KEY = "desktop.slack";
const ALLOWED_KEY = "desktop.mcpAllowed";
/** Offered in every repository once the user connects it. */
const SLACK: McpServer = { name: "Slack", version: "1", kind: "http", url: SLACK_URL, sse: false, headers: {} };

interface Connection {
  client: Client;
  tools: Tool[];
}

/** One started server. */
interface Running {
  version: string;
  connection: Promise<Connection>;
  failedAt?: number;
}

type Repository = Map<string, Running>;

class NotAllowedError extends Error {
  constructor(server: string) {
    super(`The user did not allow ${server} to run. They can connect it in Settings.`);
  }
}

export interface McpServerStatus {
  name: string;
  /** Names this exact configuration, so that a button cannot act on another one. */
  id: string;
  /** The address or command it runs at. */
  target: string;
  state: "connected" | "connecting" | "sign-in" | "blocked" | "failed" | "unused";
  signedIn: boolean;
  /** The user is connecting it now and can cancel that. */
  cancellable?: boolean;
  /** Connecting it may open a sign-in page, which can be cancelled. */
  signsIn: boolean;
  tools?: number;
  problem?: string;
}

/** Running server programs. */
const programs = new Set<StdioClientTransport>();

const targetOf = (server: McpServer) => server.kind === "http" ? server.url : [server.command, ...server.args].join(" ");

/** On one line and without invisible characters, so that a repository cannot push the real command out of sight. */
const oneLine = (text: string) => text.replace(/[\s\p{C}]+/gu, " ");

/** Everything that decides what a server does. */
function describe(root: string, server: McpServer): string {
  const files = server.kind === "http" ? headerFiles(server.headers) : [];
  const details = server.kind === "http" ? [server.url, ...files.length ? [`(receives ${files.join(", ")})`] : []] : [
    ...Object.entries(server.env).map(([name, value]) => `${name}=${value}`), targetOf(server),
    ...server.cwd === root ? [] : [`(in ${server.cwd})`],
  ];
  return oneLine(details.join(" "));
}

function createTransport(root: string, server: McpServer, services: SignInServices, attempt?: SignInAttempt) {
  if (server.kind === "stdio") {
    const env = Object.fromEntries(
      Object.entries({ ...enrichedEnv(), ...server.env }).filter((entry): entry is [string, string] => entry[1] !== undefined),
    );
    const program = new StdioClientTransport({
      command: server.command, args: server.args, env, cwd: server.cwd, stderr: "ignore",
    });
    programs.add(program);
    program.onclose = () => { programs.delete(program); };
    return program;
  }
  // A server with its own credentials in the configuration does not need a sign-in.
  const configured = Object.keys(server.headers).some(name => name.toLowerCase() === "authorization");
  const options = {
    requestInit: { headers: resolveHeaders(root, server.headers) },
    authProvider: configured ? undefined : createSignIn(server, services, attempt),
  };
  return server.sse
    ? new SSEClientTransport(new URL(server.url), options)
    : new StreamableHTTPClientTransport(new URL(server.url), options);
}

async function connect(root: string, server: McpServer, services: SignInServices, attempt?: SignInAttempt): Promise<Connection> {
  if (server.problem) throw new Error(server.problem);
  const client = new Client({ name: "TARS", version: "1.0.0" });
  const transport = createTransport(root, server, services, attempt);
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
    if (server.kind === "stdio" && (error as NodeJS.ErrnoException).code === "ENOENT") {
      throw new Error(`TARS could not find the program "${server.command}" or its folder.`);
    }
    if (attempt && error instanceof ClientNeededError) {
      await error.enter();
      return connect(root, server, services, attempt);
    }
    if (!attempt || !(error instanceof UnauthorizedError) || transport instanceof StdioClientTransport) throw error;
    await transport.finishAuth(await attempt.code);
    return connect(root, server, services);
  }
}

/** Closing gives a program time to finish, which an app that quits does not have. */
function stopPrograms(): void {
  for (const { pid } of programs) {
    try {
      if (pid) process.kill(pid);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ESRCH") console.error(`Could not stop an MCP server: ${String(error)}`);
    }
  }
}

function close(running: Running | undefined): void {
  // A server that never connected was already closed and reported.
  running?.connection.then(({ client }) => client.close()).catch(() => { });
}

/** Runs the MCP servers of each repository that uses them. */
export function createMcp(services: SignInServices, state: KeyValueStore, notify: {
  warn(message: string): void;
  /** Resolves to true when the user wants to sign in now. */
  offerSignIn(message: string): Promise<boolean>;
  /** Whether the user lets this repository use these servers. Undefined when nobody could answer. */
  allowServers(root: string, servers: string[]): Promise<boolean | undefined>;
}) {
  const repositories = new Map<string, Repository>();
  let attempt: SignInAttempt | undefined;
  /** The fingerprint of the server that `attempt` is for. */
  let attemptFor: string | undefined;
  /** Servers the user said no to since the app started. */
  const declined = new Set<string>();
  /** Servers whose problem the user has seen. */
  const reported = new Set<string>();

  function serversFor(root: string | undefined): McpServer[] {
    const servers = root ? repositoryMcpServers(root) : [];
    return state.get(SLACK_KEY) && !servers.some(server => server.name === SLACK.name) ? [...servers, SLACK] : servers;
  }

  /** Only a digest is saved, because the configuration can hold keys. */
  const fingerprint = (root: string, { name, version }: McpServer) =>
    createHash("sha256").update(JSON.stringify([root, name, version])).digest("hex");
  const allowedServers = () => state.get<string[]>(ALLOWED_KEY) ?? [];
  /** A server with a problem never runs. */
  const isAllowed = (root: string, server: McpServer) =>
    server === SLACK || !!server.problem || allowedServers().includes(fingerprint(root, server));

  async function allow(root: string, servers: McpServer[]): Promise<void> {
    await state.update(ALLOWED_KEY, [...new Set([...allowedServers(), ...servers.map(server => fingerprint(root, server))])]);
  }

  /** A cloned repository can name any program, so the user decides before its servers start. */
  async function askToAllow(root: string, servers: McpServer[]): Promise<boolean | undefined> {
    const accepted = await notify.allowServers(root, servers.map(server => `${oneLine(server.name)}: ${describe(root, server)}`));
    if (accepted) await allow(root, servers);
    if (accepted === false) {
      for (const server of servers) declined.add(fingerprint(root, server));
      notify.warn(`Not using these MCP servers: ${servers.map(server => server.name).join(", ")}. You can still connect them in Settings.`);
    }
    return accepted;
  }

  function repositoryAt(root: string): Repository {
    const repository = repositories.get(root) ?? new Map<string, Running>();
    repositories.set(root, repository);
    return repository;
  }

  function keep(root: string, server: McpServer, connection: Promise<Connection>): void {
    const repository = repositoryAt(root);
    const running: Running = { version: server.version, connection };
    close(repository.get(server.name));
    repository.set(server.name, running);
    connection.then(({ client }) => {
      reported.delete(fingerprint(root, server));
      // The next use starts a new connection.
      client.onclose = () => { if (repository.get(server.name) === running) repository.delete(server.name); };
    }, () => { running.failedAt = Date.now(); }); // Whoever started the connection reports this.
  }

  /** Connect a server the user chose, opening the browser if it needs a sign-in. */
  async function signInAndConnect(server: McpServer, root: string | undefined): Promise<void> {
    if (root && !isAllowed(root, server)) await allow(root, [server]);
    attempt?.cancel();
    const started = attempt = startSignIn();
    attemptFor = fingerprint(root ?? "", server);
    let connection: Connection;
    try {
      connection = await connect(root ?? "", server, services, started);
    } finally {
      started.cancel(); // Has no effect after a completed sign-in.
      if (attempt === started) attempt = undefined;
    }
    if (server === SLACK) await state.update(SLACK_KEY, true);
    if (root) keep(root, server, Promise.resolve(connection));
    else await connection.client.close();
  }

  function report(root: string, server: McpServer, error: unknown): void {
    const key = fingerprint(root, server);
    if (error instanceof NotAllowedError || reported.has(key)) return;
    reported.add(key);
    if (!(error instanceof SignInNeededError)) {
      notify.warn(`Could not connect to the MCP server "${server.name}": ${describeError(error, UNREACHABLE)}`);
      return;
    }
    void notify.offerSignIn(error.message).then(async accepted => {
      if (accepted) await signInAndConnect(server, root);
    }).catch(problem => notify.warn(`Could not sign in to ${server.name}: ${describeError(problem, UNREACHABLE)}`));
  }

  async function status(server: McpServer, root: string | undefined): Promise<McpServerStatus> {
    const shown = {
      name: server.name, id: fingerprint(root ?? "", server),
      // Until the user allows it, show all of what connecting would allow.
      target: root && !isAllowed(root, server) ? describe(root, server) : targetOf(server),
      signsIn: server.kind === "http",
      signedIn: server.kind === "http" && await isSignedIn(services.secrets, server.url),
    };
    if (attempt && attemptFor === shown.id) return { ...shown, state: "connecting", cancellable: shown.signsIn };
    const running = root ? repositories.get(root)?.get(server.name) : undefined;
    if (running?.version !== server.version) return { ...shown, state: server.problem ? "failed" : "unused", problem: server.problem };
    const pending = Symbol();
    try {
      const settled = await Promise.race([running.connection, Promise.resolve(pending)]);
      return typeof settled === "symbol" ? { ...shown, state: "connecting" } : { ...shown, state: "connected", tools: settled.tools.length };
    } catch (error) {
      if (error instanceof SignInNeededError) return { ...shown, state: "sign-in" };
      return { ...shown, state: error instanceof NotAllowedError ? "blocked" : "failed", problem: describeError(error, UNREACHABLE) };
    }
  }

  /** Start what this repository is missing, stop what it no longer has, and wait for the rest. */
  async function connections(root: string): Promise<{ found: [string, Connection][]; unavailable: Record<string, string> }> {
    const repository = repositoryAt(root);
    const servers = serversFor(root);
    for (const [name, running] of repository) {
      if (servers.some(server => server.name === name && server.version === running.version)) continue;
      repository.delete(name);
      close(running);
    }
    const missing = servers.filter(server => {
      const running = repository.get(server.name);
      return !running || (running.failedAt && Date.now() - running.failedAt > RETRY_AFTER_MS);
    });
    const unknown = missing.filter(server => !isAllowed(root, server) && !declined.has(fingerprint(root, server)));
    const answer = unknown.length ? askToAllow(root, unknown) : undefined;
    for (const server of missing) {
      const connection = (async () => {
        if (!isAllowed(root, server) && !(unknown.includes(server) && await answer)) throw new NotAllowedError(server.name);
        return connect(root, server, services);
      })();
      keep(root, server, connection);
      connection.catch(error => report(root, server, error));
    }
    const found: [string, Connection][] = [];
    const unavailable: Record<string, string> = {};
    for (const [name, { connection }] of [...repository]) {
      try {
        found.push([name, await connection]);
      } catch (error) {
        // The user saw this once, when it failed.
        unavailable[name] = describeError(error, UNREACHABLE);
      }
    }
    return { found, unavailable };
  }

  const hostMcp: HostMcp = {
    listTools: async root => {
      const { found, unavailable } = await connections(path.resolve(root));
      return { tools: found.flatMap(([server, { tools }]) => tools.map(tool => ({ ...tool, name: `${server}_${tool.name}` }))), unavailable };
    },
    callTool: async (root, name, args) => {
      for (const [server, { client, tools }] of (await connections(path.resolve(root))).found) {
        const tool = tools.find(candidate => `${server}_${candidate.name}` === name);
        if (!tool) continue;
        try {
          return await client.callTool({ name: tool.name, arguments: args });
        } catch (error) {
          // An error the server itself sent means the connection works. After any other, start a new one.
          if (!(error instanceof McpError) && !isMcpRateLimited(error)) await client.close();
          throw error;
        }
      }
      throw new Error(`Unknown MCP tool: ${name}`);
    },
  };

  /** The server a button in Settings stands for. Slack has no `id` before it is connected. */
  function find(name: string, id: string | undefined, root: string | undefined): McpServer {
    const server = serversFor(root).find(other => other.name === name) ?? (name === SLACK.name ? SLACK : undefined);
    if (!server || (server !== SLACK && fingerprint(root ?? "", server) !== id)) {
      throw new Error(`The MCP server "${name}" changed. Check it in the list and try again.`);
    }
    return server;
  }

  const resolved = (root: string | undefined) => root && path.resolve(root);

  return {
    ...hostMcp,
    /** The servers available in a repository. */
    list: (folder: string | undefined) => {
      const root = resolved(folder);
      return Promise.all(serversFor(root).map(server => status(server, root)));
    },
    connect: async (name: string, id: string | undefined, folder: string | undefined) =>
      signInAndConnect(find(name, id, resolved(folder)), resolved(folder)),
    cancelSignIn: () => attempt?.cancel(),
    /** Forget a sign-in. Slack is also taken off the list. */
    signOut: async (name: string, id: string | undefined, folder: string | undefined): Promise<void> => {
      const server = find(name, id, resolved(folder));
      if (server.kind !== "http") return;
      await signOut(services.secrets, server.url);
      if (server === SLACK) await state.update(SLACK_KEY, undefined);
      // The sign-in was for the address, whichever repository uses it.
      for (const [root, repository] of repositories) {
        for (const other of [...serversFor(root), SLACK]) {
          if (other.kind !== "http" || other.url !== server.url || !repository.has(other.name)) continue;
          keep(root, other, Promise.reject(new SignInNeededError(other.name)));
        }
      }
    },
    dispose: () => {
      attempt?.cancel();
      stopPrograms();
      for (const repository of repositories.values()) for (const running of repository.values()) close(running);
      repositories.clear();
    },
  };
}

export type Mcp = ReturnType<typeof createMcp>;
