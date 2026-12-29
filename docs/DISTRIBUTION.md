# Distribution

TARS ships a local Python package, desktop app builds published as GitHub
Releases by `.github/workflows/distribute.yml`, and a separate Chrome extension.

## Chrome extension

The unpacked [Chrome extension](../chrome-extension/README.md) has no build step.
Package only its committed directory from the reviewed main revision, with
`manifest.json` at the ZIP root. Use a distinct `chrome-v<manifest version>`
tag and `--latest=false` to keep desktop update links on desktop releases.

```bash
git archive --format=zip --output=tars-for-chrome.zip HEAD:chrome-extension
```

## Python package

Metadata and console scripts (`tars`, `tars-doctor`, `tars-setup`,
`tars-slack`, `tars-slack-read`) are in `pyproject.toml`. The build backend is
Hatchling.

```bash
python -m pip install --upgrade build
python -m build
```

The package is not published to PyPI. Before publishing it anywhere, install
the wheel in a fresh virtual environment and check that the console scripts
start.

## Desktop release

**Distribute TARS** (`.github/workflows/distribute.yml`) runs manually from the
Actions tab or with `gh workflow run distribute.yml`. It has two modes:

- **Dry run** (default, `publish` off): builds every platform from the current
  commit, validates the artifacts, and uploads them plus `SHA256SUMS.txt` and
  `releases.json` as workflow artifacts. It does not commit, tag, or release.
  `version` is optional (defaults to `0.0.0-dev.<run number>`).

  ```bash
  gh workflow run distribute.yml --ref <branch> -f publish=false
  ```

- **Publish** (`publish` on, `version` required, `main` only): builds and
  validates like a dry run. Once every build passes, it bumps the version
  markers with `scripts/bump_distribution_version.py`, commits
  `chore: release <version>` to `main`, pushes tag `v<version>`, and creates the
  GitHub Release.

  ```bash
  gh workflow run distribute.yml --ref main -f publish=true -f version=0.3.0
  ```

Optional input: `prerelease`.

### Artifacts

| OS | File | Notes |
| --- | --- | --- |
| macOS (Apple Silicon) | `tars-macos-arm64.pkg` | Installs `TARS.app` in Applications and opens it; Developer ID signed and notarized when the macOS secrets are set, otherwise the app is ad-hoc signed and the installer unsigned |
| Windows x64 | `tars-setup-windows-x64.exe` | Per-user installer; installer and binaries signed when the Windows secrets are set |
| Linux x64 | `tars-linux-x64.deb` | Debian/Ubuntu package; installs `/opt/TARS`, `tars.desktop` and the icon |
| Linux x64 | `tars-linux-x64.rpm` | Fedora/RHEL/openSUSE package with the same layout |
| Linux x64 | `tars-linux-x64.tar.gz` | Portable archive; run `tars-linux-x64/tars` |

