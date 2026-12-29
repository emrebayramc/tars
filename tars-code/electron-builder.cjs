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
    { from: "backend", to: "backend" },
    { from: "../LICENSE", to: "LICENSE.txt" },
    { from: "../THIRD_PARTY_NOTICES.md", to: "THIRD_PARTY_NOTICES.md" },
  ],
  // node-pty ships a build that works in any Electron version, or npm makes one.
  npmRebuild: false,
  publish: null,
  mac: {
    category: "public.app-category.developer-tools",
    target: { target: "pkg", arch: "arm64" },
    artifactName: "tars-macos-arm64.pkg",
    // Without a certificate the app gets an ad-hoc signature, which Apple Silicon needs to run it.
    identity: process.env.CSC_LINK ? undefined : "-",
  },
  pkg: {
    // Always /Applications, even when another copy of the app exists.
    isRelocatable: false,
    allowAnywhere: false, allowCurrentUserHome: false, allowRootDirectory: true,
    // resources/pkg-scripts/postinstall opens the app.
    scripts: "pkg-scripts",
    // The installer asks to quit a running TARS before it replaces it.
    mustClose: ["io.github.emrebayramc.tars"],
  },
  win: { target: { target: "nsis", arch: "x64" }, artifactName: "tars-setup-windows-x64.exe" },
  linux: {
    category: "Development",
    executableName: "tars",
    maintainer: "TARS Contributors",
    target: ["tar.gz", "deb", "rpm"].map(target => ({ target, arch: "x64" })),
    artifactName: "tars-linux-x64.${ext}",
  },
  // Otherwise removing the package leaves empty folders behind.
  rpm: { fpm: ["--directories=/opt/TARS"] },
};
