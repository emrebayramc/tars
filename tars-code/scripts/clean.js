// Compiled files of deleted sources would otherwise stay behind and be tested or shipped.
require("node:fs").rmSync(require("node:path").join(__dirname, "..", "out"), { recursive: true, force: true });
