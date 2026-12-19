"""Single-use browser consent for the trusted single-user local Mac listener."""
from __future__ import annotations

import logging
import os
import time
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from starlette.responses import HTMLResponse

from tars.agentic.integrations.chrome_pairing_config import local_backend_url
from tars.chrome_native.protocol import NativeError, decode, encode
from tars.server.server_auth import allowed_hosts

_log = logging.getLogger(__name__)
_record: dict[str, object] | None = None
_HEADERS = {
    "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


def write_local_backend_record() -> None:
    """Called in lifespan, after identity resolution and with the bound listener."""
    global _record
    url = local_backend_url()
    if not url:
        return
    from tars.chrome_native.storage import consent_lock, private_directory, read_private, write_private

    value = {"version": 1, "url": url, "pid": os.getpid()}
    try:
        with private_directory(create=False) as (_, root), consent_lock(root):
            # Do not replace unsafe metadata from a previous owner.
            read_private(root, "backend.json")
            write_private(root, "backend.json", encode(value))
            _record = value
    except FileNotFoundError:
        # Native host installation is optional; startup must not create its directories.
        return
    except (OSError, NativeError):
        _log.warning("Chrome backend discovery unavailable: unsafe or inaccessible metadata.")


def remove_local_backend_record() -> None:
    global _record
    if _record is None:
        return
    from tars.chrome_native.storage import consent_lock, private_directory, read_private

    try:
        with private_directory(create=False) as (_, root), consent_lock(root):
            raw = read_private(root, "backend.json")
            if raw is not None and decode(raw) == _record:
                os.unlink("backend.json", dir_fd=root)
                os.fsync(root)
    except FileNotFoundError:
        return
    except (OSError, NativeError):
        _log.warning("Chrome backend discovery cleanup unavailable; record retained.")
    finally:
        _record = None


def _page(content: str, status: int = 200, *, referrer_policy: str = "no-referrer") -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'><title>TARS</title>"
        "<style>:root{color-scheme:light dark;font:16px/1.5 system-ui,sans-serif;"
        "background:#f9fafb;color:#182321}body{margin:0;min-height:100vh;display:grid;"
        "place-items:center}main{text-align:center;padding:32px;max-width:560px}"
        "h1{font-size:28px}p{color:#61716d}button{font:inherit;border:0;border-radius:12px;"
        "background:#087f6b;color:white;padding:12px 32px;cursor:pointer}"
        "small{display:block;margin-top:20px;color:#61716d}"
        "@media(prefers-color-scheme:dark){:root{background:#121817;color:#edf3f1}"
        "p,small{color:#9aaca6}button{background:#35c4aa;color:#10231e}}</style>"
        f"<main><strong>TARS</strong>{content}</main></html>",
        status_code=status, headers={**_HEADERS, "Referrer-Policy": referrer_policy},
    )


def _admitted(request: Request, *, is_post: bool) -> bool:
    try:
        host = urlsplit("//" + request.headers.get("host", "")).hostname
        site = request.headers.get("sec-fetch-site")
        if (not local_backend_url() or host not in allowed_hosts() or site == "cross-site"
                or request.headers.get("sec-fetch-dest") in {"iframe", "frame"}):
            return False
        origin = request.headers.get("origin")
        if origin is None or (is_post and origin == "null"):
            return not is_post or site == "same-origin"
        parsed = urlsplit(origin)
        return bool(parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                    and parsed.netloc == request.url.netloc
                    and not parsed.path and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


class _LoginAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's defined access-log tuple includes the URL with its query string.
        if isinstance(record.args, tuple) and len(record.args) == 5:
            path = record.args[2]
            if isinstance(path, str) and path.split("?", 1)[0] in {"/connect", "/connect/approve"}:
                record.args = (*record.args[:2], path.split("?", 1)[0], *record.args[3:])
        return True


def build_connect_router() -> APIRouter:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _LoginAccessFilter) for item in logger.filters):
        logger.addFilter(_LoginAccessFilter())
    router = APIRouter()

    @router.get("/connect", response_class=HTMLResponse)
    async def connect(request: Request):
        if not _admitted(request, is_post=False):
            return _page("<h1>Connection not allowed.</h1>", 403)
        from tars.chrome_native.browser_login import valid_login
        from tars.chrome_native.storage import consent_lock, private_directory

        state = request.query_params.get("state", "")
        try:
            if set(request.query_params) != {"state"} or len(request.query_params.getlist("state")) != 1:
                raise NativeError("Invalid login state.")
            with private_directory(create=False) as (_, root), consent_lock(root):
                value = valid_login(root, state)
            actions = "Auto-run actions" if value["autoActions"] else "Ask before actions"
            # State is strictly 64 lowercase hex characters, not arbitrary HTML.
            return _page(
                "<h1>Authorize TARS for Chrome?</h1>"
                f"<p>All HTTPS websites · {actions} · Sensitive fields stay blocked</p>"
                "<form method='POST' action='/connect/approve'>"
                f"<input type='hidden' name='state' value='{state}'>"
                "<button type='submit'>Authorize</button></form>"
                "<small>Cancel: close this tab without authorizing.</small>",
                referrer_policy="same-origin",
            )
        except (NativeError, OSError):
            return _page("<h1>Login expired or unavailable.</h1><p>Log in again from Chrome.</p>", 400)

    @router.post("/connect/approve", response_class=HTMLResponse)
    async def approve(request: Request):
        if not _admitted(request, is_post=True):
            return _page("<h1>Connection not allowed.</h1>", 403)
        from tars.chrome_native.browser_login import login_name, valid_login
        from tars.chrome_native.storage import consent_lock, private_directory, read_private, save_grant

        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
        if content_type != "application/x-www-form-urlencoded":
            return _page("<h1>Invalid login request.</h1>", 400)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 256:
                return _page("<h1>Invalid login request.</h1>", 400)
        try:
            fields = parse_qs(body.decode("ascii"), strict_parsing=True)
            if set(fields) != {"state"} or len(fields["state"]) != 1:
                raise NativeError("Invalid login state.")
            state = fields["state"][0]
            with private_directory(create=False) as (_, root), consent_lock(root):
                value = valid_login(root, state)
                if value["expiresAt"] <= time.time():
                    raise NativeError("Login expired.")
                os.unlink(login_name(state), dir_fd=root)
                os.fsync(root)
                # The host computed this identity from its authenticated extension caller
                # and device ID; only the hash is stored, and valid_login checks its exact shape.
                read_private(root, value["grantName"])
                save_grant(root, value["grantName"], value["scope"], value["autoActions"])
            return _page("<h1>Connected</h1><p>Connected — you can close this tab.</p>")
        except (NativeError, OSError, ValueError):
            return _page("<h1>Login expired or unavailable.</h1><p>Log in again from Chrome.</p>", 400)

    return router
