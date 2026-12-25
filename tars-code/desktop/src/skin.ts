import * as fs from "node:fs";
import * as path from "node:path";

import type { ChatSurfaceSkin, TarsChatSurface } from "../../overlay/extensions/tars-chat/src/chatSurfaceBody";

export const PAGES = path.join(__dirname, "..", "..", "..", "pages");
const read = (name: string) => fs.readFileSync(path.join(PAGES, name), "utf8");

/** This app's layout for the shared chat and sidebar pages. */
export function skinFor(surface: TarsChatSurface): ChatSurfaceSkin {
  const name = surface === "dashboard" ? "sidebar" : "chat";
  return { body: read(`${name}.html`), styles: read(`${name}.css`) };
}
