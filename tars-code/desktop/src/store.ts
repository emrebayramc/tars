import { safeStorage } from "electron";
import { EventEmitter } from "node:events";
import * as fs from "node:fs";
import * as path from "node:path";

import type { Disposable, HostSettings, KeyValueStore, SecretStore } from "../../overlay/extensions/tars-chat/src/host";

export function listen<T>(emitter: EventEmitter, name: string, listener: (value: T) => void): Disposable {
  emitter.on(name, listener);
  return { dispose: () => { emitter.off(name, listener); } };
}

/** A small JSON object kept in memory and written through to disk. */
class JsonFile {
  private readonly data: Record<string, unknown>;

  constructor(private readonly filePath: string) {
    this.data = this.read();
  }

  private read(): Record<string, unknown> {
    if (!fs.existsSync(this.filePath)) return {};
    try {
      return JSON.parse(fs.readFileSync(this.filePath, "utf8")) as Record<string, unknown>;
    } catch (error) {
      const kept = `${this.filePath}.invalid-${Date.now()}`;
      fs.renameSync(this.filePath, kept);
      console.error(`Could not read ${this.filePath}; kept it as ${kept}: ${String(error)}`);
      return {};
    }
  }

  keys(): string[] {
    return Object.keys(this.data);
  }

  get(key: string): unknown {
    return this.data[key];
  }

  set(key: string, value: unknown): void {
    if (value === undefined) delete this.data[key];
    else this.data[key] = value;
    fs.mkdirSync(path.dirname(this.filePath), { recursive: true });
    const temporary = `${this.filePath}.tmp`;
    fs.writeFileSync(temporary, `${JSON.stringify(this.data, null, 2)}\n`, { mode: 0o600 });
    fs.renameSync(temporary, this.filePath);
  }
}

export function createState(filePath: string): KeyValueStore {
  const file = new JsonFile(filePath);
  return {
    keys: () => file.keys(),
    get: <T>(key: string) => file.get(key) as T | undefined,
    update: async (key, value) => file.set(key, value),
  };
}

/** Defaults come from the setting definitions both apps share. */
export function createSettings(filePath: string, packagePath: string): HostSettings {
  const file = new JsonFile(filePath);
  const changes = new EventEmitter();
  const { contributes } = JSON.parse(fs.readFileSync(packagePath, "utf8")) as {
    contributes: { configuration: { properties: Record<string, { default?: unknown }> } };
  };
  const definitions = contributes.configuration.properties;
  const getUser = <T>(name: string) => file.get(`tars.${name}`) as T | undefined;
  return {
    getUser,
    get: <T>(name: string) => getUser<T>(name) ?? definitions[`tars.${name}`]?.default as T | undefined,
    setUser: async (name, value) => {
      if (getUser(name) === value) return;
      file.set(`tars.${name}`, value);
      changes.emit("change", (affected: string) => affected === name);
    },
    onDidChange: listener => listen(changes, "change", listener),
  };
}

/** Values are encrypted with a key held by the operating system's credential store. */
export function createSecrets(filePath: string): SecretStore {
  const file = new JsonFile(filePath);
  const changes = new EventEmitter();
  return {
    get: async key => {
      const stored = file.get(key);
      if (typeof stored !== "string") return undefined;
      return (await safeStorage.decryptStringAsync(Buffer.from(stored, "base64"))).result;
    },
    store: async (key, value) => {
      if (!await safeStorage.isAsyncEncryptionAvailable()) throw new Error("This computer has no available credential storage.");
      file.set(key, (await safeStorage.encryptStringAsync(value)).toString("base64"));
      changes.emit("change", { key });
    },
    delete: async key => {
      file.set(key, undefined);
      changes.emit("change", { key });
    },
    onDidChange: listener => listen(changes, "change", listener),
  };
}
