#!/usr/bin/env bash
# Container entrypoint. Optionally copies a project `.tars` overlay into the
# managed repository before starting the given command:
#   TARS_PROJECT_DOT_TARS_SOURCE  directory holding the overlay (e.g. a mounted volume)
#   TARS_REPO_ROOT                repository checkout that receives it as `.tars/`
# The HTTP backend (uvicorn) refuses to start without TARS_API_KEY or
# TARS_USER_KEYS unless TARS_ALLOW_UNAUTHENTICATED=1.
set -euo pipefail

if [ "${1:-}" = "uvicorn" ] && [ -z "${TARS_API_KEY:-}" ] && [ -z "${TARS_USER_KEYS:-}" ] \
    && [ "${TARS_ALLOW_UNAUTHENTICATED:-}" != "1" ]; then
  echo "tars-cloud-entrypoint: set TARS_API_KEY or TARS_USER_KEYS (or TARS_ALLOW_UNAUTHENTICATED=1 for trusted local use); refusing to serve without authentication" >&2
  exit 64
fi

_dot_tars_bundle="${TARS_PROJECT_DOT_TARS_SOURCE:-}"
if [ -n "$_dot_tars_bundle" ]; then
  if [ -z "${TARS_REPO_ROOT:-}" ]; then
    echo "tars-cloud-entrypoint: TARS_PROJECT_DOT_TARS_SOURCE set but TARS_REPO_ROOT is empty; skipping sync" >&2
  elif [ ! -d "${TARS_REPO_ROOT%/}/.git" ]; then
    echo "tars-cloud-entrypoint: repo not initialized yet at ${TARS_REPO_ROOT%/}; sync will run in tars.slack.app after ensure_repo" >&2
  elif [ ! -d "$_dot_tars_bundle" ]; then
    echo "tars-cloud-entrypoint: configured TARS_PROJECT_DOT_TARS_SOURCE is not a directory: $_dot_tars_bundle" >&2
  else
    _target_dot_tars="${TARS_REPO_ROOT%/}/.tars"
    mkdir -p "$_target_dot_tars"
    cp -a "$_dot_tars_bundle"/. "$_target_dot_tars"/
    echo "tars-cloud-entrypoint: synced .tars overlay from $_dot_tars_bundle to $_target_dot_tars" >&2
  fi
fi

exec "$@"
