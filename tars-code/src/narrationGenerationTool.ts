import * as fs from "fs";
import * as path from "path";

interface ServerConnection {
  serverUrl: () => string;
  getApiKey: () => string;
}

function resolveOutputPath(cwd: string, rawPath: unknown): string {
  const requested = String(rawPath || "").trim();
  if (requested) {
    return path.isAbsolute(requested) ? requested : path.resolve(cwd, requested);
  }
  return path.join(cwd, ".tars", "generated-audio", "narration.wav");
}

function metadataFromHeaders(resp: Response): Record<string, unknown> {
  const raw = resp.headers.get("x-tars-audio-metadata") || "{}";
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed as Record<string, unknown> : {};
  } catch {
    return {};
  }
}

export async function toolGenerateNarration(
  args: Record<string, any>,
  cwd: string,
  conn: ServerConnection | null,
): Promise<string> {
  if (!conn) {
    return "ERROR: GenerateNarration requires an active TARS server connection.";
  }

  const text = String(args.text || "").trim();
  if (!text) {
    return "ERROR: GenerateNarration requires a non-empty 'text' argument.";
  }

  const form = new FormData();
  form.append("text", text);
  form.append("rate", String(args.rate || "-6%"));
  if (args.voice) {
    form.append("voice", String(args.voice));
  }
  if (args.speaker_profile_id) {
    form.append("speaker_profile_id", String(args.speaker_profile_id));
  }

  const headers: Record<string, string> = {};
  const apiKey = conn.getApiKey();
  if (apiKey) {
    headers.Authorization = `Bearer ${apiKey}`;
  }

  const endpoint = args.tool_name === "GenerateSpeech" ? "speech" : "narration";
  const url = `${conn.serverUrl().replace(/\/+$/, "")}/api/media/${endpoint}/generate`;
  const resp = await fetch(url, { method: "POST", headers, body: form });
  if (!resp.ok) {
    const body = await resp.text().catch(() => "");
    return `ERROR: GenerateNarration HTTP ${resp.status}: ${body.slice(0, 800)}`;
  }

  const outputPath = resolveOutputPath(cwd, args.output_path);
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  fs.writeFileSync(outputPath, Buffer.from(await resp.arrayBuffer()));

  const metadata = metadataFromHeaders(resp);
  const result = {
    provider: "azure_speech",
    path: outputPath,
    bytes: fs.statSync(outputPath).size,
    source: "client_workspace",
    backend_metadata: metadata,
  };
  return JSON.stringify(result, null, 2);
}
