import * as fs from "fs";
import * as path from "path";

interface ServerConnection {
  serverUrl: () => string;
  getApiKey: () => string;
}

const SUPPORTED_SECONDS = [4, 8, 12];

function normalizeSeconds(raw: unknown): { seconds: number; requested?: number } {
  const requested = typeof raw === "number" ? raw : parseInt(String(raw || "4"), 10);
  const value = Number.isFinite(requested) ? requested : 4;
  if (SUPPORTED_SECONDS.includes(value)) {
    return { seconds: value };
  }
  for (const supported of SUPPORTED_SECONDS) {
    if (value <= supported) {
      return { seconds: supported, requested: value };
    }
  }
  return { seconds: 12, requested: value };
}

function resolveOutputPath(cwd: string, rawPath: unknown, videoId: string): string {
  const requested = String(rawPath || "").trim();
  if (requested) {
    return path.isAbsolute(requested) ? requested : path.resolve(cwd, requested);
  }
  return path.join(cwd, ".tars", "generated-videos", `sora-${videoId || Date.now()}.mp4`);
}

function metadataFromHeaders(resp: Response): Record<string, unknown> {
  const raw = resp.headers.get("x-tars-video-metadata") || "{}";
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed as Record<string, unknown> : {};
  } catch {
    return {};
  }
}

export async function toolGenerateVideo(
  args: Record<string, any>,
  cwd: string,
  conn: ServerConnection | null,
): Promise<string> {
  if (!conn) {
    return "ERROR: GenerateVideo requires an active TARS server connection.";
  }

  const prompt = String(args.prompt || "").trim();
  if (!prompt) {
    return "ERROR: GenerateVideo requires a non-empty 'prompt' argument.";
  }

  const { seconds, requested } = normalizeSeconds(args.seconds);
  const size = String(args.size || "720x1280");
  const form = new FormData();
  form.append("prompt", prompt);
  form.append("size", size);
  form.append("seconds", String(seconds));

  const referencePath = String(args.reference_path || "").trim();
  if (referencePath) {
    const resolvedReference = path.isAbsolute(referencePath)
      ? referencePath
      : path.resolve(cwd, referencePath);
    if (!fs.existsSync(resolvedReference)) {
      return `ERROR: GenerateVideo reference file not found: ${resolvedReference}`;
    }
    const bytes = fs.readFileSync(resolvedReference);
    form.append("file", new Blob([bytes]), path.basename(resolvedReference));
  }

  const headers: Record<string, string> = {};
  const apiKey = conn.getApiKey();
  if (apiKey) {
    headers.Authorization = `Bearer ${apiKey}`;
  }

  const url = `${conn.serverUrl().replace(/\/+$/, "")}/api/media/sora/generate`;
  const resp = await fetch(url, { method: "POST", headers, body: form });
  if (!resp.ok) {
    const body = await resp.text().catch(() => "");
    return `ERROR: GenerateVideo HTTP ${resp.status}: ${body.slice(0, 800)}`;
  }

  const metadata = metadataFromHeaders(resp);
  const videoId = typeof metadata.video_id === "string" ? metadata.video_id : "";
  const outputPath = resolveOutputPath(cwd, args.output_path, videoId);
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(outputPath, Buffer.from(await resp.arrayBuffer()));

  const result = {
    provider: "azure_sora",
    path: outputPath,
    bytes: fs.statSync(outputPath).size,
    seconds,
    requested_seconds: requested ?? null,
    size,
    video_id: videoId,
    source: "client_workspace",
    backend_metadata: metadata,
  };
  return JSON.stringify(result, null, 2);
}
