import * as fs from "fs";
import * as os from "os";
import * as path from "path";

function chromeUserDataDir(): string {
  if (process.platform === "darwin") {
    return path.join(os.homedir(), "Library", "Application Support", "Google", "Chrome");
  }
  if (process.platform === "win32") {
    return path.join(process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local"), "Google", "Chrome", "User Data");
  }
  return path.join(process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"), "google-chrome");
}

export function chromeDebugEndpoint(userDataDir?: string): string {
  const directory = userDataDir ? path.resolve(userDataDir) : chromeUserDataDir();
  const portFile = path.join(directory, "DevToolsActivePort");
  let contents: string;
  try {
    contents = fs.readFileSync(portFile, "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") {
      throw new Error(`Could not read Chrome's debugging endpoint file: ${portFile}`, { cause: error });
    }
    throw new Error(
      `Chrome remote debugging is not available in ${directory}. In the Chrome profile you want to use, open chrome://inspect/#remote-debugging and enable remote debugging, then retry browser_connect.`,
    );
  }
  const [rawPort, rawPath] = contents.split(/\r?\n/);
  const port = Number(rawPort);
  const browserPath = rawPath?.trim() || "";
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !/^\/devtools\/browser(?:\/[\w-]+)?$/.test(browserPath)) {
    throw new Error(`Invalid Chrome debugging endpoint in ${portFile}`);
  }
  return `ws://127.0.0.1:${port}${browserPath}`;
}
