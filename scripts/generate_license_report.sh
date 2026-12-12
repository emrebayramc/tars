#!/usr/bin/env bash
# scripts/generate_license_report.sh
# Simple helper to generate license reports for Python and npm dependencies.
# Run this from a clean environment (fresh clone, virtualenv, and node_modules installed under tars-code/vscode by tars-code/prepare.sh and npm ci).

set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="$ROOT_DIR/license-report"
mkdir -p "$OUT_DIR"

echo "Generating Python license report..."
if command -v pip-licenses >/dev/null 2>&1; then
  pip-licenses --format=json --output-file="$OUT_DIR/pip_licenses.json"
else
  echo "pip-licenses not found. Install with: pip install pip-licenses"
fi

if [ -d "$ROOT_DIR/tars-code/vscode" ]; then
  echo "Generating npm license report for tars-code/vscode..."
  pushd "$ROOT_DIR/tars-code/vscode" >/dev/null
  if command -v license-checker >/dev/null 2>&1; then
    npm_report="$OUT_DIR/npm_license_report.json"
    tmp_npm_report="${npm_report}.tmp"
    rm -f "$npm_report" "$tmp_npm_report"
    license-checker --json >"$tmp_npm_report"
    test -s "$tmp_npm_report"
    python -m json.tool "$tmp_npm_report" >/dev/null
    mv "$tmp_npm_report" "$npm_report"
  else
    echo "license-checker (npm) not found. Install with: npm i -g license-checker"
  fi
  popd >/dev/null
else
  echo "No tars-code/vscode directory found; skipping npm license report."
fi

echo "License report generation complete. Reports are in: $OUT_DIR"
