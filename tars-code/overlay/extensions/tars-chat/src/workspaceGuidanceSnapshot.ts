import * as fs from "fs";
import * as path from "path";

export const GUIDANCE_SNAPSHOT_KEY = "__workspace_guidance_snapshot__";
const GUIDANCE_PATHS = ["AGENTS.md", ".tars/rules.md", ".tars/common_rules.md"];

type PolicySource =
  | { state: "present"; bytes: number }
  | { state: "missing" }
  | { state: "unavailable"; reason: "read_failed" | "invalid_utf8" | "snapshot_budget" };

/** Policy is a complete source or an explicit unavailable receipt, never a preview. */
export function readWorkspaceGuidanceSnapshot(
  wsDir: string, maxBytes: number, log?: (line: string) => void,
): Record<string, string> {
  const files: Record<string, string> = {};
  const sources: Record<string, PolicySource> = {};
  let workspaceAvailable = false;
  try {
    workspaceAvailable = fs.statSync(wsDir).isDirectory();
  } catch (error) {
    log?.(`workspace_context: cannot inspect policy workspace: ${String(error)}`);
  }
  for (const rel of GUIDANCE_PATHS) {
    if (!workspaceAvailable) {
      sources[rel] = { state: "unavailable", reason: "read_failed" };
      continue;
    }
    const fullPath = path.join(wsDir, rel);
    try {
      const stat = fs.statSync(fullPath);
      if (!stat.isFile()) {
        sources[rel] = { state: "unavailable", reason: "read_failed" };
        continue;
      }
      if (stat.size > maxBytes) {
        sources[rel] = { state: "unavailable", reason: "snapshot_budget" };
        continue;
      }
      const buffer = fs.readFileSync(fullPath);
      if (buffer.length > maxBytes) {
        sources[rel] = { state: "unavailable", reason: "snapshot_budget" };
        continue;
      }
      try {
        files[rel] = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(buffer);
        sources[rel] = { state: "present", bytes: buffer.length };
      } catch (error) {
        sources[rel] = { state: "unavailable", reason: "invalid_utf8" };
        log?.(`workspace_context: invalid policy encoding in ${rel}: ${String(error)}`);
      }
    } catch (error) {
      sources[rel] = (error as NodeJS.ErrnoException).code === "ENOENT"
        ? { state: "missing" } : { state: "unavailable", reason: "read_failed" };
      if (sources[rel].state === "unavailable") {
        log?.(`workspace_context: cannot read policy ${rel}: ${String(error)}`);
      }
    }
  }
  const metadata = () => JSON.stringify({ version: 1, files: sources });
  const size = () => Buffer.byteLength(metadata(), "utf8")
    + Object.values(files).reduce((total, text) => total + Buffer.byteLength(text, "utf8"), 0);
  for (const rel of [...GUIDANCE_PATHS].reverse()) {
    if (size() <= maxBytes) { break; }
    if (Object.prototype.hasOwnProperty.call(files, rel)) {
      delete files[rel];
      sources[rel] = { state: "unavailable", reason: "snapshot_budget" };
    }
  }
  return { [GUIDANCE_SNAPSHOT_KEY]: metadata(), ...files };
}
