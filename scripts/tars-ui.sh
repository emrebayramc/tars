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

exec "$ROOT/tars-code/run.sh" ${@:+"$@"}
