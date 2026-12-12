# TARS Desktop

TARS Desktop is the editor for [TARS](https://github.com/emrebayramc/tars). It is
derived from [Code - OSS](https://github.com/microsoft/vscode), the MIT-licensed
source tree that underpins Visual Studio Code.

This project is not Microsoft Visual Studio Code, is not affiliated with or
endorsed by Microsoft, and does not use Microsoft product branding.

## License and attribution

- The Code - OSS source is copyright Microsoft Corporation and licensed under
  the MIT License; the notice is preserved in [`LICENSE.txt`](LICENSE.txt).
- Third-party notices are preserved in
  [`ThirdPartyNotices.txt`](ThirdPartyNotices.txt). Regenerate or verify them
  for the exact bundled dependency set before distributing binaries.
- TARS modifications are MIT licensed, copyright TARS Contributors (see the
  repository root `LICENSE`).

## What differs from Code - OSS

- `product.json`: TARS name and identifiers; no extension gallery, update URL,
  settings sync, telemetry, or crash-reporting configuration.
- `extensions/tars-chat/`: the built-in TARS chat extension.
- Small changes in the workbench (MCP and OAuth support for the chat
  extension, the welcome walkthrough) and in build and packaging scripts.
- Most upstream built-in extensions and the upstream `test/` and `remote/`
  folders were removed.

## Build and run

See [`../README.md`](../README.md). The short version is `../run.sh`, which
builds the editor and starts a local TARS backend on `127.0.0.1:8787`.

Optional environment values for the chat extension are listed in
[`.env.example`](.env.example). Never commit real secrets.

## Contributing and security

See the repository root `CONTRIBUTING.md` and `SECURITY.md`. Do not report TARS
issues to Microsoft or the upstream `microsoft/vscode` repository.
