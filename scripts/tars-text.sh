#!/usr/bin/env bash
set -euo pipefail

CALLER_PWD="$PWD"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

_is_registered_project() {
  local name="$1"
  local reg="$HOME/.tars/projects.json"
  local py="$ROOT/.venv/bin/python"
  [[ -f "$reg" ]] || return 1
  if [[ ! -x "$py" ]]; then
    py="$(command -v python3 || true)"
  fi
  [[ -n "$py" ]] || return 1
  "$py" - "$reg" "$name" <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        data = json.load(fh)
except (OSError, ValueError):
    raise SystemExit(1)
raise SystemExit(0 if isinstance(data, dict) and sys.argv[2] in data else 1)
PY
}

_resolve_project_arg() {
  local val="$1"
  if [[ -z "$val" || "$val" == /* || "$val" == ~* ]]; then
    printf '%s' "$val"
  elif [[ "$val" == .* || "$val" == */* ]]; then
    printf '%s/%s' "$CALLER_PWD" "$val"
  elif [[ -d "$CALLER_PWD/$val" ]] && ! _is_registered_project "$val"; then
    printf '%s/%s' "$CALLER_PWD" "$val"
  else
    printf '%s' "$val"
  fi
}

ARGS=()
END_OPTS=0
while [[ $# -gt 0 ]]; do
  if [[ "$END_OPTS" -eq 1 ]]; then
    ARGS+=("$1")
    shift
    continue
  fi
  case "$1" in
    --)
      END_OPTS=1
      ARGS+=("$1")
      shift
      ;;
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
    -p?*)
      ARGS+=("-p$(_resolve_project_arg "${1#-p}")")
      shift
      ;;
    -m|--message|-s|--session|--mode|--model)
      ARGS+=("$1")
      if [[ $# -ge 2 ]]; then
        ARGS+=("$2")
        shift 2
      else
        shift
      fi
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
  ENV_EXPORTS="$(python - <<'PY'
import os, re, shlex, sys
from dotenv import dotenv_values

valid_key = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
for key, val in dotenv_values(".env").items():
    if val is None or not val:
        continue
    if not isinstance(key, str) or not valid_key.match(key):
        print(f"Skipping invalid .env key: {key!r}", file=sys.stderr)
        continue
    if key in os.environ:
        continue
    print(f"export {key}={shlex.quote(val)}")
PY
  )"
  eval "$ENV_EXPORTS"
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
