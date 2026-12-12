# Third-party notices

TARS is licensed under the MIT License (see `LICENSE`). Parts of this
repository are derived from other projects and keep their own licenses.

## Code - OSS (`tars-code`)

The editor is built from Code - OSS (https://github.com/microsoft/vscode),
Copyright (c) Microsoft Corporation, licensed under the MIT License. The
repository pins an upstream commit in `tars-code/upstream.conf` and carries
changes to it in `tars-code/patches/`. See `tars-code/LICENSE.Code-OSS.txt`
for the license. `tars-code/prepare.sh` generates the full source tree in
`tars-code/vscode/`, which includes upstream `ThirdPartyNotices.txt` for the
components the editor bundles. Release builds ship the Code - OSS license and
`ThirdPartyNotices.txt`, and `prepare.sh` adds TARS's own `LICENSE` and
`NOTICE` as `licenses/TARS-LICENSE.txt` and `licenses/TARS-NOTICE.txt`.

## marked (`tars-code/overlay/extensions/tars-chat/media/marked.min.js`)

marked v15.0.7 (https://github.com/markedjs/marked), Copyright (c) 2011-2025
Christopher Jeffrey, licensed under the MIT License. The license notice is kept
in the file header.
