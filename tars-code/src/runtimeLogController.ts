import * as fs from "fs";
import * as path from "path";
import { host, type HostLog } from "./host";

export interface RuntimeLogController {
  log: (message: string) => void;
  openRuntimeLog: () => Promise<void>;
}

export function createRuntimeLogController(
  storagePath: string,
  outputChannel: HostLog,
): RuntimeLogController {
  let runtimeLogFilePath: string | undefined;
  runtimeLogFilePath = path.join(storagePath, "runtime.log");
  try {
    fs.mkdirSync(path.dirname(runtimeLogFilePath), { recursive: true });
  } catch {
    runtimeLogFilePath = undefined;
  }

  function appendRuntimeLogLine(line: string): void {
    if (!runtimeLogFilePath) {
      return;
    }
    try {
      fs.appendFileSync(runtimeLogFilePath, `${line}\n`, { encoding: "utf8" });
    } catch {
      // Keep chat runtime alive even if local log writes fail.
    }
  }

  function log(message: string): void {
    const line = `[${new Date().toISOString()}] ${message}`;
    outputChannel.appendLine(line);
    appendRuntimeLogLine(line);
  }

  async function openRuntimeLog(): Promise<void> {
    if (!runtimeLogFilePath) {
      void host().ui.warn("TARS runtime log is not initialized yet.");
      return;
    }
    try {
      // Append mode creates a missing log without touching an existing one.
      await fs.promises.appendFile(runtimeLogFilePath, "");
      await host().files.showText(runtimeLogFilePath, { preview: false });
    } catch (error) {
      void host().ui.error(`Failed to open TARS runtime log: ${String(error)}`);
    }
  }

  log("TARS Chat extension activated");
  return {
    log,
    openRuntimeLog,
  };
}
