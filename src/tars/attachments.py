from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})

_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def is_image_mime(mime: str) -> bool:
    return mime.strip().lower().startswith("image/")


def attachment_summary(attachments: list[dict[str, Any]]) -> str:
    image_count = 0
    pdf_count = 0
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        mime = str(attachment.get("mime") or "").strip().lower()
        if mime.startswith("image/"):
            image_count += 1
        elif mime == "application/pdf":
            pdf_count += 1
    lines: list[str] = []
    if image_count:
        noun = "image attachment" if image_count == 1 else "image attachments"
        lines.append(f"- {image_count} {noun}")
    if pdf_count:
        noun = "PDF attachment" if pdf_count == 1 else "PDF attachments"
        lines.append(f"- {pdf_count} {noun}")
    if not lines:
        return ""
    return "Attachments:\n" + "\n".join(lines)


def attachment_message_text(message: dict[str, Any]) -> str:
    """What the user typed plus the names of the files they attached."""
    return " ".join([*filter(None, [message["user_text"]]), *(f"[{name}]" for name in message["attachment_names"])])


def images_from_text_paths(text: str) -> list[dict[str, str]]:
    images: list[dict[str, str]] = []
    for line in text.splitlines():
        line = line.strip().lstrip("- ").strip()
        path = Path(line)
        if path.suffix.lower() not in _IMAGE_EXTENSIONS or not path.is_file():
            continue
        mime = _MIME_BY_SUFFIX.get(path.suffix.lower(), "image/png")
        raw = path.read_bytes()
        data_url = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
        images.append({"data_url": data_url, "mime": mime})
    return images


def images_from_attachments(attachments: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    images: list[dict[str, str]] = []
    for attachment in attachments or []:
        if not isinstance(attachment, dict):
            continue
        mime = str(attachment.get("mime") or "").strip()
        if mime and not is_image_mime(mime):
            continue
        data_url = attachment.get("data_url") or ""
        if isinstance(data_url, str) and data_url.startswith("data:"):
            images.append({"data_url": data_url, "mime": mime or "image/png"})
            continue
        path_value = str(attachment.get("path") or "").strip()
        if not path_value:
            continue
        path = Path(path_value)
        if path.suffix.lower() not in _IMAGE_EXTENSIONS or not path.is_file():
            continue
        resolved_mime = mime or _MIME_BY_SUFFIX.get(path.suffix.lower(), "image/png")
        raw = path.read_bytes()
        encoded = base64.b64encode(raw).decode("ascii")
        images.append({"data_url": f"data:{resolved_mime};base64,{encoded}", "mime": resolved_mime})
    return images
