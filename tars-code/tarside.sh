#!/usr/bin/env bash
# Launch TARS Code connected to a remote TARS backend.
#
# Usage:
#   TARS_REMOTE_URL=https://tars-backend.example.com \
#   TARS_API_KEY=<your-key> \
#   ./tars-code/tarside.sh
#
# Or source from .env:
#   echo 'TARS_REMOTE_URL=https://...' >> .env
#   echo 'TARS_API_KEY=...' >> .env
#   ./tars-code/tarside.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARS_ROOT="$(dirname "$SCRIPT_DIR")"
VSCODE_DIR="$SCRIPT_DIR/vscode"

if [ -f "$TARS_ROOT/.env" ]; then
  set -a
  source "$TARS_ROOT/.env"
  set +a
fi

if [ -z "${TARS_REMOTE_URL:-}" ]; then
  echo "ERROR: TARS_REMOTE_URL is not set."
  echo "  Export it or add to .env, e.g.:"
  echo "  TARS_REMOTE_URL=https://tars-backend.example.com"
  exit 1
fi

if [ -z "${TARS_API_KEY:-}" ]; then
  echo "WARNING: TARS_API_KEY is not set. The remote backend may reject requests."
fi

echo "==> Remote backend: ${TARS_REMOTE_URL}"
echo "==> Checking health..."
if curl -sf --max-time 5 "${TARS_REMOTE_URL}/api/health" > /dev/null 2>&1; then
  echo "==> Backend is healthy."
else
  echo "WARNING: Backend at ${TARS_REMOTE_URL} is not responding. Continuing anyway."
fi

"$SCRIPT_DIR/prepare.sh"
cd "$VSCODE_DIR"

if [ -n "${CONDA_DEFAULT_ENV:-}" ]; then
  echo "WARNING: conda env '${CONDA_DEFAULT_ENV}' is active - run 'conda deactivate' first for clean native builds."
fi

export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
_confirm_install() {
  if [ ! -t 0 ]; then
    return 1
  fi
  local answer
  read -r -p "$1 [y/N] " answer || return 1
  [[ "$answer" == [yY] || "$answer" == [yY][eE][sS] ]]
}
if [ ! -s "$NVM_DIR/nvm.sh" ]; then
  echo "nvm was not found at $NVM_DIR/nvm.sh."
  if ! _confirm_install "Install nvm v0.40.3 from github.com/nvm-sh/nvm?"; then
    echo "ERROR: Install nvm (https://github.com/nvm-sh/nvm#installing-and-updating), then retry."
    exit 1
  fi
  if ! git clone --depth 1 --branch v0.40.3 https://github.com/nvm-sh/nvm.git "$NVM_DIR"; then
    echo "ERROR: Could not install nvm at $NVM_DIR. Install it manually and retry."
    exit 1
  fi
fi
. "$NVM_DIR/nvm.sh"
if ! nvm use; then
  echo "Node $(cat .nvmrc) is required by $VSCODE_DIR/.nvmrc but is not available."
  if ! _confirm_install "Install it with nvm now?"; then
    echo "ERROR: Run 'cd \"$VSCODE_DIR\" && nvm install' and retry."
    exit 1
  fi
  if ! nvm install || ! nvm use; then
    echo "ERROR: Node installation or selection failed. Run 'cd \"$VSCODE_DIR\" && nvm install' to troubleshoot."
    exit 1
  fi
fi

# The marker is written only after a complete install, so an interrupted or
# failed install (which can leave a usable-looking node_modules) is redone.
if [ ! -f "node_modules/.tars-install-complete" ]; then
  if [ "$(uname -s)" = "Darwin" ]; then
    # Native modules need Apple's libtool/ar; Anaconda and GNU binutils ship
    # incompatible ones that fail with "is not an object file".
    for tool in libtool ar ranlib; do
      if [ "$(command -v "$tool")" != "/usr/bin/$tool" ]; then
        echo "==> Using /usr/bin/$tool for native builds (found $(command -v "$tool") first on PATH)"
        export PATH="/usr/bin:$PATH"
        break
      fi
    done
  fi
  echo "==> Installing dependencies (using system Python for node-gyp)..."
  npm i --python=/usr/bin/python3
  touch node_modules/.tars-install-complete
fi

COMPILED_MARKER=".tars-compiled"
if [ ! -f "$COMPILED_MARKER" ] || [ "${1:-}" == "--recompile" ]; then
  echo "==> Compiling core (first run takes a few minutes)..."
  npm run compile
  touch "$COMPILED_MARKER"
else
  echo "==> Core already compiled (run with --recompile to force rebuild)."
fi

echo "==> Compiling tars-chat extension..."
npx tsc -p extensions/tars-chat/tsconfig.json

if [ -d "extensions/github" ] && [ ! -f "extensions/github/out/extension.js" ]; then
  echo "==> Compiling github extension..."
  (cd extensions/github && npm run compile 2>&1 | tail -3)
elif [ ! -d "extensions/github" ]; then
  echo "==> Skipping github extension compile (extensions/github not present in this checkout)."
fi

USER_SETTINGS_DIR="${TARS_USER_DATA_DIR:-$HOME/.tars-code}"
SETTINGS_FILE="$USER_SETTINGS_DIR/User/settings.json"
mkdir -p "$(dirname "$SETTINGS_FILE")"

if [ -f "$SETTINGS_FILE" ]; then
  EXISTING=$(cat "$SETTINGS_FILE")
else
  EXISTING="{}"
fi

UPDATED=$(echo "$EXISTING" | TARS_REMOTE_URL="$TARS_REMOTE_URL" TARS_API_KEY="${TARS_API_KEY:-}" python3 -c '
import json, os, sys
d = json.load(sys.stdin)
d["tars.serverUrl"] = os.environ["TARS_REMOTE_URL"]
d["tars.apiKey"] = os.environ["TARS_API_KEY"]
json.dump(d, sys.stdout, indent=2)
')
echo "$UPDATED" > "$SETTINGS_FILE"
echo "==> Injected tars.serverUrl and tars.apiKey into $SETTINGS_FILE (the editor moves the key to secure storage on startup)"

echo "==> Launching TARS Code (remote mode)..."
IDE_FLAGS=(--user-data-dir "$USER_SETTINGS_DIR")

if [ "${TARS_DISABLE_GPU:-}" == "1" ]; then
  IDE_FLAGS+=(--disable-gpu)
fi

exec ./scripts/code.sh "${IDE_FLAGS[@]}" "$@"
