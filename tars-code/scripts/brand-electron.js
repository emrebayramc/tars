// From source, macOS takes the app's name and icon from Electron's own bundle, not from app.setName().
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

if (process.platform === "darwin") {
  // Outside Electron this module is the path of the executable, which it downloads if needed.
  const bundle = path.resolve(require("electron"), "../../..");
  const plist = path.join(bundle, "Contents/Info.plist");
  const name = key => execFileSync("plutil", ["-extract", key, "raw", plist], { encoding: "utf8" }).trim();
  if (name("CFBundleName") !== "TARS") {
    fs.copyFileSync(path.join(__dirname, "../resources/icon.icns"), path.join(bundle, "Contents/Resources", name("CFBundleIconFile")));
    for (const key of ["CFBundleDisplayName", "CFBundleName"]) execFileSync("plutil", ["-replace", key, "-string", "TARS", plist]);
    // macOS rereads the bundle once its date changes.
    fs.utimesSync(bundle, new Date(), new Date());
  }
}
