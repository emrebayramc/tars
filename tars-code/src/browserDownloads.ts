import * as crypto from "crypto";
import * as fs from "fs";
import * as http from "http";
import * as https from "https";
import * as path from "path";

const MAX_BROWSER_DOWNLOAD_BYTES = 50 * 1024 * 1024;
const MAX_REDIRECTS = 10;

type AnyPage = any;
type ClickTarget = (page: AnyPage, args: Record<string, any>) => Promise<void>;

const observedResources = new WeakMap<object, Set<string>>();

function temporaryPathFor(destination: string): string {
  return path.join(
    path.dirname(destination),
    `.${path.basename(destination)}.${crypto.randomBytes(6).toString("hex")}.part`,
  );
}

function downloadLimitError(bytes: number): Error {
  return new Error(`browser_download refused ${bytes} bytes; the limit is ${MAX_BROWSER_DOWNLOAD_BYTES} bytes`);
}

export function browserDownloadDestination(workspaceDir: string, requestedPath: unknown): string {
  const relativePath = String(requestedPath || "").trim();
  if (!relativePath) {
    throw new Error("browser_download requires a repository-relative path");
  }
  const repositoryRoot = fs.realpathSync.native(workspaceDir);
  const candidate = path.resolve(repositoryRoot, relativePath);
  const withinRepository = (candidatePath: string) => (
    candidatePath === repositoryRoot || candidatePath.startsWith(`${repositoryRoot}${path.sep}`)
  );
  if (!withinRepository(candidate)) {
    throw new Error(`browser_download path is outside the active repository: ${relativePath}`);
  }
  const suffix: string[] = [];
  let existingAncestor = candidate;
  while (!fs.existsSync(existingAncestor)) {
    const parent = path.dirname(existingAncestor);
    if (parent === existingAncestor) {
      break;
    }
    suffix.unshift(path.basename(existingAncestor));
    existingAncestor = parent;
  }
  const canonicalPath = path.join(fs.realpathSync.native(existingAncestor), ...suffix);
  if (!withinRepository(canonicalPath)) {
    throw new Error(`browser_download path resolves outside the active repository: ${relativePath}`);
  }
  fs.mkdirSync(path.dirname(canonicalPath), { recursive: true });
  const parent = fs.realpathSync.native(path.dirname(canonicalPath));
  if (!withinRepository(parent)) {
    throw new Error(`browser_download path resolves outside the active repository: ${relativePath}`);
  }
  const destination = path.join(parent, path.basename(canonicalPath));
  if (fs.existsSync(destination)) {
    throw new Error(`browser_download destination already exists: ${relativePath}`);
  }
  return destination;
}

export function browserDownloadUrl(requestedUrl: unknown): string {
  const url = String(requestedUrl || "").trim();
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new Error("browser_download url must be a valid HTTP(S) URL");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("browser_download url must use HTTP(S)");
  }
  return parsed.href;
}

async function writeFileChunk(file: fs.promises.FileHandle, bytes: Buffer): Promise<void> {
  let offset = 0;
  while (offset < bytes.length) {
    const { bytesWritten } = await file.write(bytes, offset, bytes.length - offset, offset);
    offset += bytesWritten;
  }
}

export async function saveDownloadStream(destination: string, source: AsyncIterable<Buffer>): Promise<void> {
  const temporaryPath = temporaryPathFor(destination);
  let file: fs.promises.FileHandle | undefined;
  let bytes = 0;
  try {
    file = await fs.promises.open(temporaryPath, "wx");
    for await (const chunk of source) {
      const nextBytes = bytes + chunk.length;
      if (nextBytes > MAX_BROWSER_DOWNLOAD_BYTES) {
        (source as any).destroy?.();
        throw downloadLimitError(nextBytes);
      }
      await writeFileChunk(file, chunk);
      bytes = nextBytes;
    }
    await file.close();
    file = undefined;
    await fs.promises.rename(temporaryPath, destination);
  } finally {
    await file?.close().catch(() => undefined);
    await fs.promises.rm(temporaryPath, { force: true }).catch(() => undefined);
  }
}

export function recordBrowserObservedResource(page: AnyPage, resourceUrl: unknown): void {
  let url: string;
  try {
    url = browserDownloadUrl(resourceUrl);
  } catch {
    return;
  }
  let resources = observedResources.get(page);
  if (!resources) {
    resources = new Set();
    observedResources.set(page, resources);
  }
  resources.add(url);
}

