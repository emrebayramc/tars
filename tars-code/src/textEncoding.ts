export type TextEncoding = "utf-8" | "windows-1252";

/** Every byte has its own character here, so text read this way is written back without loss. */
const WINDOWS_1252 = [...new TextDecoder("windows-1252").decode(Uint8Array.from({ length: 256 }, (_, byte) => byte))];
const WINDOWS_1252_BYTES = new Map(WINDOWS_1252.map((character, byte) => [character, byte]));

/** Text that isn't UTF-8 is read as Windows-1252, which also covers Latin-1. Other binary content has no encoding. */
export function decodeText(content: Buffer): { text: string; encoding?: TextEncoding } {
  try {
    return { text: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(content), encoding: "utf-8" };
  } catch {
    if (content.includes(0)) return { text: content.toString("utf8") };
    return { text: Array.from(content, byte => WINDOWS_1252[byte]).join(""), encoding: "windows-1252" };
  }
}

export function encodeText(text: string, encoding: TextEncoding): Buffer {
  if (encoding === "utf-8") return Buffer.from(text, "utf8");
  return Buffer.from(Array.from(text, character => {
    const byte = WINDOWS_1252_BYTES.get(character);
    if (byte === undefined) throw new Error(`The file is saved as Windows-1252, which has no “${character}”.`);
    return byte;
  }));
}
