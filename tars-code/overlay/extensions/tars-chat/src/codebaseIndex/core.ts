import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";

import { chunkFile } from "./chunking";
import { discoverFiles } from "./fileDiscovery";
import { cosine, hybridScore, looksBinary } from "./scoring";
import {
  EMBED_BATCH,
  INDEX_VERSION,
  MAX_FILES_PER_PASS,
  MAX_TOTAL_FILE_BYTES_PER_PASS,
  type EmbedFn,
  type EmbedResponse,
  type IndexFile,
  type IndexStats,
  type RawChunk,
  type SemanticResult,
} from "./types";

export interface CodebaseIndexOptions {
  workspaceDir: string;
  embed: EmbedFn;
  onProgress?: (message: string) => void;
}

export interface IndexLiveStatus {
  indexing: boolean;
  processedFiles: number;
  totalFiles: number;
  chunks: number;
  lastError: string | null;
  workspaceDir: string;
}

export class CodebaseIndex {
  private workspaceDir: string;
  private embed: EmbedFn;
  private onProgress?: (msg: string) => void;
  private dbDir: string;
  private dbFile: string;
  private state: IndexFile;
  private statePromise: Promise<void> | null = null;
  private indexing = false;
  private dirty = false;
  private liveProcessed = 0;
  private liveTotal = 0;
  private lastError: string | null = null;
  private persistChain: Promise<void> = Promise.resolve();
  private persistSeq = 0;

  constructor(opts: CodebaseIndexOptions) {
    this.workspaceDir = opts.workspaceDir;
    this.embed = opts.embed;
    this.onProgress = opts.onProgress;
    this.dbDir = path.join(this.workspaceDir, ".tars", "codebase_index");
    this.dbFile = path.join(this.dbDir, "chunks.json");
    // The on-disk index reaches tens of megabytes. Reading and parsing it in the
    // constructor blocked the extension-host event loop, so it is loaded lazily
    // and asynchronously on first use instead.
    this.state = this.emptyState();
  }

  private ensureStateLoaded(): Promise<void> {
    if (!this.statePromise) {
      // A cached rejection would brick every later update/search even after the
      // index file is repaired or removed, so a failed load clears the cache.
      this.statePromise = this.loadState()
        .then((loaded) => {
          this.state = loaded;
        })
        .catch((err: unknown) => {
          this.statePromise = null;
          throw err;
        });
    }
    return this.statePromise;
  }

  liveStatus(): IndexLiveStatus {
    return {
      indexing: this.indexing,
      processedFiles: this.liveProcessed,
      totalFiles: this.liveTotal,
      chunks: this.chunkCount(),
      lastError: this.lastError,
      workspaceDir: this.workspaceDir,
    };
  }

  private async loadState(): Promise<IndexFile> {
    let raw: string;
    try {
      raw = await fs.promises.readFile(this.dbFile, "utf-8");
    } catch {
      return this.emptyState();
    }
    let parsed: IndexFile;
    try {
      parsed = JSON.parse(raw) as IndexFile;
    } catch {
      if (this.onProgress) {
        this.onProgress(`[index] ${this.dbFile} is not valid JSON; rebuilding from empty`);
      }
      return this.emptyState();
    }
    if (
      parsed.version !== INDEX_VERSION ||
      typeof parsed.embeddingModel !== "string" ||
      typeof parsed.embeddingDim !== "number"
    ) {
      return this.emptyState();
    }
    return parsed;
  }

  private emptyState(embeddingModel = "azure/text-embedding-3-small", embeddingDim = 1536): IndexFile {
    return {
      version: INDEX_VERSION,
      embeddingModel,
      embeddingDim,
      chunks: {},
      files: {},
    };
  }

  private embeddingMetaFromResponse(response: EmbedResponse, vectors: number[][]): { model: string; dim: number } {
    return {
      model: response.model ?? this.state.embeddingModel,
      dim: response.dim ?? vectors[0]?.length ?? this.state.embeddingDim,
    };
  }

  private embeddingMetaMatches(model: string, dim: number): boolean {
    return this.state.embeddingModel === model && this.state.embeddingDim === dim;
  }

  private resetForEmbeddingMeta(model: string, dim: number): void {
    this.state = this.emptyState(model, dim);
    this.dirty = true;
    if (this.onProgress) {
      this.onProgress(`[index] embedding model changed to ${model} (${dim} dims); rebuilding index`);
    }
  }

  private persist(): Promise<void> {
    // update()'s finally and search()'s embedding-meta reset can both persist
    // concurrently now that the fs work is async. Chaining serializes them so no
    // two writes share a temp path or race the rename, and each write captures a
    // consistent snapshot because JSON.stringify runs synchronously in its turn.
    const run = this.persistChain.then(() => this.persistOnce());
    this.persistChain = run.catch(() => undefined);
    return run;
  }

  private async persistOnce(): Promise<void> {
    await fs.promises.mkdir(this.dbDir, { recursive: true });
    const tmp = `${this.dbFile}.tmp-${process.pid}-${(this.persistSeq += 1)}`;
    const snapshot = JSON.stringify(this.state);
    await fs.promises.writeFile(tmp, snapshot);
    await fs.promises.rename(tmp, this.dbFile);
    this.dirty = false;
  }