[electron-builder](https://www.electron.build) makes the packages from
`tars-code/electron-builder.cjs`, with the Electron version pinned in
`tars-code/package.json`. To build the packages for your own system:

```bash
cd tars-code && npm ci && npm run package
```

This needs [uv](https://docs.astral.sh/uv/). `scripts/bundle-backend.js` uses it
to put Python, the locked dependencies and the backend in `tars-code/backend/`,
and every package carries that folder. The app runs this backend with its data
in `storage/backend` in the app's data folder, or in the TARS folder chosen in
Settings.

Ubuntu 23.10 and newer block the app's sandbox unless a package set it up. The
`.deb` does; for the portable archive, do it once in the extracted folder:

```bash
sudo chown root:root chrome-sandbox && sudo chmod 4755 chrome-sandbox
```

The Linux terminal module is compiled on the Ubuntu 22.04 runner, so Linux
packages need glibc 2.35 or newer. Linux packages are not signed. Every release
also carries `SHA256SUMS.txt` and `releases.json`
(`scripts/write_release_manifest.py`). `scripts/validate_release_artifacts.py`
rejects a release whose files are missing, unexpected, or contain secrets,
source maps, or source files other than the backend's Python.

### Code signing

Signing turns on by itself on `main` when its secrets are set (Settings >
Secrets and variables > Actions). Otherwise the build stays unsigned and the job log
shows a notice. Secrets are only passed to the steps that use them.

**macOS (Developer ID + notarization).** Needs an Apple Developer Program
membership.

- `MACOS_CERTIFICATE_P12_BASE64`: a *Developer ID Application* certificate
  with its private key, exported from Keychain Access as `.p12`, then
  `base64 -i cert.p12 | pbcopy`.
- `MACOS_CERTIFICATE_PASSWORD`: the `.p12` export password.
- `MACOS_INSTALLER_CERTIFICATE_P12_BASE64` and
  `MACOS_INSTALLER_CERTIFICATE_PASSWORD`: the same for a *Developer ID
  Installer* certificate, which signs the `.pkg`.
- Notarization, either an App Store Connect API key (preferred; App Store
  Connect > Users and Access > Integrations > Team Keys, role Developer):
  `APPLE_API_KEY_P8_BASE64` (`base64 -i AuthKey_XXXX.p8`), `APPLE_API_KEY_ID`,
  `APPLE_API_ISSUER_ID`;
  or an Apple ID: `APPLE_ID`, `APPLE_TEAM_ID`, and `APPLE_APP_PASSWORD` (an
  app-specific password from account.apple.com).

electron-builder signs the app with hardened runtime and the installer, submits
them with `notarytool`, and staples them. With a certificate but no notarization
credentials, the app is signed but not notarized.

**Windows (Azure Artifact Signing, formerly Trusted Signing).** Code-signing
keys must now live in hardware or a cloud HSM, so a `.pfx` in a secret is not
supported. Create an Artifact Signing account and a Public Trust certificate
profile in Azure (identity validation is required), and an app registration
with the *Certificate Profile Signer* role (named "Trusted Signing" or
"Artifact Signing" Certificate Profile Signer in the portal) on that account.

- `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`: the app
  registration.
- `AZURE_ARTIFACT_SIGNING_ENDPOINT`: the account's regional endpoint, for
  example `https://eus.codesigning.azure.net/`.
- `AZURE_ARTIFACT_SIGNING_ACCOUNT`: the signing account name.
- `AZURE_ARTIFACT_SIGNING_PROFILE`: the certificate profile name.

All `.exe`, `.dll` and `.node` files in the app are signed before the
installer is built, then the installer itself. The uninstaller is not
signed.

### Repository settings the workflow needs

- **Actions enabled**, with GitHub-hosted `ubuntu-latest`, `ubuntu-22.04`,
  `macos-latest` and `windows-2022` runners.
- **`contents: write`** for the `release` job. The workflow requests it there,
  so the default workflow token can stay read-only, but an organization policy
  must not cap `GITHUB_TOKEN` at read.
- **Push access for `github-actions[bot]`** (publish only) to `main` and to
  `v*` tags. If `main` is protected against direct pushes, allow the bot to
  bypass the rule.

## Update notifications

The app checks for a newer release at startup and every six hours, and links to
the download for your system. It does not install updates itself. It reads:

```
https://github.com/emrebayramc/tars/releases/latest/download/releases.json
```

`tars.releaseManifestUrl` in the app's `settings.json` changes the address.
Forks can point it at their own release; an empty value turns the check off.

## Licenses and SBOM

`.github/workflows/sbom.yml` builds a CycloneDX SBOM on every push to `main`.
Run it manually to also produce Python and npm license reports
(`scripts/generate_license_report.sh`). Neither is attached to releases
automatically; attach them by hand if you need them.

Packages include the root `LICENSE` and `THIRD_PARTY_NOTICES.md`, the license
file of each bundled npm package, and Electron's and Chromium's notices.

## Known gaps

- Signed and notarized builds need the maintainer's certificates (see
  [Code signing](#code-signing)); without them users see OS warnings.
- No Linux arm64 or macOS Intel desktop build.
- No PyPI package.
