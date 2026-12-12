"""Resolve a protocol quote to its original source span, ignoring whitespace only."""
from __future__ import annotations

import re


def source_quote(text: str | None, quote: str | None) -> str | None:
    if not isinstance(text, str) or not isinstance(quote, str) or not quote.strip():
        return None
    match = re.search(r"\s+".join(re.escape(word) for word in quote.split()), text)
    return match.group() if match is not None else None
