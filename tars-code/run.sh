#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARS_ROOT="$(dirname "$SCRIPT_DIR")"
VSCODE_DIR="$SCRIPT_DIR/vscode"

# Source .env (same as tars-text.sh / tars-ui.sh) so TARS_REMOTE_URL etc. are available.
if [ -f "$TARS_ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$TARS_ROOT/.env"
  set +a
fi
export TARS_ROOT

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
FORCE_RECOMPILE=0
IDE_ARGS=()
for arg in "$@"; do
  if [ "$arg" == "--recompile" ]; then
    FORCE_RECOMPILE=1
  else
    IDE_ARGS+=("$arg")
  fi
done

_needs_core_compile() {
  if [ ! -f "$COMPILED_MARKER" ]; then
    return 0
  fi
  if [ "$FORCE_RECOMPILE" -eq 1 ]; then
    return 0
  fi
  if find src/vs/workbench src/vs/platform src/vs/code src/vs/server -type f -newer "$COMPILED_MARKER" | grep -q .; then
    return 0
  fi
  return 1
}

if _needs_core_compile; then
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

BACKEND_PORT="${TARS_SERVE_PORT:-8787}"
BACKEND_URL="http://127.0.0.1:${BACKEND_PORT}/api/health"
VENV_TARS="$TARS_ROOT/.venv/bin/tars"

# True if something accepts TCP connections on 127.0.0.1:PORT (macOS-friendly; no flaky lsof flags).
_port_busy() {
  if bash -c "echo >/dev/tcp/127.0.0.1/${BACKEND_PORT}" 2>/dev/null; then
    return 0
  fi
  return 1
}

# PIDs listening on this port. Clients connected to it are not included.
_pids_on_port() {
  if command -v lsof >/dev/null 2>&1; then
    # lsof exits 1 when nothing listens.
    lsof -nP -iTCP:"${BACKEND_PORT}" -sTCP:LISTEN -t 2>/dev/null || true
  fi
}

_stop_backend_on_port() {
  local pids
  pids="$(_pids_on_port)"
  if [ -z "$pids" ]; then
    return
  fi
  echo "==> Stopping the process listening on ${BACKEND_PORT}/tcp (pid $(echo $pids))..."
  local p
  for p in $pids; do
    kill "$p" 2>/dev/null || true
  done
  sleep 1
  for p in $(_pids_on_port); do
    kill -9 "$p" 2>/dev/null || true
  done
  local n=0
  while _port_busy; do
    sleep 1
    n=$((n + 1))
    if [ "$n" -ge 30 ]; then
      echo "ERROR: Port ${BACKEND_PORT} still in use after 30s. Try: lsof -nP -iTCP:${BACKEND_PORT}"
      exit 1
    fi
  done
}

if [ -n "${TARS_REMOTE_URL:-}" ]; then
  BACKEND_URL="${TARS_REMOTE_URL}/api/health"
  echo "==> Using remote TARS backend: ${TARS_REMOTE_URL}"
  echo "==> Checking remote backend health..."
  if ! curl -sf --max-time 5 "$BACKEND_URL" > /dev/null 2>&1; then
    echo "WARNING: Remote backend at ${TARS_REMOTE_URL} is not responding. Continuing anyway."
  else
    echo "==> Remote backend is healthy."
  fi
  cleanup() { true; }
  trap cleanup EXIT INT TERM HUP
else
  _stop_backend_on_port

  if [ ! -f "$VENV_TARS" ]; then
    echo "ERROR: tars binary not found at $VENV_TARS"
    exit 1
  fi
  BACKEND_LOG="$(mktemp "${TMPDIR:-/tmp}/tars-backend.XXXXXX")"
  echo "==> Starting TARS backend (log: $BACKEND_LOG)..."
  # exec makes $! the server itself, so cleanup stops the real process.
  (cd "$TARS_ROOT" && exec "$VENV_TARS" serve) > "$BACKEND_LOG" 2>&1 &
  BACKEND_PID=$!

  cleanup() {
    if [ -n "${BACKEND_PID:-}" ]; then
      echo "==> Stopping TARS backend (pid $BACKEND_PID)..."
      kill "$BACKEND_PID" 2>/dev/null || true
      wait "$BACKEND_PID" 2>/dev/null || true
    fi
  }
  trap cleanup EXIT INT TERM HUP
  HEALTH_WAIT_SEC="${TARS_HEALTH_WAIT_SEC:-90}"
  echo "==> Waiting for TARS backend to be healthy (up to ${HEALTH_WAIT_SEC}s)..."
  for i in $(seq 1 "$HEALTH_WAIT_SEC"); do
    if curl -sf --max-time 2 "$BACKEND_URL" > /dev/null 2>&1; then
      echo "==> Backend is healthy (${i}s)."
      break
    fi
    if [ "$i" -eq "$HEALTH_WAIT_SEC" ]; then
      echo "ERROR: Backend did not become healthy after ${HEALTH_WAIT_SEC}s. Last lines of $BACKEND_LOG:"
      tail -40 "$BACKEND_LOG"
      exit 1
    fi
    sleep 1
  done
fi

echo "==> Launching TARS Code..."
IDE_FLAGS=(
  --disable-extension vscode.json-language-features
  --disable-extension vscode.css-language-features
  --disable-extension vscode.html-language-features
)

if [ "${TARS_DISABLE_GPU:-}" == "1" ]; then
  IDE_FLAGS+=(--disable-gpu)
fi

if [ ${#IDE_ARGS[@]} -gt 0 ]; then
  IDE_FLAGS+=("${IDE_ARGS[@]}")
fi

./scripts/code.sh "${IDE_FLAGS[@]}"
