import * as fs from "fs";
import * as path from "path";

const MAX_IMAGE_BYTES = 8 * 1024 * 1024;
const MIMES: Record<string, string> = {
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".gif": "image/gif",
};

/** Read only verified image bytes; never grant the webview access to their directory. */
export async function readLocalImage(file: string): Promise<{ bytes: Buffer; mime: string; dataUrl: string }> {
  const mime = MIMES[path.extname(file).toLowerCase()];
  if (!mime) throw new Error("Image previews accept PNG, JPEG, WebP, or GIF files");
  const before = await fs.promises.lstat(file);
  if (!before.isFile() || before.size < 1 || before.size > MAX_IMAGE_BYTES) {
    throw new Error("Image must be a file between 1 byte and 8 MiB");
  }
  // Reject special files before open; nonblocking/no-follow flags cover replacement races.
  const flags = fs.constants.O_RDONLY | (fs.constants.O_NONBLOCK || 0) | (fs.constants.O_NOFOLLOW || 0);
  const handle = await fs.promises.open(file, flags);
  try {
    const stat = await handle.stat();
    if (!stat.isFile() || stat.size < 1 || stat.size > MAX_IMAGE_BYTES) {
      throw new Error("Image must be a file between 1 byte and 8 MiB");
    }
    // Bound the read even if the file grows between stat and read.
    const buffer = Buffer.alloc(stat.size + 1);
    let length = 0;
    while (length < buffer.length) {
      const { bytesRead } = await handle.read(buffer, length, buffer.length - length, length);
      if (!bytesRead) break;
      length += bytesRead;
    }
    if (length !== stat.size) throw new Error("Image changed while being read; retry the preview");
    const bytes = buffer.subarray(0, length);
    const valid = mime === "image/png" ? bytes.subarray(0, 8).equals(Buffer.from("89504e470d0a1a0a", "hex"))
      : mime === "image/jpeg" ? bytes.subarray(0, 3).equals(Buffer.from("ffd8ff", "hex"))
      : mime === "image/gif" ? ["GIF87a", "GIF89a"].includes(bytes.subarray(0, 6).toString("ascii"))
      : bytes.subarray(0, 4).toString("ascii") === "RIFF" && bytes.subarray(8, 12).toString("ascii") === "WEBP";
    if (!valid) throw new Error("Image content does not match its MIME type");
    return { bytes, mime, dataUrl: `data:${mime};base64,${bytes.toString("base64")}` };
  } finally {
    await handle.close();
  }
}
