// Release packages; see docs/DISTRIBUTION.md. Build each one on its own system, since node-pty is native. File names must match scripts/validate_release_artifacts.py.
module.exports = {
  appId: "io.github.emrebayramc.tars",
  copyright: "TARS Contributors",
  directories: { buildResources: "resources", output: "release" },
  files: [
    "out", "media", "pages", "!**/*.{map,ts,py}", "!**/*.test.js",
    "!**/node_modules/node-pty/{deps,src,scripts,third_party}", "!**/node_modules/node-pty/prebuilds/!(${platform}-${arch})/**",
  ],
  extraResources: [
    { from: "../LICENSE", to: "LICENSE.txt" },
    { from: "../THIRD_PARTY_NOTICES.md", to: "THIRD_PARTY_NOTICES.md" },
  ],
  // node-pty ships a build that works in any Electron version, or npm makes one.
  npmRebuild: false,
  publish: null,
  mac: {
    category: "public.app-category.developer-tools",
    target: { target: "zip", arch: "arm64" },
    artifactName: "tars-macos-arm64.zip",
    // Without a certificate the app gets an ad-hoc signature, which Apple Silicon needs to run it.
    identity: process.env.CSC_LINK ? undefined : "-",
  },
  win: { target: { target: "nsis", arch: "x64" }, artifactName: "tars-setup-windows-x64.exe" },
  linux: {
    category: "Development",
    executableName: "tars",
    maintainer: "TARS Contributors",
    target: ["tar.gz", "deb", "rpm"].map(target => ({ target, arch: "x64" })),
    artifactName: "tars-linux-x64.${ext}",
  },
};
