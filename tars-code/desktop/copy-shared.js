// Puts the page scripts and setting definitions shared with the VS Code version next to the compiled code.
const fs = require("node:fs");
const path = require("node:path");

const shared = path.join("overlay", "extensions", "tars-chat");
for (const name of ["media", "package.json"]) {
  fs.cpSync(path.join(__dirname, "..", shared, name), path.join(__dirname, "out", shared, name), { recursive: true });
}

// npm unpacks node-pty's macOS helper without permission to run (microsoft/node-pty#850).
if (process.platform === "darwin") {
  const prebuilds = path.join(path.dirname(require.resolve("node-pty/package.json")), "prebuilds");
  for (const name of ["darwin-arm64", "darwin-x64"]) fs.chmodSync(path.join(prebuilds, name, "spawn-helper"), 0o755);
}
