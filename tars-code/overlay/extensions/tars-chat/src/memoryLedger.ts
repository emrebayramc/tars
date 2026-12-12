import * as fs from "fs";
import * as path from "path";
import { execFile } from "child_process";

const KIB = 1024;
export const MEMORY_LEDGER_INTERVAL_MS = 60_000;
export const MEMORY_LEDGER_MAX_BYTES = 5 * 1024 * 1024;
export const MEMORY_LEDGER_ARCHIVES = 7;

export interface IdeProcessMemory {
  pid: number;
  ppid: number;
  rssBytes: number;
  role: "browser" | "renderer" | "gpu" | "utility" | "extensionHost" | "other";
  executable: string;
}

export interface MemoryLedgerRecord {
  timestamp: string;
  extensionHost: {
    pid: number;
    rssBytes: number;
    heapUsedBytes: number;
    heapTotalBytes: number;
    externalBytes: number;
  };
  surfaces: number;
  panels: number;
  activeAborts: number;
  ide?: {
    rootPid: number;
    processCount: number;
    rssBytes: number;
    processes: IdeProcessMemory[];
  };
  processSnapshotError?: string;
}

interface ProcessRow {
  pid: number;
  ppid: number;
  rssBytes: number;
  command: string;
}

export interface MemoryLedger {
  sample: (record: Omit<MemoryLedgerRecord, "timestamp" | "ide" | "processSnapshotError">) => Promise<void>;
}

type ExecFile = (
  file: string,
  args: string[],
  options: { encoding: "utf8"; timeout: number; maxBuffer: number },
  callback: (error: Error | null, stdout: string, stderr: string) => void,
) => void;

function parseProcessRows(output: string): ProcessRow[] {
  return output.split("\n").flatMap((line) => {
    const match = line.match(/^\s*(\d+)\s+(\d+)\s+(\d+)\s+(.+?)\s*$/);
    if (!match) return [];
    return [{
      pid: Number(match[1]),
      ppid: Number(match[2]),
      rssBytes: Number(match[3]) * KIB,
      command: match[4],
    }];
  });
}

function isIdeProcess(command: string): boolean {
  return /(?:^|[/\\\s])(electron|code|tars)(?:\s|$)|electron helper/i.test(command);
}

function chromiumProcessRole(command: string): IdeProcessMemory["role"] | undefined {
  const type = command.match(/(?:^|\s)--type=([^\s]+)/i)?.[1]?.toLowerCase();
  switch (type) {
    case "renderer": return "renderer";
    case "gpu-process": return "gpu";
    case "utility": return "utility";
    default: return undefined;
  }
}

function processRole(command: string): IdeProcessMemory["role"] {
  if (/extensionhost|extension host/i.test(command)) return "extensionHost";
  const chromiumRole = chromiumProcessRole(command);
  if (chromiumRole) return chromiumRole;
  if (/renderer/i.test(command)) return "renderer";
  if (/gpu/i.test(command)) return "gpu";
  if (/utility|plugin|crashpad/i.test(command)) return "utility";
  if (/electron|\bcode\b|\btars\b/i.test(command)) return "browser";
  return "other";
}

function executableName(command: string): string {
  const executable = command.trim().split(/\s+/, 1)[0] || "unknown";
  return path.basename(executable).slice(0, 120);
}

export function selectIdeProcessFamily(rows: ProcessRow[], extensionHostPid: number): MemoryLedgerRecord["ide"] | undefined {
  const byPid = new Map(rows.map(row => [row.pid, row]));
  let current = byPid.get(extensionHostPid);
  let root = current;
  while (current) {
    if (isIdeProcess(current.command)) root = current;
    current = byPid.get(current.ppid);
  }
  if (!root || !isIdeProcess(root.command)) return undefined;

  const children = new Map<number, ProcessRow[]>();
  for (const row of rows) {
    const siblings = children.get(row.ppid) || [];
    siblings.push(row);
    children.set(row.ppid, siblings);
  }
  const family: ProcessRow[] = [];
  const pending = [root];
  while (pending.length) {
    const row = pending.pop();
    if (!row) continue;
    family.push(row);
    pending.push(...(children.get(row.pid) || []));
  }
  const processes = family.map(row => ({
    pid: row.pid,
    ppid: row.ppid,
    rssBytes: row.rssBytes,
    role: processRole(row.command),
    executable: executableName(row.command),
  })).sort((a, b) => b.rssBytes - a.rssBytes);
  return {
    rootPid: root.pid,
    processCount: processes.length,
    rssBytes: processes.reduce((total, row) => total + row.rssBytes, 0),
    processes,
  };
}

function captureIdeProcesses(exec: ExecFile, extensionHostPid: number): Promise<MemoryLedgerRecord["ide"]> {
  if (process.platform === "win32") return Promise.resolve(undefined);
  return new Promise((resolve, reject) => {
    exec("ps", ["-axo", "pid=,ppid=,rss=,command="], {
      encoding: "utf8",
      timeout: 3_000,
      maxBuffer: 2 * 1024 * 1024,
    }, (error, stdout, stderr) => {
      if (error) {
        reject(new Error(stderr.trim() || error.message));
        return;
      }
      resolve(selectIdeProcessFamily(parseProcessRows(stdout), extensionHostPid));
    });
  });
}

function rotateLedger(filePath: string): void {
  try {
    if (!fs.existsSync(filePath) || fs.statSync(filePath).size < MEMORY_LEDGER_MAX_BYTES) return;
    fs.rmSync(`${filePath}.${MEMORY_LEDGER_ARCHIVES}`, { force: true });
    for (let archive = MEMORY_LEDGER_ARCHIVES - 1; archive >= 1; archive -= 1) {
      const source = `${filePath}.${archive}`;
      if (fs.existsSync(source)) fs.renameSync(source, `${filePath}.${archive + 1}`);
    }
    fs.renameSync(filePath, `${filePath}.1`);
  } catch {
    // Sampling must not affect chat if the local diagnostic ledger cannot rotate.
  }
}

export function createMemoryLedger(
  filePath: string,
  options: { execFile?: ExecFile; extensionHostPid?: number } = {},
): MemoryLedger {
  const exec = options.execFile || execFile;
  const extensionHostPid = options.extensionHostPid || process.pid;
  let sampling = false;
  return {
    async sample(baseRecord): Promise<void> {
      if (sampling) return;
      sampling = true;
      try {
        const record: MemoryLedgerRecord = { timestamp: new Date().toISOString(), ...baseRecord };
        try {
          const ide = await captureIdeProcesses(exec, extensionHostPid);
          if (ide) record.ide = ide;
        } catch (error) {
          record.processSnapshotError = error instanceof Error ? error.message : String(error);
        }
        try {
          fs.mkdirSync(path.dirname(filePath), { recursive: true });
          rotateLedger(filePath);
          fs.appendFileSync(filePath, `${JSON.stringify(record)}\n`, { encoding: "utf8" });
        } catch {
          // Sampling must not affect chat if the local diagnostic ledger cannot be written.
        }
      } finally {
        sampling = false;
      }
    },
  };
}
