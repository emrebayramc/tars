#!/usr/bin/env bash
set -euo pipefail

if [ -z "${BASH_VERSION-}" ]; then
  exec /usr/bin/env bash "$0" "$@"
fi

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -f ".venv/bin/activate" ]]; then
  echo "Missing venv at $ROOT/.venv. Create it and install deps first." >&2
  exit 1
fi

source ".venv/bin/activate"

set -a
if [[ -f ".env" ]]; then
  source ".env"
fi
set +a

if ! python -c "import fastapi, uvicorn, multipart" >/dev/null 2>&1; then
  python -m pip install -e .
fi

if [[ -n "${OTEL_EXPORTER_OTLP_ENDPOINT:-}" ]]; then
  if ! python - <<'PY'
import os
import socket
import sys
from urllib.parse import urlparse

u = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or ""
parsed = urlparse(u)
host = parsed.hostname or ""
port = parsed.port or 4318
if host not in {"localhost", "127.0.0.1"}:
    raise SystemExit(0)
try:
    with socket.create_connection((host, port), timeout=0.2):
        pass
except OSError:
    sys.exit(1)
PY
  then
    export OTEL_EXPORTER_OTLP_ENDPOINT=""
  fi
fi

# A .env with only a remote server and no model cannot run a local one.
if [[ -n "${TARS_REMOTE_URL:-}" && -z "${TARS_AGENTIC_MODEL:-}" ]]; then
  echo "Using a remote TARS server. The first time, enter its address and access key in the app: $TARS_REMOTE_URL"
  LOCAL_BACKEND=false
else
  LOCAL_BACKEND=true
fi

HEALTH_URL="http://127.0.0.1:8787/api/health"
if $LOCAL_BACKEND && ! curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
  tars serve --host 127.0.0.1 --port 8787 &
  server=$!
  trap 'kill "$server" 2>/dev/null || true' EXIT
  until curl -fsS "$HEALTH_URL" >/dev/null 2>&1; do
    if ! kill -0 "$server" 2>/dev/null; then
      echo "tars serve stopped before it was ready." >&2
      exit 1
    fi
    sleep 0.5
  done
fi

cd tars-code
if [[ ! -d node_modules ]]; then
  npm ci
fi
npm start -- ${@:+"$@"}
