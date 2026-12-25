// npm unpacks node-pty's macOS helper without permission to run (microsoft/node-pty#850).
const fs = require("node:fs");
const path = require("node:path");

if (process.platform === "darwin") {
  const prebuilds = path.join(path.dirname(require.resolve("node-pty/package.json")), "prebuilds");
  for (const name of ["darwin-arm64", "darwin-x64"]) fs.chmodSync(path.join(prebuilds, name, "spawn-helper"), 0o755);
}
