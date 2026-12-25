import type { OAuthClientProvider, OAuthDiscoveryState } from "@modelcontextprotocol/sdk/client/auth.js";
import type { OAuthClientInformationMixed, OAuthTokens } from "@modelcontextprotocol/sdk/shared/auth.js";
import { randomUUID } from "node:crypto";
import { createServer, type Server } from "node:http";

import type { HostUi, SecretStore } from "../host";

/** Registered with each service, so it cannot change between sign-ins. */
const REDIRECT_PORT = 33418;
const REDIRECT_URL = `http://localhost:${REDIRECT_PORT}/`;
const SIGN_IN_TIMEOUT_MS = 5 * 60_000;

export const SLACK_URL = "https://mcp.slack.com/mcp";
/** TARS only reads Slack: public search and public channel history. */
const SLACK_SCOPES = ["channels:history", "search:read.public"];

export class SignInNeededError extends Error {
  constructor(server: string) {
    super(`Sign in to ${server} to use its tools.`);
  }
}

/** The user has to type in the app registration. Thrown so that no connection timer runs meanwhile. */
export class ClientNeededError extends Error {
  constructor(readonly enter: () => Promise<void>) {
    super("This server needs a client ID.");
  }
}

interface Saved {
  client?: OAuthClientInformationMixed;
  tokens?: OAuthTokens;
}

export interface SignInServices {
  secrets: SecretStore;
  ui: Pick<HostUi, "input">;
  openExternal(url: string): PromiseLike<boolean>;
}

const secretKey = (url: string) => `tars.mcp.signIn:${url}`;

async function read(secrets: SecretStore, url: string): Promise<Saved> {
  try {
    const text = await secrets.get(secretKey(url));
    return text ? JSON.parse(text) as Saved : {};
  } catch (error) {
    console.error(`The saved sign-in for ${url} cannot be read, so it is needed again: ${String(error)}`);
    return {};
  }
}

export async function isSignedIn(secrets: SecretStore, url: string): Promise<boolean> {
  return Boolean((await read(secrets, url)).tokens);
}

/** Forgets the sign-in but keeps the app registration, which the user may have typed in. */
export async function signOut(secrets: SecretStore, url: string): Promise<void> {
  const { client } = await read(secrets, url);
  if (client) await secrets.store(secretKey(url), JSON.stringify({ client }));
  else await secrets.delete(secretKey(url));
}

function checkSlackScopes(granted: string | undefined): void {
  const scopes = new Set(granted?.split(/[\s,]+/).filter(Boolean));
  if (scopes.size !== SLACK_SCOPES.length || SLACK_SCOPES.some(scope => !scopes.has(scope))) {
    throw new Error("Slack did not grant exactly the read-only access TARS asks for.");
  }
}

/**
 * Signs in to one MCP server. Without an interactive `attempt` it only uses and renews a saved
 * sign-in, so that connecting never opens a browser by itself.
 */
