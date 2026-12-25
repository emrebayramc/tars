import { randomUUID } from "node:crypto";
import * as os from "node:os";
import { spawn, type IPty } from "node-pty";

import type { HostTerminals } from "../../overlay/extensions/tars-chat/src/host";

/** Output kept for a terminal that is shown again after the window closed. */
const KEPT_OUTPUT = 400_000;

interface Terminal {
  id: string;
  title: string;
  /** The folder it was opened for; output from TARS has none. */
  folder?: string;
  output: string;
  /** Everything ever written, so that a viewer can skip what it already has. */
  written: number;
  process?: IPty;
}

type Emit = (name: string, value: unknown) => void;

/** The terminals in the side panel: the user's own shells, and a view of the commands TARS runs. */
export function createTerminals(emit: Emit) {
  const terminals = new Map<string, Terminal>();

  const list = () => [...terminals.values()].map(({ id, title, folder }) => ({ id, title, folder }));
  const changed = () => emit("terminals", list());

  function write(terminal: Terminal, data: string): void {
    terminal.output = (terminal.output + data).slice(-KEPT_OUTPUT);
    terminal.written += data.length;
    emit("terminal-output", { id: terminal.id, data, written: terminal.written });
  }

  function add(terminal: Omit<Terminal, "id" | "output" | "written">): Terminal {
    const added = { ...terminal, id: randomUUID(), output: "", written: 0 };
    terminals.set(added.id, added);
    return added;
  }

  function open(folder: string): string {
    const [shell, ...args] = process.platform === "win32" ? ["powershell.exe"] : [os.userInfo().shell || "/bin/sh", "-l"];
    const used = new Set([...terminals.values()].filter(other => other.folder === folder).map(other => other.title));
    let number = 1;
    while (used.has(`Terminal ${number}`)) number += 1;
    const terminal = add({ title: `Terminal ${number}`, folder });
    try {
      terminal.process = spawn(shell, args, {
        cwd: folder, name: "xterm-256color", env: { ...process.env, COLORTERM: "truecolor", TERM_PROGRAM: "TARS" },
      });
    } catch (error) {
      terminals.delete(terminal.id);
      throw error;
    }
    terminal.process.onData(data => write(terminal, data));
    terminal.process.onExit(() => { if (terminals.delete(terminal.id)) changed(); });
    changed();
    return terminal.id;
  }

  const openOutput: HostTerminals["openOutput"] = (name, output) => {
    const terminal = add({ title: `${name} commands` });
    output.opened(chunk => write(terminal, chunk));
    changed();
  };

  return {
    list,
    open,
    openOutput,
    read: (id: string) => {
      const terminal = terminals.get(id);
      return { output: terminal?.output ?? "", written: terminal?.written ?? 0, readOnly: !terminal?.process };
    },
    input: (id: string, data: string) => { terminals.get(id)?.process?.write(data); },
    resize: (id: string, columns: number, rows: number) => { terminals.get(id)?.process?.resize(columns, rows); },
    close: (id: string) => { terminals.get(id)?.process?.kill(); },
    dispose: () => {
      for (const { process } of terminals.values()) process?.kill();
      terminals.clear();
    },
  };
}
