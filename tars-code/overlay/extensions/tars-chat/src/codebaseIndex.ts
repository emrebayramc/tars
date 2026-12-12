import { CodebaseIndex } from "./codebaseIndex/core";
import type { EmbedFn, EmbedResponse } from "./codebaseIndex/types";

let _instance: CodebaseIndex | null = null;
let _instanceWorkspace: string | null = null;
let _bgTimer: NodeJS.Timeout | null = null;
let _progressSink: ((msg: string) => void) | null = null;

export function setCodebaseIndexProgressSink(sink: (msg: string) => void): void {
  _progressSink = sink;
}

function emitProgress(msg: string): void {
  if (_progressSink) {
    _progressSink(msg);
  }
}

function buildEmbedFn(serverUrl: string, getApiKey: () => string): EmbedFn {
  return async (texts: string[]): Promise<EmbedResponse> => {
    const url = `${serverUrl.replace(/\/+$/, "")}/api/codebase/embed`;
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    const key = getApiKey();
    if (key) {
      headers["Authorization"] = `Bearer ${key}`;
    }
    const resp = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify({ texts }),
    });
    if (!resp.ok) {
      const body = await resp.text().catch(() => "");
      throw new Error(`embedding request failed: HTTP ${resp.status} ${body.slice(0, 200)}`);
    }
    const data = (await resp.json()) as { embeddings: number[][]; model?: string; dim?: number };
    if (!Array.isArray(data.embeddings)) {
      throw new Error("embedding response missing `embeddings` array");
    }
    return {
      embeddings: data.embeddings,
      model: typeof data.model === "string" ? data.model : undefined,
      dim: typeof data.dim === "number" ? data.dim : (data.embeddings[0]?.length ?? undefined),
    };
  };
}

export function getCodebaseIndex(
  workspaceDir: string,
  serverUrl: string,
  getApiKey: () => string,
): CodebaseIndex {
  if (_instance && _instanceWorkspace === workspaceDir) {
    return _instance;
  }
  if (_bgTimer) {
    clearInterval(_bgTimer);
    _bgTimer = null;
  }

  _instance = new CodebaseIndex({
    workspaceDir,
    embed: buildEmbedFn(serverUrl, getApiKey),
    onProgress: (msg) => emitProgress(msg),
  });
  _instanceWorkspace = workspaceDir;

  emitProgress(`[index] starting initial pass for ${workspaceDir}`);
  void _instance
    .update()
    .then((stats) => {
      const meta = _instance?.embeddingMeta();
      emitProgress(
        `[index] initial pass done: scanned=${stats.filesScanned} indexed=${stats.filesIndexed} ` +
          `unchanged=${stats.filesUnchanged} deleted=${stats.filesDeleted} chunks_added=${stats.chunksAdded} ` +
          `(total chunks: ${_instance?.chunkCount() ?? 0}, model=${meta?.model ?? "unknown"}, dim=${meta?.dim ?? 0})`,
      );
    })
    .catch((err) => {
      emitProgress(`[index] initial pass FAILED: ${err?.message || err}`);
    });

  const intervalMs = Math.max(15_000, parseInt(process.env.TARS_INDEX_INTERVAL_MS || "60000", 10));
  _bgTimer = setInterval(() => {
    if (!_instance) {
      return;
    }
    void _instance
      .update()
      .then((stats) => {
        if (stats.filesIndexed > 0 || stats.filesDeleted > 0) {
          const meta = _instance?.embeddingMeta();
          emitProgress(
            `[index] refresh: indexed=${stats.filesIndexed} deleted=${stats.filesDeleted} chunks_added=${stats.chunksAdded} ` +
              `(total: ${_instance?.chunkCount() ?? 0}, model=${meta?.model ?? "unknown"}, dim=${meta?.dim ?? 0})`,
          );
        }
      })
      .catch((err) => {
        emitProgress(`[index] refresh failed: ${err?.message || err}`);
      });
  }, intervalMs);

  return _instance;
}

export function disposeCodebaseIndex(): void {
  if (_bgTimer) {
    clearInterval(_bgTimer);
    _bgTimer = null;
  }
  _instance = null;
  _instanceWorkspace = null;
}

export function startCodebaseIndexForWorkspace(
  workspaceDir: string | undefined,
  serverUrl: string,
  getApiKey: () => string,
): void {
  if (!workspaceDir) {
    emitProgress("[index] no workspace folder open — index will start when one is available");
    return;
  }
  getCodebaseIndex(workspaceDir, serverUrl, getApiKey);
}

export async function executeSemanticSearch(
  args: { query: string; limit?: number },
  workspaceDir: string,
  serverUrl: string,
  getApiKey: () => string,
): Promise<string> {
  const index = getCodebaseIndex(workspaceDir, serverUrl, getApiKey);
  const results = await index.search(args.query, Math.max(1, Math.min(50, args.limit ?? 10)));
  const meta = index.embeddingMeta();
  const status = `(IDE-side index: ${index.chunkCount()} chunks, model=${meta.model}, dim=${meta.dim}${index.isIndexing() ? ", indexing in progress" : ""})`;
  if (results.length === 0) {
    return `No semantic code matches for: ${args.query}\n${status}`;
  }

  const parts: string[] = [`Found ${results.length} relevant code chunks:\n`];
  for (const r of results) {
    parts.push(
      `--- ${r.relPath}:${r.startLine}-${r.endLine} (${r.kind}: ${r.name}) [score: ${r.score.toFixed(3)}] ---`,
    );
    parts.push(r.content);
    parts.push("");
  }
  parts.push(status);
  return parts.join("\n");
}
