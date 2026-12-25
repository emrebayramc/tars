import * as fs from "fs";
import * as path from "path";

const CONTEXT_PATH = ".tars/context.json";
const SNAPSHOT_KEY = "__project_context_snapshot__";

export function readProjectContextSnapshot(
  wsDir: string, maxBytes: number, log?: (line: string) => void,
): Record<string, string> {
  const unavailable = (error: string): Record<string, string> => {
    log?.(`workspace_context: ${error}`);
    return { [SNAPSHOT_KEY]: JSON.stringify({ version: 1, state: "unavailable", error }) };
  };
  const present = JSON.stringify({ version: 1, state: "present" });
  const limit = maxBytes - Buffer.byteLength(present, "utf8");
  try {
    const fullPath = path.join(wsDir, CONTEXT_PATH);
    const stat = fs.statSync(fullPath);
    if (!stat.isFile()) {
      return unavailable("Project context path is not a file");
    }
    if (stat.size > limit) {
      return unavailable("Project context exceeds the workspace snapshot byte budget");
    }
    const buffer = fs.readFileSync(fullPath);
    if (buffer.length > limit) {
      return unavailable("Project context grew beyond the workspace snapshot byte budget");
    }
    return { [SNAPSHOT_KEY]: present, [CONTEXT_PATH]: buffer.toString("utf8") };
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return { [SNAPSHOT_KEY]: JSON.stringify({ version: 1, state: "missing" }) };
    }
    return unavailable(`Cannot read project context: ${String(error)}`);
  }
}
