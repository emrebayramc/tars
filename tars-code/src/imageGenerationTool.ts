import * as fs from "fs";
import * as path from "path";
import { fetchFailureDiagnostics } from "./fetchFailureDiagnostics";

interface ServerConnection {
  serverUrl: () => string;
  getApiKey: () => string;
}

function pathIsWithin(workspace: string, candidate: string): boolean {
  return candidate === workspace || candidate.startsWith(`${workspace}${path.sep}`);
}

function canonicalizeCandidatePath(candidate: string): string {
  const suffix: string[] = [];
  let existingAncestor = candidate;
  while (!fs.existsSync(existingAncestor)) {
    const parent = path.dirname(existingAncestor);
    if (parent === existingAncestor) {
      return candidate;
    }
    suffix.unshift(path.basename(existingAncestor));
    existingAncestor = parent;
  }
  return path.join(fs.realpathSync.native(existingAncestor), ...suffix);
}

export function resolveOutputPath(cwd: string, rawPath: unknown): string {
  const requested = String(rawPath || "").trim();
  if (requested && path.isAbsolute(requested)) {
    throw new Error("GenerateImage output_path must be relative to the workspace.");
  }
  const workspace = fs.realpathSync.native(cwd);
  const candidate = path.resolve(
    workspace,
    requested || path.join(".tars", "generated-images", `gpt-image-${Date.now()}.png`),
  );
  if (!pathIsWithin(workspace, candidate)) {
    throw new Error("GenerateImage output_path must stay within the workspace.");
  }
  const canonicalPath = canonicalizeCandidatePath(candidate);
  if (!pathIsWithin(workspace, canonicalPath)) {
    throw new Error("GenerateImage output_path must stay within the workspace.");
  }
  return canonicalPath;
}

function metadataFromHeaders(resp: Response): Record<string, unknown> {
  const raw = resp.headers.get("x-tars-image-metadata") || "{}";
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed as Record<string, unknown> : {};
  } catch {
    return {};
  }
}

export async function toolGenerateImage(
  args: Record<string, any>,
  cwd: string,
  conn: ServerConnection | null,
): Promise<string> {
  if (!conn) {
    return "ERROR: GenerateImage requires an active TARS server connection.";
  }

  const prompt = String(args.prompt || "").trim();
  if (!prompt) {
    return "ERROR: GenerateImage requires a non-empty 'prompt' argument.";
  }

  const form = new FormData();
  form.append("prompt", prompt);
  form.append("size", String(args.size || "1024x1024"));
  form.append("quality", String(args.quality || "medium"));
  const headers: Record<string, string> = {};
  const apiKey = conn.getApiKey();
  if (apiKey) {
    headers.Authorization = `Bearer ${apiKey}`;
  }

  const url = `${conn.serverUrl().replace(/\/+$/, "")}/api/media/image/generate`;
  let resp: Response;
  try {
    resp = await fetch(url, { method: "POST", headers, body: form });
  } catch (error) {
    const diagnostics = fetchFailureDiagnostics(url, error);
    console.error("GenerateImage request failed:", diagnostics);
    return `ERROR: GenerateImage request failed: ${JSON.stringify(diagnostics)}`;
  }
  if (!resp.ok) {
    const body = await resp.text().catch(() => "");
    return `ERROR: GenerateImage HTTP ${resp.status}: ${body.slice(0, 800)}`;
  }

  const outputPath = resolveOutputPath(cwd, args.output_path);
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(outputPath, Buffer.from(await resp.arrayBuffer()));
  const metadata = metadataFromHeaders(resp);
  return JSON.stringify({
    provider: "azure_openai",
    path: outputPath,
    bytes: fs.statSync(outputPath).size,
    size: args.size || "1024x1024",
    quality: args.quality || "medium",
    source: "client_workspace",
    backend_metadata: metadata,
  }, null, 2);
}
