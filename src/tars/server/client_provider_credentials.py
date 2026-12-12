"""Client-owned provider credentials for an authenticated request."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request


def qwen_connection(request: Request) -> dict[str, str] | None:
    key = (request.headers.get("x-tars-qwen-api-key") or "").strip()
    base = (request.headers.get("x-tars-qwen-api-base") or "").strip()
    if not key and not base:
        return None
    if not key or not base:
        raise ValueError("Both QwenCloud API key and base URL are required")
    parsed = urlsplit(base)
    hostname = (parsed.hostname or "").lower()
    allowed_host = (
        hostname == "token-plan.maas.qwencloudapi.com"
        or hostname == "dashscope.aliyuncs.com"
        or hostname.endswith(".dashscope.aliyuncs.com")
    )
    if (
        parsed.scheme != "https"
        or not allowed_host
        or parsed.port not in (None, 443)
        or parsed.username or parsed.password or parsed.query or parsed.fragment
    ):
        raise ValueError("QwenCloud base URL must be an HTTPS QwenCloud or DashScope endpoint")
    return {
        "api_key": key,
        "api_base": base,
        "client_model_resume": request.headers.get("x-tars-client-model-resume") or "",
    }
