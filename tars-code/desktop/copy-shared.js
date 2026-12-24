// Puts the page scripts and setting definitions shared with the VS Code version next to the compiled code.
const fs = require("node:fs");
const path = require("node:path");

const shared = path.join("overlay", "extensions", "tars-chat");
for (const name of ["media", "package.json"]) {
  fs.cpSync(path.join(__dirname, "..", shared, name), path.join(__dirname, "out", shared, name), { recursive: true });
}