function requireBrowserObservedResource(page: AnyPage, requestedUrl: string): string {
  const url = browserDownloadUrl(requestedUrl);
  if (!observedResources.get(page)?.has(url)) {
    throw new Error(`browser_download URL was not observed in the active browser workflow: ${url}`);
  }
  return url;
}

function redirectTargetUrl(url: string, location: string | string[] | undefined): string {
  const redirectUrl = browserDownloadUrl(new URL(String(location), url).href);
  if (new URL(url).protocol === "https:" && new URL(redirectUrl).protocol !== "https:") {
    throw new Error(`browser_download refused HTTPS-to-HTTP redirect from ${url}`);
  }
  return redirectUrl;
}

async function requestResource(
  page: AnyPage,
  requestedUrl: string,
  redirects = 0,
  isInitialRequest = true,
): Promise<{ response: any; url: string }> {
  const url = isInitialRequest
    ? requireBrowserObservedResource(page, requestedUrl)
    : browserDownloadUrl(requestedUrl);
  const parsed = new URL(url);
  const cookies = await page.context().cookies(url).catch(() => []);
  const cookieHeader = cookies.map((cookie: any) => `${cookie.name}=${cookie.value}`).join("; ");
  const client = parsed.protocol === "https:" ? https : http;
  const response = await new Promise<any>((resolve, reject) => {
    const request = client.get(url, { headers: cookieHeader ? { cookie: cookieHeader } : undefined }, resolve);
    request.once("error", reject);
    request.setTimeout(45000, () => request.destroy(new Error(`browser_download request timed out for ${url}`)));
  });
  if (response.statusCode >= 300 && response.statusCode < 400 && response.headers.location) {
    response.resume();
    if (redirects >= MAX_REDIRECTS) {
      throw new Error(`browser_download exceeded ${MAX_REDIRECTS} redirects for ${url}`);
    }
    const redirectUrl = redirectTargetUrl(url, response.headers.location);
    return requestResource(page, redirectUrl, redirects + 1, false);
  }
  if (response.statusCode < 200 || response.statusCode >= 300) {
    response.resume();
    throw new Error(`browser_download request failed with HTTP ${response.statusCode} for ${url}`);
  }
  const contentLength = Number(response.headers["content-length"] || 0);
  if (Number.isFinite(contentLength) && contentLength > MAX_BROWSER_DOWNLOAD_BYTES) {
    response.destroy();
    throw downloadLimitError(contentLength);
  }
  return { response, url };
}

async function saveUrlDownload(page: AnyPage, url: string, destination: string): Promise<string> {
  const { response, url: finalUrl } = await requestResource(page, url);
  await saveDownloadStream(destination, response);
  return `Downloaded: ${destination}\nSource: ${finalUrl}`;
}

async function prepareBrowserDownload(page: AnyPage): Promise<{
  cleanup: () => Promise<void>;
  waitForDownload: () => Promise<{ url: string; suggestedFilename: string }>;
}> {
  const session = await page.context().newCDPSession(page);
  let fallbackTimeout: ReturnType<typeof setTimeout> | undefined;
  const clearFallbackTimeout = () => {
    if (fallbackTimeout !== undefined) {
      clearTimeout(fallbackTimeout);
      fallbackTimeout = undefined;
    }
  };
  let resolveDownload: ((download: { url: string; suggestedFilename: string }) => void) | undefined;
  const downloadStarted = new Promise<{ url: string; suggestedFilename: string }>((resolve) => {
    resolveDownload = resolve;
  });
  const downloadHandler = (event: any) => resolveDownload?.({
    url: event.url,
    suggestedFilename: event.suggestedFilename,
  });
  session.on("Browser.downloadWillBegin", downloadHandler);
  await session.send("Browser.setDownloadBehavior", { behavior: "deny", eventsEnabled: true });
  return {
    cleanup: async () => {
      clearFallbackTimeout();
      session.off("Browser.downloadWillBegin", downloadHandler);
      await session.detach().catch(() => undefined);
    },
    waitForDownload: () => {
      clearFallbackTimeout();
      const fallback = new Promise<never>((_, reject) => {
        fallbackTimeout = setTimeout(() => reject(new Error("browser download did not begin within 45 seconds")), 45000);
      });
      return Promise.race([downloadStarted, fallback]).finally(clearFallbackTimeout);
    },
  };
}

