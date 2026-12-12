import * as path from "path";
import { fileURLToPath } from "url";
import { parseResourceReference } from "../media/chatResourceSyntax";

export interface ChatResource {
  path?: string;
  externalUrl?: string;
  line?: number;
  column?: number;
}

/** Parse Markdown destinations, not prose; literal code paths are passed separately. */
export function parseChatResource(input: string, cwd?: string, literal = false): ChatResource {
  const resource = parseResourceReference(input, literal);
  if (resource.kind === "external") return { externalUrl: resource.href };
  if (resource.kind === "anchor") throw new Error("Document anchors are handled inside the chat");
  const value = resource.kind === "file" ? fileURLToPath(resource.href) : resource.path;
  if (!path.isAbsolute(value) && !cwd) throw new Error("No repository is associated with this session");
  return {
    path: path.resolve(cwd || path.parse(value).root, value),
    line: resource.line,
    column: resource.column,
  };
}
