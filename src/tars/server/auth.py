"""Request -> user_id resolution for the HTTP backend.

TARS historically shipped with a single shared `TARS_API_KEY`. That made every
request to the cloud backend look like one logical user, which meant the
session store could not scope visibility per person. This module adds a thin
user-identity layer that mirrors Cursor's behavior: one cursor.sh account per
user, sessions strictly scoped to (user, workspace).

Configuration precedence:

1. `TARS_USER_KEYS` env is a JSON object mapping `user_id` to API key.
   Example: `{"alice":"key-abc","bob":"key-xyz"}`. Each request that presents
   a matching key resolves to that user_id. Unknown keys -> 401.
2. Legacy fallback: if `TARS_USER_KEYS` is unset but `TARS_API_KEY` is set,
   that single key maps to the user_id named by `TARS_DEFAULT_USER_ID`
   (default `"default"`). Pre-existing sessions without `user_id` migrate to
   the same default on load, so the legacy single-key deployment keeps
   working with zero migration.
3. If neither env is set (local CLI / unit tests), no auth is required and
   every request resolves to `TARS_DEFAULT_USER_ID` -> `"local"`.

Server-wide changes (settings, shared user rules) are admin-only. Without
`TARS_USER_KEYS` the single caller is the operator; with it, only the user ids
listed in `TARS_ADMIN_USERS` (comma-separated) are admins.

The middleware lives in `server.py`; this module exposes the pure helpers.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from dataclasses import dataclass

_log = logging.getLogger("tars.server.auth")

LOCAL_USER_ID = "local"
DEFAULT_LEGACY_USER_ID = "default"


@dataclass(frozen=True)
class AuthConfig:
    user_keys: dict[str, str]
    legacy_key: str | None
    default_user_id: str
    admin_users: frozenset[str] = frozenset()

    @property
    def auth_required(self) -> bool:
        return bool(self.user_keys) or bool(self.legacy_key)

    def is_admin(self, user_id: str) -> bool:
        return not self.user_keys or user_id in self.admin_users

    def resolve(self, presented_key: str) -> str | None:
        if self.user_keys:
            for user_id, expected in self.user_keys.items():
                if _same_key(presented_key, expected):
                    return user_id
            if self.legacy_key and _same_key(presented_key, self.legacy_key):
                return self.default_user_id
            return None
        if self.legacy_key:
            return self.default_user_id if _same_key(presented_key, self.legacy_key) else None
        return self.default_user_id


def _same_key(presented: str, expected: str) -> bool:
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def _parse_user_keys(raw: str) -> dict[str, str]:
    text = (raw or "").strip()
    if not text:
        return {}
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise RuntimeError("TARS_USER_KEYS must decode to a JSON object {user_id: api_key}")
    result: dict[str, str] = {}
    for user_id, api_key in parsed.items():
        if not isinstance(user_id, str) or not user_id.strip():
            raise RuntimeError("TARS_USER_KEYS contains an empty or non-string user_id")
        if not isinstance(api_key, str) or not api_key.strip():
            raise RuntimeError(f"TARS_USER_KEYS user {user_id!r} has empty or non-string api_key")
        result[user_id.strip()] = api_key.strip()
    return result


def load_auth_config() -> AuthConfig:
    user_keys = _parse_user_keys(os.environ.get("TARS_USER_KEYS", ""))
    legacy_key = (os.environ.get("TARS_API_KEY") or "").strip() or None
    default_user_id = (os.environ.get("TARS_DEFAULT_USER_ID") or "").strip()
    if not default_user_id:
        default_user_id = DEFAULT_LEGACY_USER_ID if legacy_key or user_keys else LOCAL_USER_ID
    admin_users = frozenset(
        name.strip() for name in (os.environ.get("TARS_ADMIN_USERS") or "").split(",")
        if name.strip()
    )
    cfg = AuthConfig(
        user_keys=user_keys, legacy_key=legacy_key, default_user_id=default_user_id,
        admin_users=admin_users,
    )
    if cfg.user_keys:
        _log.info("auth: TARS_USER_KEYS configured with %d user(s); default_user_id=%s",
                  len(cfg.user_keys), cfg.default_user_id)
    elif cfg.legacy_key:
        _log.info("auth: legacy single TARS_API_KEY; default_user_id=%s", cfg.default_user_id)
    else:
        _log.info("auth: no auth configured; resolving every request to user_id=%s", cfg.default_user_id)
    return cfg


def presented_api_key(headers: dict) -> str:
    auth = headers.get("authorization") or headers.get("Authorization") or ""
    if isinstance(auth, str) and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    key = headers.get("x-api-key") or headers.get("X-API-Key") or ""
    return key.strip() if isinstance(key, str) else ""
