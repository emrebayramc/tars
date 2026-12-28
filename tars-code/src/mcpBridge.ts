import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";

import { toolMcpCallTool, toolMcpListTools } from "./mcpTools";

const TOOLS: Record<string, (args: Record<string, unknown>, cwd: string) => Promise<string>> = {
  MCPListTools: toolMcpListTools, MCPCallTool: toolMcpCallTool,
};

const digest = (text: string) => createHash("sha256").update(text).digest();

async function run(request: IncomingMessage): Promise<string> {
  let body = "";
  for await (const chunk of request.setEncoding("utf8")) body += chunk;
  const { tool, args, cwd } = JSON.parse(body) as { tool: string; args: Record<string, unknown>; cwd: string };
  if (!Object.hasOwn(TOOLS, tool)) throw new Error(`Unknown tool: ${tool}`);
  return TOOLS[tool](args, cwd);
}

async function open(): Promise<Record<string, string>> {
  const token = randomBytes(32).toString("hex");
  const expected = digest(`Bearer ${token}`);
  const server = createServer((request, response) => {
    if (request.method !== "POST" || !timingSafeEqual(digest(request.headers.authorization ?? ""), expected)) {
      response.writeHead(403).end();
      return;
    }
    const reply = (status: number, text: string) => response.writeHead(status, { "content-type": "text/plain; charset=utf-8" }).end(text);
    run(request).then(text => reply(200, text), error => reply(500, error instanceof Error ? error.message : String(error)));
  });
  // The first use waits for the user to allow the servers.
  server.requestTimeout = 0;
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  return { TARS_APP_MCP_URL: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, TARS_APP_MCP_TOKEN: token };
}

let opened: Promise<Record<string, string>> | undefined;

/** What the server this app starts needs to use the app's MCP servers. */
export function mcpBridgeEnv(): Promise<Record<string, string>> {
  opened ??= open().catch(error => {
    opened = undefined;
    throw error;
  });
  return opened;
}
