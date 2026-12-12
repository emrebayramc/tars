from __future__ import annotations

import base64
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

SUPPORTED_IMAGE_SIZES = ("1024x1024", "1536x1024", "1024x1536")
SUPPORTED_IMAGE_QUALITIES = ("low", "medium", "high")


def _env_first(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _configured_image_base_url() -> str:
    base = _env_first("AZURE_IMAGE_BASE_URL", "AZURE_OPENAI_BASE_URL", "OPENAI_BASE_URL")
    if not base:
        endpoint = _env_first("AZURE_IMAGE_ENDPOINT", "AZURE_OPENAI_ENDPOINT")
        if endpoint:
            base = endpoint.rstrip("/") + "/openai/v1/"
    return base


def _configured_image_api_key() -> str:
    return _env_first("AZURE_IMAGE_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_API_KEY")


def image_generation_configured() -> bool:
    return bool(_configured_image_base_url() and _configured_image_api_key())


def _image_base_url() -> str:
    base = _configured_image_base_url()
    if not base:
        raise RuntimeError(
            "Missing image-generation endpoint. Set AZURE_IMAGE_BASE_URL to "
            "https://<resource>.openai.azure.com/openai/v1/ or set AZURE_IMAGE_ENDPOINT."
        )
    return base.rstrip("/") + "/"


def _image_api_key() -> str:
    key = _configured_image_api_key()
    if not key:
        raise RuntimeError("Missing image-generation API key. Set AZURE_IMAGE_API_KEY.")
    return key


def _image_model() -> str:
    return _env_first("AZURE_IMAGE_DEPLOYMENT", "TARS_IMAGE_MODEL") or "gpt-image-2"


def _resolve_output_path(cwd: str, output_path: str | None) -> Path:
    workspace = Path(cwd).resolve()
    if output_path:
        requested = Path(output_path).expanduser()
        if requested.is_absolute():
            raise RuntimeError("GenerateImage output_path must be relative to the workspace.")
        out = (workspace / requested).resolve()
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = workspace / ".tars" / "generated-images" / f"gpt-image-{stamp}-{uuid.uuid4().hex}.png"
    if not out.suffix:
        out = out.with_suffix(".png")
    try:
        out.relative_to(workspace)
    except ValueError as exc:
        raise RuntimeError("GenerateImage output_path must stay within the workspace.") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _image_data(response: Any) -> str:
    data = getattr(response, "data", None)
    if data is None and isinstance(response, dict):
        data = response.get("data")
    if not data:
        raise RuntimeError("Image generation returned no image data.")
    image = data[0]
    encoded = getattr(image, "b64_json", None)
    if encoded is None and isinstance(image, dict):
        encoded = image.get("b64_json")
    if not isinstance(encoded, str) or not encoded:
        raise RuntimeError("Image generation did not return base64 image data.")
    return encoded


def generate_azure_image(
    *,
    prompt: str,
    cwd: str,
    output_path: str | None = None,
    size: str = "1024x1024",
    quality: str = "medium",
) -> str:
    if not prompt.strip():
        raise RuntimeError("GenerateImage requires a non-empty prompt.")
    if size not in SUPPORTED_IMAGE_SIZES:
        choices = ", ".join(SUPPORTED_IMAGE_SIZES)
        raise RuntimeError(f"Unsupported image size {size!r}. Choose one of: {choices}.")
    if quality not in SUPPORTED_IMAGE_QUALITIES:
        choices = ", ".join(SUPPORTED_IMAGE_QUALITIES)
        raise RuntimeError(f"Unsupported image quality {quality!r}. Choose one of: {choices}.")
    try:
        from openai import OpenAI
    except Exception as exc:  # pragma: no cover - import error shape depends on environment.
        raise RuntimeError("The OpenAI Python SDK is required for GenerateImage.") from exc

    response = OpenAI(api_key=_image_api_key(), base_url=_image_base_url()).images.generate(
        model=_image_model(),
        prompt=prompt.strip(),
        size=size,
        quality=quality,
    )
    try:
        content = base64.b64decode(_image_data(response), validate=True)
    except ValueError as exc:
        raise RuntimeError("Image generation returned invalid base64 image data.") from exc
    if not content:
        raise RuntimeError("Image generation returned an empty image.")

    out = _resolve_output_path(cwd, output_path)
    out.write_bytes(content)
    result = {
        "provider": "azure_openai",
        "model": _image_model(),
        "path": str(out),
        "bytes": len(content),
        "size": size,
        "quality": quality,
        "source": "server_workspace",
    }
    return json.dumps(result, indent=2, sort_keys=True)
