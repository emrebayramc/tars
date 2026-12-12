"""Readable WebFetch output with the complete source retained for archival."""
from __future__ import annotations

import re
import urllib.request
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

from tars.agentic.integrations.github_fetch import github_request

MAX_RESPONSE_BYTES = 10_000_000


class HtmlTextExtractor(HTMLParser):
    _SKIP = {"head", "script", "style", "noscript", "svg", "nav", "footer", "aside"}
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
             "param", "source", "track", "wbr"}
    _BLOCK = {"p", "div", "section", "article", "main", "pre", "h1", "h2", "h3", "h4",
              "h5", "h6", "li", "tr", "br", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, bool, bool]] = []
        self.parts: list[str] = []
        self.main_parts: list[str] = []
        self.anchors: dict[str, tuple[int, int]] = {}
        self.headings: list[tuple[int, int]] = []

    def _append(self, text: str) -> None:
        self.parts.append(text)
        if self.stack and self.stack[-1][2]:
            self.main_parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        parent = self.stack[-1] if self.stack else ("", False, False, False)
        if not parent[1] and tag not in self._SKIP:
            level = int(tag[1]) if re.fullmatch(r"h[1-6]", tag) else 0
            attributes = dict(attrs)
            anchor = attributes.get("id") or attributes.get("name")
            if anchor:
                self.anchors.setdefault(anchor, (len(self.parts), level))
            if level:
                self.headings.append((len(self.parts), level))
        if tag not in self._VOID:
            parent = self.stack[-1] if self.stack else ("", False, False, False)
            self.stack.append((tag, parent[1] or tag in self._SKIP,
                               parent[2] or tag in {"main", "article"}
                               or dict(attrs).get("role") == "main",
                               parent[3] or tag == "pre"))
        if tag in self._BLOCK:
            self._append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break
        if tag in self._BLOCK:
            self._append("\n")

    def handle_data(self, data: str) -> None:
        frame = self.stack[-1] if self.stack else ("", False, False, False)
        if not frame[1]:
            self._append(data if frame[3] else re.sub(r"\s+", " ", data))

    def fragment_text(self, fragment: str) -> str:
        anchor = self.anchors.get(fragment)
        if anchor is None:
            return ""
        start, level = anchor
        end = next((index for index, heading_level in self.headings
                    if index > start and level and heading_level <= level), len(self.parts))
        return "".join(self.parts[start:end]).strip()

    def text(self) -> str:
        text = "".join(self.main_parts).strip() or "".join(self.parts).strip()
        return re.sub(r"\n{3,}", "\n\n", text)


def format_web_response(raw: str, content_type: str, url: str = "") -> str:
    if "html" not in content_type.lower() and not re.match(
        r"\s*(?:<!doctype html|<html\b)", raw, re.IGNORECASE,
    ):
        return raw or "(empty response)"
    extractor = HtmlTextExtractor()
    extractor.feed(raw)
    extractor.close()
    text = extractor.text() or "(page returned no readable text)"
    fragment = unquote(urlsplit(url).fragment)
    section = extractor.fragment_text(fragment) if fragment else ""
    priority = (f"Requested section #{fragment}:\n{section}\n\n"
                if section else "")
    return (priority + f"Readable HTML text (main/article preferred; navigation omitted):\n{text}"
            f"\n\n--- Complete HTML source (not truncated) ---\n{raw}")


class _SameHostAuthorizationRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but keep credentials on the https host they were sent to."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            source, target = urlsplit(req.full_url), urlsplit(redirected.full_url)
            if target.scheme != "https" or target.hostname != source.hostname:
                redirected.remove_header("Authorization")
        return redirected


_OPENER = urllib.request.build_opener(_SameHostAuthorizationRedirect)


def fetch_url(url: str) -> str:
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("WebFetch accepts only http and https URLs")
    final_url, headers = github_request(url)
    req = urllib.request.Request(final_url, headers=headers)
    with _OPENER.open(req, timeout=30) as resp:
        body = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            return (f"ERROR: WebFetch exceeded {MAX_RESPONSE_BYTES} bytes; "
                    "no complete response is available.")
        raw = body.decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
        return format_web_response(raw, resp.headers.get("Content-Type") or "", url)
