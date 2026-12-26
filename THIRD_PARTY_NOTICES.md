# Third-party notices

TARS is licensed under the MIT License (see `LICENSE`). Parts of this
repository are derived from other projects and keep their own licenses.

## Desktop app dependencies (`tars-code`)

The desktop app runs on Electron (https://github.com/electron/electron), MIT
licensed, and includes the npm packages listed under `dependencies` in
`tars-code/package.json`. Packaged builds keep each package's license file next
to its code, and ship Electron's and Chromium's notices.

They also include Python (https://www.python.org), from
https://github.com/astral-sh/python-build-standalone, and the Python packages
locked in `uv.lock`, each with its own license file in `backend/`.

## Codicons (`tars-code/src/requestInspectorIcons.ts`)

The request inspector's icons come from
https://github.com/microsoft/vscode-codicons, Copyright (c) Microsoft
Corporation, licensed under CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/).

## marked (`tars-code/media/marked.min.js`)

marked v15.0.7 (https://github.com/markedjs/marked), Copyright (c) 2011-2025
Christopher Jeffrey, licensed under the MIT License. The license notice is kept
in the file header.