export function createSignIn(server: { name: string; url: string }, services: SignInServices, attempt?: SignInAttempt): OAuthClientProvider {
  const { secrets, ui, openExternal } = services;
  const slack = server.url === SLACK_URL;
  let verifier = "";
  let discovered: OAuthDiscoveryState | undefined;
  const update = async (change: Partial<Saved>) =>
    secrets.store(secretKey(server.url), JSON.stringify({ ...await read(secrets, server.url), ...change }));

  /** Some services, such as Slack, only accept apps that someone registered with them. */
  async function askForClient(): Promise<OAuthClientInformationMixed> {
    const clientId = (await ui.input({
      title: `Client ID for ${server.name}`,
      prompt: `${server.name} needs an app that is registered with it. In that app’s settings, allow this redirect URL:\n${REDIRECT_URL}${slack
        ? `\n\nThe Slack app must be approved for your workspace, with PKCE turned on and these user scopes: ${SLACK_SCOPES.join(", ")}.` : ""}`,
      validateInput: value => value.trim() ? undefined : "Enter the client ID.",
    }))?.trim();
    if (!clientId) throw new SignInNeededError(server.name);
    // A Slack app with PKCE has no secret to send.
    const secret = slack ? "" : await ui.input({
      title: `Client secret for ${server.name}`, prompt: "Leave this empty if the app has no secret.", password: true,
    });
    if (secret === undefined) throw new SignInNeededError(server.name);
    return {
      client_id: clientId, ...secret.trim() ? { client_secret: secret.trim() } : {}, issuer: discovered?.authorizationServerUrl,
    };
  }

  return {
    redirectUrl: REDIRECT_URL,
    clientMetadata: {
      client_name: "TARS", redirect_uris: [REDIRECT_URL], grant_types: ["authorization_code", "refresh_token"],
      response_types: ["code"], token_endpoint_auth_method: "none",
    },
    state: () => attempt?.state ?? "",
    saveDiscoveryState: state => { discovered = state; },
    clientInformation: async () => {
      const { client } = await read(secrets, server.url);
      if (client) return client;
      if (!attempt) throw new SignInNeededError(server.name);
      const metadata = discovered?.authorizationServerMetadata;
      if (!metadata || metadata.registration_endpoint) return undefined;
      throw new ClientNeededError(async () => update({ client: await askForClient() }));
    },
    saveClientInformation: client => update({ client }),
    tokens: async () => (await read(secrets, server.url)).tokens,
    saveTokens: async tokens => {
      if (slack) checkSlackScopes(tokens.scope);
      await update({ tokens });
    },
    saveCodeVerifier: value => { verifier = value; },
    codeVerifier: () => verifier,
    redirectToAuthorization: async url => {
      if (!attempt) throw new SignInNeededError(server.name);
      if (url.protocol !== "https:" && url.hostname !== "localhost" && url.hostname !== "127.0.0.1") {
        throw new Error(`${server.name} asked to sign in on a page that is not secure.`);
      }
      if (slack) url.searchParams.set("scope", SLACK_SCOPES.join(" "));
      await attempt.open();
      if (!await openExternal(url.toString())) throw new Error("The browser did not open.");
    },
    invalidateCredentials: async scope => {
      if (scope === "all" || scope === "client") await secrets.delete(secretKey(server.url));
      else if (scope === "tokens") await signOut(secrets, server.url);
    },
  };
}

/** Waits for the browser to come back with the authorization code. */
export interface SignInAttempt {
  readonly state: string;
  readonly code: Promise<string>;
  /** Start waiting. Until then the attempt needs no port and has no time limit. */
  open(): Promise<void>;
  cancel(): void;
}

function donePage(message: string): string {
  return `<!doctype html><html lang="en"><meta charset="utf-8"><title>TARS</title>
<body style="display:grid;place-content:center;height:90vh;font:16px system-ui;color-scheme:light dark">${message}</body></html>`;
}

export function startSignIn(): SignInAttempt {
  const state = randomUUID();
  let finish!: (code: string) => void;
  let fail!: (error: Error) => void;
  const code = new Promise<string>((resolve, reject) => { finish = resolve; fail = reject; });
  code.catch(() => { }); // Whoever waits for the code reports this.
  const server: Server = createServer((request, response) => {
    const url = URL.canParse(request.url ?? "", REDIRECT_URL) ? new URL(request.url ?? "", REDIRECT_URL) : undefined;
    const reply = (status: number, message: string) => {
      response.writeHead(status, {
        "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "Connection": "close",
      }).end(donePage(message));
    };
    // Only the page this sign-in opened knows the state.
    if (request.method !== "GET" || url?.pathname !== "/" || url.searchParams.get("state") !== state) {
      reply(400, "This sign-in link is not valid.");
      return;
    }
    const value = url.searchParams.get("code");
    if (value) {
      reply(200, "You’re signed in. You can close this page and return to TARS.");
      finish(value);
    } else {
      reply(200, "Sign-in was not completed. You can close this page and return to TARS.");
      fail(new Error("Sign-in was not completed."));
    }
  });
  let timer: NodeJS.Timeout | undefined;
  let done = false;
  const close = () => {
    done = true;
    clearTimeout(timer);
    server.close();
  };
  code.then(close, close);
  return {
    state, code,
    open: async () => {
      if (done) throw new Error("Sign-in was cancelled.");
      if (server.listening) return;
      const listening = new Promise<void>((resolve, reject) => {
        server.once("error", (error: NodeJS.ErrnoException) => reject(error.code === "EADDRINUSE"
          ? new Error(`Another app is using port ${REDIRECT_PORT}, which sign-in needs. Close it and try again.`) : error));
        server.listen(REDIRECT_PORT, "127.0.0.1", resolve);
      });
      await Promise.race([listening, code]); // Cancelling rejects the code.
      timer = setTimeout(() => fail(new Error("Sign-in took too long. Try again.")), SIGN_IN_TIMEOUT_MS);
    },
    cancel: () => {
      fail(new Error("Sign-in was cancelled."));
      close(); // Right away, because another sign-in may need the port.
    },
  };
}
