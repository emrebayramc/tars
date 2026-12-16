#!/usr/bin/env bash
set -euo pipefail

CALLER_PWD="$PWD"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

_resolve_project_arg() {
  local val="$1"
  if [[ "$val" == /* || "$val" == ~* ]]; then
    printf '%s' "$val"
  elif [[ "$val" == .* || "$val" == */* || -d "$CALLER_PWD/$val" ]]; then
    printf '%s/%s' "$CALLER_PWD" "$val"
  else
    printf '%s' "$val"
  fi
}

ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -p|--project)
      ARGS+=("$1")
      if [[ $# -ge 2 ]]; then
        ARGS+=("$(_resolve_project_arg "$2")")
        shift 2
      else
        shift
      fi
      ;;
    --project=*)
      ARGS+=("--project=$(_resolve_project_arg "${1#--project=}")")
      shift
      ;;
    *)
      ARGS+=("$1")
      shift
      ;;
  esac
done

cd "$ROOT"

if [[ ! -f ".venv/bin/activate" ]]; then
  echo "Missing venv at $ROOT/.venv. Create it and install deps first." >&2
  exit 1
fi

source ".venv/bin/activate"

if [[ -f ".env" ]]; then
  eval "$(python - <<'PY'
import os, shlex
from dotenv import dotenv_values
for key, val in dotenv_values(".env").items():
    if val is None or not val:
        continue
    if os.environ.get(key):
        continue
    print(f"export {key}={shlex.quote(val)}")
PY
  )"
fi

SEARXNG_EXPORTS="$(python "$ROOT/scripts/searxng_startup.py" --root "$ROOT")"
eval "$SEARXNG_EXPORTS"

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

exec tars text ${ARGS[@]+"${ARGS[@]}"}
