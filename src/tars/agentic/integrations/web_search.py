from __future__ import annotations

import json
import logging
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

_log = logging.getLogger("tars.web_search")


def _timeout_seconds() -> int:
    raw = os.environ.get("TARS_WEB_TIMEOUT_SECONDS") or "30"
    return int(raw)


def _retry_max_attempts() -> int:
    raw = os.environ.get("TARS_WEB_RETRY_MAX_ATTEMPTS") or "3"
    return max(1, int(raw))


def _retry_base_sleep_seconds() -> float:
    raw = os.environ.get("TARS_WEB_RETRY_BASE_SLEEP_SECONDS") or "0.5"
    return max(0.0, float(raw))


class WebSearchError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


def _no_proxy_hosts() -> set[str]:
    raw = (os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "").strip()
    if not raw:
        return set()
    out: set[str] = set()
    for part in raw.split(","):
        p = part.strip().lower()
        if p:
            out.add(p)
    return out


def _should_bypass_proxy(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    no_proxy = _no_proxy_hosts()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    if host in no_proxy:
        return True
    for entry in no_proxy:
        if entry.startswith(".") and host.endswith(entry):
            return True
    return False


def _build_opener_for_url(url: str) -> urllib.request.OpenerDirector:
    if _should_bypass_proxy(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(urllib.request.ProxyHandler())


def _search(
    query: str,
    opener_factory: Callable[[str], urllib.request.OpenerDirector] | None = None,
) -> list[dict[str, str]]:
    _log.info("_search called, query=%s", query[:120])
    provider = (os.environ.get("TARS_WEB_SEARCH_PROVIDER") or "").strip().lower()

    endpoint = (os.environ.get("TARS_WEB_SEARCH_ENDPOINT") or "").strip()
    if provider == "searxng":
        if not endpoint:
            raise RuntimeError(
                "WebSearch (searxng) is not configured: missing TARS_WEB_SEARCH_ENDPOINT. "
                "Set it as a base URL (e.g. http://localhost:8080/) or a full template containing '{q}'."
            )
        else:
            parsed_base = urllib.parse.urlparse(endpoint)
            if parsed_base.scheme not in {"http", "https"}:
                raise RuntimeError(
                    "TARS_WEB_SEARCH_ENDPOINT must be an http(s) URL when TARS_WEB_SEARCH_PROVIDER=searxng. "
                    + f"Got: {endpoint!r}"
                )
            if not parsed_base.netloc:
                raise RuntimeError(
                    "TARS_WEB_SEARCH_ENDPOINT must include a host when TARS_WEB_SEARCH_PROVIDER=searxng. "
                    + f"Got: {endpoint!r}"
                )

            if "{q}" not in endpoint:
                base = endpoint.rstrip("/")
                endpoint = f"{base}/search?q={{q}}&format=json"
            else:
                parsed = urllib.parse.urlparse(endpoint)
                q = urllib.parse.parse_qs(parsed.query)
                if "format" not in q:
                    q["format"] = ["json"]
                    endpoint = urllib.parse.urlunparse(
                        (
                            parsed.scheme,
                            parsed.netloc,
                            parsed.path,
                            urllib.parse.urlencode(q, doseq=True),
                            parsed.fragment,
                            "",
                        )
                    )

    api_key = (os.environ.get("TARS_WEB_SEARCH_API_KEY") or "").strip()

    missing: list[str] = []
    if not endpoint:
        missing.append("TARS_WEB_SEARCH_ENDPOINT")
    if provider != "searxng" and not api_key:
        missing.append("TARS_WEB_SEARCH_API_KEY")

    if missing:
        provider_note = f" (TARS_WEB_SEARCH_PROVIDER={provider or '<unset>'})"
        raise RuntimeError(
            "WebSearch is not configured. Missing: "
            + ", ".join(missing)
            + provider_note
            + ". "
            + "Set TARS_WEB_SEARCH_PROVIDER=searxng to use local searxng (no API key), "
            + "or set TARS_WEB_SEARCH_ENDPOINT and (if required) TARS_WEB_SEARCH_API_KEY."
        )
    if provider != "searxng" and "{q}" not in endpoint:
        raise RuntimeError(
            "TARS_WEB_SEARCH_ENDPOINT must include a '{q}' placeholder (URL-escaped query). "
            + f"Got: {endpoint!r}"
        )
    url = endpoint.format(q=urllib.parse.quote_plus(query))
    _log.info("search url=%s provider=%s", url[:200], provider or "default")
    headers: dict[str, str] = {}
    headers["Accept"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    if "User-Agent" not in headers:
        headers["User-Agent"] = "TARS/1.0 (+https://example.invalid)"

    req = urllib.request.Request(url, headers=headers)

    attempts = _retry_max_attempts()
    base_sleep = _retry_base_sleep_seconds()
    last_http_error: urllib.error.HTTPError | None = None
    last_url_error: urllib.error.URLError | None = None

    build_opener = opener_factory or _build_opener_for_url
    for attempt in range(1, attempts + 1):
        opener = build_opener(url)
        try:
            with opener.open(req, timeout=_timeout_seconds()) as resp:
                status = getattr(resp, "status", None)
                content_type = resp.headers.get("Content-Type") or ""
                raw = resp.read().decode("utf-8")
                last_http_error = None
                last_url_error = None
                break
        except urllib.error.HTTPError as e:
            last_http_error = e
            code = getattr(e, "code", None)
            try:
                body = (e.read() or b"").decode("utf-8", errors="replace")
            except OSError as read_error:
                _log.warning("could not read web search error body: %s", read_error)
                body = ""

            if code == 403:
                body_preview = body[:500].strip()
                configured = (os.environ.get("TARS_WEB_SEARCH_ENDPOINT") or "").strip()
                msg = (
                    "Web search provider returned 403 Forbidden. "
                    + f"url={url!r} status={code!r} body_preview={body_preview!r}. "
                    + "For SearxNG: ensure settings.yml enables JSON output (formats must include 'json') "
                    "and that the configured endpoint is correct. "
                    + f"Configured TARS_WEB_SEARCH_ENDPOINT={configured!r}."
                )
                raise WebSearchError(msg, code=403) from e

            if code is not None:
                print(
                    "WebSearch.http_error "
                    + f"url={url!r} status={code!r} reason={getattr(e, 'reason', None)!r} "
                    + f"body_preview={body[:500].strip()!r}"
                )
            retryable = code in {429, 500, 502, 503, 504}
            if not retryable or attempt == attempts:
                raise WebSearchError(
                    "Search provider HTTP error. "
                    + f"status={code!r} reason={getattr(e, 'reason', None)!r} "
                    + f"url={url!r} body_preview={body[:500].strip()!r}",
                    code=code if isinstance(code, int) else None,
                ) from e
        except urllib.error.URLError as e:
            last_url_error = e
            if attempt == attempts:
                raise WebSearchError(f"Search provider connection error url={url!r} error={e}") from e

        sleep_for = base_sleep * (2 ** (attempt - 1))
        jitter = sleep_for * 0.25 * random.random()
        time.sleep(sleep_for + jitter)

    else:
        if last_http_error is not None:
            raise WebSearchError(
                "Search provider HTTP error.",
                code=getattr(last_http_error, "code", None),
            ) from last_http_error
        if last_url_error is not None:
            raise WebSearchError(f"Search provider connection error error={last_url_error}") from last_url_error
        raise WebSearchError("Search provider error")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        preview = raw[:500].strip()
        raise RuntimeError(
            "Search provider returned invalid JSON. "
            + f"status={status!r} content_type={content_type!r} "
            + f"url={url!r} preview={preview!r} error={e}"
        )

    results = data.get("results")
    if not isinstance(results, list):
        raise RuntimeError("Search provider response must include a 'results' list")

    out: list[dict[str, str]] = []
    for r in results[:5]:
        if not isinstance(r, dict):
            continue
        title = r.get("title")
        link = r.get("url") or r.get("link")
        snippet = r.get("snippet") or ""
        if isinstance(title, str) and isinstance(link, str):
            out.append({"title": title, "url": link, "snippet": str(snippet)})
    _log.info("_search returned %d results", len(out))
    return out


def format_search_results(query: str, results: list[dict[str, str]]) -> str:
    """Format raw results (titles, URLs, snippets) for the agent to reason over."""
    if not results:
        return f"No search results found for: {query}"
    lines: list[str] = [f"Search results for: {query}", ""]
    for i, r in enumerate(results, 1):
        title = (r.get("title") or "(no title)").strip()
        url = (r.get("url") or "").strip()
        snippet = (r.get("snippet") or "").strip()
        if url:
            lines.append(f"{i}. [{title}]({url})")
        else:
            lines.append(f"{i}. {title}")
        if snippet:
            lines.append(f"   {snippet}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
