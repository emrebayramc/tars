import * as path from "path";
import * as vscode from "vscode";

import {
  MAX_CHUNK_LINES,
  MIN_CHUNK_LINES,
  type RawChunk,
} from "./types";

function symbolKindToString(kind: vscode.SymbolKind): string {
  switch (kind) {
    case vscode.SymbolKind.File: return "file";
    case vscode.SymbolKind.Module: return "module";
    case vscode.SymbolKind.Namespace: return "namespace";
    case vscode.SymbolKind.Package: return "package";
    case vscode.SymbolKind.Class: return "class";
    case vscode.SymbolKind.Method: return "method";
    case vscode.SymbolKind.Property: return "property";
    case vscode.SymbolKind.Field: return "field";
    case vscode.SymbolKind.Constructor: return "constructor";
    case vscode.SymbolKind.Enum: return "enum";
    case vscode.SymbolKind.Interface: return "interface";
    case vscode.SymbolKind.Function: return "function";
    case vscode.SymbolKind.Variable: return "variable";
    case vscode.SymbolKind.Constant: return "constant";
    case vscode.SymbolKind.String: return "string";
    case vscode.SymbolKind.Number: return "number";
    case vscode.SymbolKind.Boolean: return "boolean";
    case vscode.SymbolKind.Array: return "array";
    case vscode.SymbolKind.Object: return "object";
    case vscode.SymbolKind.Key: return "key";
    case vscode.SymbolKind.Null: return "null";
    case vscode.SymbolKind.EnumMember: return "enum-member";
    case vscode.SymbolKind.Struct: return "struct";
    case vscode.SymbolKind.Event: return "event";
    case vscode.SymbolKind.Operator: return "operator";
    case vscode.SymbolKind.TypeParameter: return "type-parameter";
    default: return "symbol";
  }
}

function isDocumentSymbolArray(
  arr: vscode.DocumentSymbol[] | vscode.SymbolInformation[],
): arr is vscode.DocumentSymbol[] {
  const head = arr[0] as { children?: unknown; range?: unknown };
  return Array.isArray(head?.children) || head?.range !== undefined;
}

async function fetchDocumentSymbols(abs: string): Promise<vscode.DocumentSymbol[] | null> {
  const uri = vscode.Uri.file(abs);
  let result: vscode.DocumentSymbol[] | vscode.SymbolInformation[] | undefined;
  try {
    result = await vscode.commands.executeCommand<vscode.DocumentSymbol[] | vscode.SymbolInformation[]>(
      "vscode.executeDocumentSymbolProvider",
      uri,
    );
  } catch {
    return null;
  }
  if (!Array.isArray(result) || result.length === 0) {
    return null;
  }
  return isDocumentSymbolArray(result) ? result : null;
}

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

function uncoveredRanges(
  covered: Array<[number, number]>,
  totalLines: number,
): Array<[number, number]> {
  if (totalLines === 0) {
    return [];
  }
  const sorted = [...covered].sort((a, b) => a[0] - b[0]);
  const merged: Array<[number, number]> = [];
  for (const [s, e] of sorted) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1] + 1) {
      last[1] = Math.max(last[1], e);
    } else {
      merged.push([s, e]);
    }
  }
  const gaps: Array<[number, number]> = [];
  let cursor = 0;
  for (const [s, e] of merged) {
    if (s > cursor) {
      gaps.push([cursor, s - 1]);
    }
    cursor = Math.max(cursor, e + 1);
  }
  if (cursor < totalLines) {
    gaps.push([cursor, totalLines - 1]);
  }
  return gaps;
}

function chunksFromSymbols(
  abs: string,
  rel: string,
  lines: string[],
  symbols: vscode.DocumentSymbol[],
): RawChunk[] {
  const flat: Array<{ kind: string; name: string; startLine: number; endLine: number }> = [];

  const visit = (s: vscode.DocumentSymbol, parentName: string) => {
    const kind = symbolKindToString(s.kind);
    const qualified = parentName ? `${parentName}.${s.name}` : s.name;
    const startLine = s.range.start.line;
    const endLine = Math.min(s.range.end.line, lines.length - 1);
    const isContainer = (
      kind === "class" || kind === "interface" || kind === "namespace" ||
      kind === "module" || kind === "enum" || kind === "object" || kind === "struct"
    );
    const isLeaf = kind === "function" || kind === "method" || kind === "constructor";
    if (isContainer && s.children && s.children.length > 0) {
      for (const c of s.children) {
        visit(c, qualified);
      }
      return;
    }
    if (isLeaf || isContainer) {
      flat.push({ kind, name: qualified, startLine, endLine });
      if (s.children && s.children.length > 0) {
        for (const c of s.children) {
          visit(c, qualified);
        }
      }
    }
  };

  for (const s of symbols) {
    visit(s, "");
  }

  flat.sort((a, b) => a.startLine - b.startLine || a.endLine - b.endLine);
  const dedup: typeof flat = [];
  for (const sym of flat) {
    const last = dedup[dedup.length - 1];
    if (last && last.startLine === sym.startLine && last.endLine === sym.endLine) {
      continue;
    }
    dedup.push(sym);
  }

  const chunks: RawChunk[] = [];
  const covered: Array<[number, number]> = [];
  for (const sym of dedup) {
    const span = sym.endLine - sym.startLine + 1;
    if (span > MAX_CHUNK_LINES) {
      for (let s = sym.startLine; s <= sym.endLine; s += MAX_CHUNK_LINES) {
        const e = Math.min(s + MAX_CHUNK_LINES - 1, sym.endLine);
        chunks.push(materializeChunk(abs, rel, lines, sym.kind, sym.name, s, e));
        covered.push([s, e]);
      }
    } else {
      chunks.push(materializeChunk(abs, rel, lines, sym.kind, sym.name, sym.startLine, sym.endLine));
      covered.push([sym.startLine, sym.endLine]);
    }
  }

  const gaps = uncoveredRanges(covered, lines.length);
  for (const [s, e] of gaps) {
    if (e - s + 1 < MIN_CHUNK_LINES) {
      continue;
    }
    for (const [ws, we] of windowed(s, e)) {
      chunks.push(materializeChunk(abs, rel, lines, "module", path.basename(rel), ws, we));
    }
  }

  chunks.sort((a, b) => a.startLine - b.startLine);
  return chunks;
}

export async function chunkFile(abs: string, rel: string, content: string): Promise<RawChunk[]> {
  const lines = content.split("\n");
  if (lines.length <= MIN_CHUNK_LINES) {
    return [wholeFileChunk(abs, rel, content, lines.length)];
  }

  const symbols = await fetchDocumentSymbols(abs);
  if (symbols && symbols.length > 0) {
    const chunks = chunksFromSymbols(abs, rel, lines, symbols);
    if (chunks.length > 0) {
      return chunks;
    }
  }

  if (lines.length <= MAX_CHUNK_LINES) {
    return [wholeFileChunk(abs, rel, content, lines.length)];
  }
  return lineWindowChunks(abs, rel, lines, 0, lines.length);
}
