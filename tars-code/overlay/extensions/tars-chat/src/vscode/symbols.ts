import * as vscode from "vscode";

import type { HostSymbol } from "../host";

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

function toHostSymbol(symbol: vscode.DocumentSymbol): HostSymbol {
  return {
    name: symbol.name,
    kind: symbolKindToString(symbol.kind),
    startLine: symbol.range.start.line,
    endLine: symbol.range.end.line,
    children: (symbol.children ?? []).map(toHostSymbol),
  };
}

export async function documentSymbols(filePath: string): Promise<HostSymbol[] | null> {
  let result: vscode.DocumentSymbol[] | vscode.SymbolInformation[] | undefined;
  try {
    result = await vscode.commands.executeCommand<vscode.DocumentSymbol[] | vscode.SymbolInformation[]>(
      "vscode.executeDocumentSymbolProvider",
      vscode.Uri.file(filePath),
    );
  } catch {
    return null;
  }
  if (!Array.isArray(result) || result.length === 0) {
    return null;
  }
  return isDocumentSymbolArray(result) ? result.map(toHostSymbol) : null;
}