  private hashContent(s: string): string {
    return crypto.createHash("sha256").update(s).digest("hex").slice(0, 16);
  }

  private chunkId(chunk: RawChunk, fileHash: string): string {
    const key = `${chunk.relPath}:${chunk.startLine}-${chunk.endLine}:${fileHash}`;
    return crypto.createHash("sha256").update(key).digest("hex").slice(0, 24);
  }

  private embeddingText(chunk: RawChunk): string {
    const MAX_EMBED_CHARS = 16_000;
    const header = `# ${chunk.relPath}:${chunk.startLine}-${chunk.endLine} (${chunk.kind} ${chunk.name})\n`;
    const body = chunk.content.length > MAX_EMBED_CHARS - header.length
      ? chunk.content.slice(0, MAX_EMBED_CHARS - header.length)
      : chunk.content;
    return header + body;
  }

  async update(): Promise<IndexStats> {
    if (this.indexing) {
      return { filesScanned: 0, filesIndexed: 0, filesUnchanged: 0, filesDeleted: 0, chunksAdded: 0 };
    }
    this.indexing = true;
    this.lastError = null;
    try {
      await this.ensureStateLoaded();
      return await this.updateImpl();
    } catch (err: unknown) {
      this.lastError = err instanceof Error ? err.message : String(err);
      throw err;
    } finally {
      this.indexing = false;
      if (this.dirty) {
        try {
          await this.persist();
        } catch (persistErr: unknown) {
          this.lastError = persistErr instanceof Error ? persistErr.message : String(persistErr);
        }
      }
    }
  }