async function* browserLocalDownloadStream(page: AnyPage, url: string): AsyncGenerator<Buffer> {
  const streamId = crypto.randomBytes(12).toString("hex");
  await page.evaluate(async ({ id, sourceUrl }: { id: string; sourceUrl: string }) => {
    const response = await fetch(sourceUrl);
    if (!response.ok || !response.body) {
      throw new Error(`browser_download could not read browser-local resource: ${response.status}`);
    }
    const streams = ((globalThis as any).__tarsBrowserDownloadStreams ||= new Map());
    streams.set(id, { reader: response.body.getReader(), bytes: undefined, offset: 0 });
  }, { id: streamId, sourceUrl: url });
  try {
    while (true) {
      const chunk = await page.evaluate(async ({ id, maxBytes }: { id: string; maxBytes: number }) => {
        const streams = (globalThis as any).__tarsBrowserDownloadStreams as Map<string, any> | undefined;
        const stream = streams?.get(id);
        if (!stream) {
          throw new Error("browser_download browser-local stream is unavailable");
        }
        while (!stream.bytes || stream.offset >= stream.bytes.length) {
          const result = await stream.reader.read();
          if (result.done) {
            streams?.delete(id);
            return null;
          }
          stream.bytes = result.value;
          stream.offset = 0;
        }
        const bytes = stream.bytes.slice(stream.offset, stream.offset + maxBytes);
        stream.offset += bytes.length;
        let binary = "";
        for (const byte of bytes) {
          binary += String.fromCharCode(byte);
        }
        return btoa(binary);
      }, { id: streamId, maxBytes: 64 * 1024 });
      if (chunk === null) {
        return;
      }
      yield Buffer.from(chunk, "base64");
    }
  } finally {
    await page.evaluate(async (id: string) => {
      const streams = (globalThis as any).__tarsBrowserDownloadStreams as Map<string, any> | undefined;
      const stream = streams?.get(id);
      streams?.delete(id);
      await stream?.reader.cancel();
    }, streamId).catch(() => undefined);
  }
}

async function saveBrowserLocalDownload(page: AnyPage, url: string, destination: string): Promise<string> {
  await saveDownloadStream(destination, browserLocalDownloadStream(page, url));
  return `Downloaded: ${destination}\nSource: ${new URL(url).protocol} browser-local resource`;
}

async function saveBrowserDownload(page: AnyPage, args: Record<string, any>, clickTarget: ClickTarget, destination: string): Promise<string> {
  const control = await prepareBrowserDownload(page);
  try {
    const download = control.waitForDownload();
    await clickTarget(page, args);
    const sourceUrl = String((await download).url || "").trim();
    const protocol = new URL(sourceUrl).protocol;
    if (protocol === "http:" || protocol === "https:") {
      recordBrowserObservedResource(page, sourceUrl);
      return saveUrlDownload(page, sourceUrl, destination);
    }
    if (protocol === "blob:" || protocol === "data:") {
      return saveBrowserLocalDownload(page, sourceUrl, destination);
    }
    throw new Error(`browser_download triggered unsupported URL scheme: ${protocol}`);
  } finally {
    await control.cleanup();
  }
}

export async function downloadBrowserResource(
  page: AnyPage,
  args: Record<string, any>,
  workspaceDir: string,
  clickTarget: ClickTarget,
): Promise<string> {
  const destination = browserDownloadDestination(workspaceDir, args.path);
  const requestedUrl = String(args.url || "").trim();
  const selector = String(args.selector || "").trim();
  const text = String(args.text || "").trim();
  const triggerCount = Number(Boolean(selector)) + Number(Boolean(text));
  if (requestedUrl && triggerCount) {
    throw new Error("browser_download accepts either url or selector/text, not both");
  }
  if (!requestedUrl && triggerCount !== 1) {
    throw new Error("browser_download requires url or exactly one of selector/text");
  }
  if (requestedUrl) {
    return saveUrlDownload(page, requireBrowserObservedResource(page, requestedUrl), destination);
  }
  return saveBrowserDownload(page, args, clickTarget, destination);
}
