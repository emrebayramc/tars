import * as path from "path";

import {
  MAX_CHUNK_LINES,
  MIN_CHUNK_LINES,
  type RawChunk,
} from "./types";

function wholeFileChunk(abs: string, rel: string, content: string, lineCount: number): RawChunk {
  return {
    filePath: abs,
    relPath: rel,
    startLine: 1,
    endLine: Math.max(1, lineCount),
    kind: "file",
    name: path.basename(rel),
    content,
  };
}

function materializeChunk(
  abs: string,
  rel: string,
  lines: string[],
  kind: string,
  name: string,
  startZero: number,
  endZero: number,
): RawChunk {
  const safeEnd = Math.min(endZero, lines.length - 1);
  const safeStart = Math.max(0, Math.min(startZero, safeEnd));
  return {
    filePath: abs,
    relPath: rel,
    startLine: safeStart + 1,
    endLine: safeEnd + 1,
    kind,
    name,
    content: lines.slice(safeStart, safeEnd + 1).join("\n"),
  };
}

function* windowed(start: number, end: number): Generator<[number, number]> {
  let s = start;
  while (s <= end) {
    const e = Math.min(s + MAX_CHUNK_LINES - 1, end);
    yield [s, e];
    s = e + 1;
  }
}

function lineWindowChunks(
  abs: string,
  rel: string,
  lines: string[],
  startInclusive: number,
  endExclusive: number,
): RawChunk[] {
  const out: RawChunk[] = [];
  for (const [s, e] of windowed(startInclusive, endExclusive - 1)) {
    out.push(materializeChunk(abs, rel, lines, "module", path.basename(rel), s, e));
  }
  return out;
}

export async function chunkFile(abs: string, rel: string, content: string): Promise<RawChunk[]> {
  const lines = content.split("\n");
  if (lines.length <= MIN_CHUNK_LINES) {
    return [wholeFileChunk(abs, rel, content, lines.length)];
  }

  if (lines.length <= MAX_CHUNK_LINES) {
    return [wholeFileChunk(abs, rel, content, lines.length)];
  }
  return lineWindowChunks(abs, rel, lines, 0, lines.length);
}