  private async updateImpl(): Promise<IndexStats> {
    const files = await discoverFiles(this.workspaceDir);
    const present = new Set(files.map(f => f.rel));
    const toIndex: Array<{ abs: string; rel: string; mtime: number; size: number }> = [];
    let totalIndexBytes = 0;
    let capReached = false;

    for (const f of files) {
      const prev = this.state.files[f.rel];
      if (prev && prev.mtime === f.mtime && prev.size === f.size) {
        continue;
      }
      if (toIndex.length >= MAX_FILES_PER_PASS || totalIndexBytes + f.size > MAX_TOTAL_FILE_BYTES_PER_PASS) {
        capReached = true;
        break;
      }
      toIndex.push({ abs: f.abs, rel: f.rel, mtime: f.mtime, size: f.size });
      totalIndexBytes += f.size;
    }

    let filesDeleted = 0;
    for (const rel of Object.keys(this.state.files)) {
      if (!present.has(rel)) {
        for (const cid of this.state.files[rel].chunkIds) {
          delete this.state.chunks[cid];
        }
        delete this.state.files[rel];
        filesDeleted += 1;
        this.dirty = true;
      }
    }

    if (toIndex.length === 0) {
      return {
        filesScanned: files.length,
        filesIndexed: 0,
        filesUnchanged: files.length,
        filesDeleted,
        chunksAdded: 0,
      };
    }

    if (capReached && this.onProgress) {
      this.onProgress(
        `[index] per-pass cap reached: indexing ${toIndex.length} files / ` +
          `${Math.round(totalIndexBytes / (1024 * 1024))} MiB this pass; remainder picked up on next refresh`,
      );
    }

    let chunksAdded = 0;
    let processedFiles = 0;
    this.liveProcessed = 0;
    this.liveTotal = toIndex.length;

    let pending: Array<{ chunk: RawChunk; fileHash: string; rel: string; mtime: number; size: number }> = [];

    const flush = async () => {
      if (pending.length === 0) {
        return;
      }
      const texts = pending.map((p) => this.embeddingText(p.chunk));
      const response = await this.embed(texts);
      const vectors = response.embeddings;
      if (vectors.length !== pending.length) {
        throw new Error(`embedder returned ${vectors.length} vectors for ${pending.length} chunks`);
      }
      const meta = this.embeddingMetaFromResponse(response, vectors);
      for (const vector of vectors) {
        if (vector.length !== meta.dim) {
          throw new Error(`embedder returned ${vector.length}-dim vector for ${meta.dim}-dim model ${meta.model}`);
        }
      }
      if (!this.embeddingMetaMatches(meta.model, meta.dim)) {
        this.resetForEmbeddingMeta(meta.model, meta.dim);
      }
      this.state.embeddingModel = meta.model;
      this.state.embeddingDim = meta.dim;

      const newChunkIdsByRel: { [rel: string]: string[] } = {};
      for (let i = 0; i < pending.length; i++) {
        const { chunk, fileHash, rel, mtime, size } = pending[i];
        const cid = this.chunkId(chunk, fileHash);
        this.state.chunks[cid] = { ...chunk, vector: vectors[i] };
        if (!this.state.files[rel]) {
          this.state.files[rel] = { hash: fileHash, mtime, size, chunkIds: [] };
        }
        if (!newChunkIdsByRel[rel]) {
          newChunkIdsByRel[rel] = [];
        }
        newChunkIdsByRel[rel].push(cid);
      }

      for (const rel of Object.keys(newChunkIdsByRel)) {
        const meta = this.state.files[rel];
        if (meta) {
          meta.chunkIds.push(...newChunkIdsByRel[rel]);
        }
      }

      this.dirty = true;
      pending = [];
    };

    const CHUNK_CONCURRENCY = 8;
    interface ResolvedFile { abs: string; rel: string; mtime: number; size: number; hash: string }

    const loadFileForChunking = async (
      f: { abs: string; rel: string; mtime: number; size: number },
    ): Promise<{ resolved: ResolvedFile; chunks: RawChunk[] } | null> => {
      let buf: Buffer;
      try {
        buf = await fs.promises.readFile(f.abs);
      } catch {
        return null;
      }
      if (looksBinary(buf)) {
        return null;
      }
      const content = buf.toString("utf-8");
      const hash = this.hashContent(content);
      const prev = this.state.files[f.rel];
      if (prev && prev.hash === hash) {
        prev.mtime = f.mtime;
        prev.size = f.size;
        this.dirty = true;
        return null;
      }
      const resolved: ResolvedFile = { abs: f.abs, rel: f.rel, mtime: f.mtime, size: f.size, hash };
      const chunks = await chunkFile(f.abs, f.rel, content);
      return { resolved, chunks };
    };

    let chunkErrors = 0;
    for (let batchStart = 0; batchStart < toIndex.length; batchStart += CHUNK_CONCURRENCY) {
      const slice = toIndex.slice(batchStart, batchStart + CHUNK_CONCURRENCY);
      const chunkResults = await Promise.all(
        slice.map(async (f) => {
          try {
            return await loadFileForChunking(f);
          } catch (err: unknown) {
            chunkErrors += 1;
            const msg = err instanceof Error ? err.message : String(err);
            if (this.onProgress) {
              this.onProgress(`[index] skip ${f.rel} (chunking failed: ${msg.slice(0, 120)})`);
            }
            return null;
          }
        }),
      );

      for (const entry of chunkResults) {
        if (!entry) {
          processedFiles += 1;
          this.liveProcessed = processedFiles;
          continue;
        }

        const { resolved, chunks } = entry;
        const prev = this.state.files[resolved.rel];
        if (prev) {
          for (const cid of prev.chunkIds) {
            delete this.state.chunks[cid];
          }
        }

        this.state.files[resolved.rel] = {
          hash: resolved.hash,
          mtime: resolved.mtime,
          size: resolved.size,
          chunkIds: [],
        };

        chunksAdded += chunks.length;
        for (const c of chunks) {
          pending.push({
            chunk: c,
            fileHash: resolved.hash,
            rel: resolved.rel,
            mtime: resolved.mtime,
            size: resolved.size,
          });
          if (pending.length >= EMBED_BATCH) {
            await flush();
          }
        }

        processedFiles += 1;
        this.liveProcessed = processedFiles;
        if (this.onProgress && processedFiles % 25 === 0) {
          this.onProgress(`Indexing files ${processedFiles}/${this.liveTotal}…`);
        }
      }
    }

    await flush();
    void chunkErrors;

    this.liveProcessed = this.liveTotal;
    this.dirty = true;

    return {
      filesScanned: files.length,
      filesIndexed: toIndex.length,
      filesUnchanged: files.length - toIndex.length,
      filesDeleted,
      chunksAdded,
    };
  }

  async search(query: string, limit: number): Promise<SemanticResult[]> {
    await this.ensureStateLoaded();
    const total = this.chunkCount();
    if (total === 0) {
      return [];
    }
    const response = await this.embed([query]);
    const [qvec] = response.embeddings;
    if (!qvec) {
      return [];
    }

    const meta = this.embeddingMetaFromResponse(response, [qvec]);
    if (!this.embeddingMetaMatches(meta.model, meta.dim)) {
      this.resetForEmbeddingMeta(meta.model, meta.dim);
      await this.persist();
      return [];
    }

    const scored: Array<{ id: string; score: number }> = [];
    for (const [id, chunk] of Object.entries(this.state.chunks)) {
      if (chunk.vector.length !== qvec.length) {
        continue;
      }
      const vectorScore = cosine(qvec, chunk.vector);
      const score = hybridScore(query, chunk.relPath, chunk.name, chunk.content, vectorScore);
      scored.push({ id, score });
    }
    scored.sort((a, b) => b.score - a.score);

    return scored.slice(0, limit).map((r) => {
      const c = this.state.chunks[r.id];
      return {
        relPath: c.relPath,
        startLine: c.startLine,
        endLine: c.endLine,
        kind: c.kind,
        name: c.name,
        content: c.content,
        score: r.score,
      };
    });
  }

  chunkCount(): number {
    return Object.keys(this.state.chunks).length;
  }

  isIndexing(): boolean {
    return this.indexing;
  }

  embeddingMeta(): { model: string; dim: number } {
    return {
      model: this.state.embeddingModel,
      dim: this.state.embeddingDim,
    };
  }
}
