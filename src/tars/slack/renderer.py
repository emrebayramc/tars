from __future__ import annotations

import re

_MAX_SLACK_CHARS = 35000
_MAX_SLACK_PROGRESS_CHARS = 2800
_MENTION_RE = re.compile(r"<@[A-Z0-9]+>")


def strip_bot_mention(text: str, bot_user_id: str | None = None) -> str:
    cleaned = text or ""
    if bot_user_id:
        cleaned = cleaned.replace(f"<@{bot_user_id}>", "")
    cleaned = _MENTION_RE.sub("", cleaned)
    return cleaned.strip()


def split_slack_text(text: str, *, max_chars: int = _MAX_SLACK_CHARS) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    rest = text
    while rest:
        if len(rest) <= max_chars:
            chunks.append(rest)
            break
        split_at = rest.rfind("\n", 0, max_chars)
        if split_at < max_chars // 2:
            split_at = max_chars
        chunks.append(rest[:split_at].rstrip())
        rest = rest[split_at:].lstrip("\n")
    return chunks


def render_live_progress(
    lines: list[str],
    *,
    keep: int = 6,
    max_chars: int = _MAX_SLACK_PROGRESS_CHARS,
) -> str:
    cleaned = [line.strip() for line in lines if isinstance(line, str) and line.strip()]
    if not cleaned:
        return "TARS is working on it…"

    prefix = "TARS is working on it…\n\nRecent progress:\n"
    bullets = [f"- {line}" for line in cleaned[-keep:]]
    while len(prefix + "\n".join(bullets)) > max_chars and len(bullets) > 1:
        bullets.pop(0)

    text = prefix + "\n".join(bullets)
    if len(text) <= max_chars:
        return text

    available = max_chars - len(prefix) - len("- …")
    last_line = cleaned[-1]
    if available > 0:
        last_line = last_line[-available:]
    return f"{prefix}- …{last_line}"[:max_chars]


def summarize_progress(lines: list[str], *, keep: int = 6) -> str:
    cleaned = [line.strip() for line in lines if isinstance(line, str) and line.strip()]
    if not cleaned:
        return ""
    tail = cleaned[-keep:]
    return "\n".join(f"- {line}" for line in tail)
