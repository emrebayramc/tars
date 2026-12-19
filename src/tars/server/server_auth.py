from __future__ import annotations

import os
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from tars.server.auth import presented_api_key
from tars.server.chrome_origins import installed_extension_origins

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _hostname(value: str) -> str | None:
    """Hostname of a Host header (`netloc`) or an Origin (`scheme://netloc`)."""
    return urlsplit(value if "//" in value else f"//{value}").hostname


def allowed_hosts() -> frozenset[str]:
    """Loopback names plus the operator's `TARS_ALLOWED_HOSTS` (comma-separated hostnames)."""
    configured = os.environ.get("TARS_ALLOWED_HOSTS") or ""
    extra = {name.strip().lower() for name in configured.split(",") if name.strip()}
    return _LOOPBACK_HOSTS | extra


def auth_middleware_class(auth_cfg):
    hosts = allowed_hosts()

    class AuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            if request.url.path in {"/connect", "/connect/approve"}:
                # These routes enforce stricter local/nonce/origin admission and HTML headers.
                return await call_next(request)
            origin = request.headers.get("origin")
            installed_extension = origin is not None and origin in installed_extension_origins()
            # Protect local unauthenticated servers and installed extension requests
            # without restricting API-key deployments to loopback/configured hosts.
            if (not auth_cfg.auth_required or installed_extension) and (
                _hostname(request.headers.get("host", "")) not in hosts
            ):
                return JSONResponse({"detail": "Host not allowed"}, status_code=403)
            # TARS clients are not browsers; refuse requests a browser sends on behalf of a page.
            if not installed_extension and (
                request.headers.get("sec-fetch-site") == "cross-site"
                or origin is not None and origin.startswith("chrome-extension://")
                or origin is not None and _hostname(origin) not in hosts
            ):
                return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
            if installed_extension and auth_cfg.auth_required:
                user_id = auth_cfg.resolve(presented_api_key(dict(request.headers)))
                if user_id is None:
                    return JSONResponse({"detail": "Invalid or missing API key"}, status_code=401)
                request.state.tars_user_id = user_id
                return await call_next(request)
            if request.url.path in {"/api/health", "/api/health/ready", "/api/metrics"}:
                request.state.tars_user_id = auth_cfg.default_user_id
                return await call_next(request)
            if not request.url.path.startswith("/api/"):
                request.state.tars_user_id = auth_cfg.default_user_id
                return await call_next(request)
            user_id = auth_cfg.resolve(presented_api_key(dict(request.headers)))
            if user_id is None:
                return JSONResponse({"detail": "Invalid or missing API key"}, status_code=401)
            request.state.tars_user_id = user_id
            return await call_next(request)

    return AuthMiddleware
