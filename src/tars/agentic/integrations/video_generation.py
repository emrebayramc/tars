from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

TERMINAL_VIDEO_STATUSES = frozenset({"completed", "failed", "cancelled"})
SUPPORTED_SORA_SECONDS = (4, 8, 12)


def _env_first(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _configured_sora_base_url() -> str:
    base = _env_first("AZURE_SORA_BASE_URL", "OPENAI_BASE_URL")
    if not base:
        endpoint = _env_first("AZURE_SORA_ENDPOINT", "AZURE_OPENAI_ENDPOINT")
        if endpoint:
            base = endpoint.rstrip("/") + "/openai/v1/"
    return base


def _configured_sora_api_key() -> str:
    return _env_first("AZURE_SORA_API_KEY", "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY")


def video_generation_configured() -> bool:
    return bool(_configured_sora_base_url() and _configured_sora_api_key())


def _sora_base_url() -> str:
    base = _configured_sora_base_url()
    if not base:
        raise RuntimeError(
            "Missing Sora base URL. Set AZURE_SORA_BASE_URL to "
            "https://<resource>.openai.azure.com/openai/v1/ or the equivalent "
            "Azure AI Services endpoint."
        )
    return base.rstrip("/") + "/"


def _sora_api_key() -> str:
    key = _configured_sora_api_key()
    if not key:
        raise RuntimeError("Missing Sora API key. Set AZURE_SORA_API_KEY.")
    return key


def _sora_model() -> str:
    return _env_first("AZURE_SORA_DEPLOYMENT", "TARS_VIDEO_MODEL") or "sora-2"


def _resolve_output_path(cwd: str, output_path: str | None, video_id: str | None = None) -> Path:
    if output_path:
        out = Path(output_path).expanduser()
        if not out.is_absolute():
            out = Path(cwd) / out
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        suffix = video_id or stamp
        out = Path(cwd) / ".tars" / "generated-videos" / f"sora-{suffix}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _as_dict(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if isinstance(obj, dict):
        return obj
    data: dict[str, Any] = {}
    for name in ("id", "status", "progress", "model", "seconds", "size", "error"):
        if hasattr(obj, name):
            data[name] = getattr(obj, name)
    return data


def _normalize_sora_seconds(seconds: int) -> tuple[int, int | None]:
    requested = int(seconds)
    if requested in SUPPORTED_SORA_SECONDS:
        return requested, None
    for supported in SUPPORTED_SORA_SECONDS:
        if requested <= supported:
            return supported, requested
    return SUPPORTED_SORA_SECONDS[-1], requested


def generate_sora_video(
    *,
    prompt: str,
    cwd: str,
    output_path: str | None = None,
    size: str = "720x1280",
    seconds: int = 4,
    reference_path: str | None = None,
    poll_interval_seconds: int = 20,
    poll_timeout_seconds: int = 900,
) -> str:
    if not prompt.strip():
        raise RuntimeError("GenerateVideo requires a non-empty prompt.")

    normalized_seconds, requested_seconds = _normalize_sora_seconds(seconds)

    try:
        from openai import OpenAI
    except Exception as exc:  # pragma: no cover - import error shape depends on environment.
        raise RuntimeError("The OpenAI Python SDK is required for GenerateVideo.") from exc

    client = OpenAI(api_key=_sora_api_key(), base_url=_sora_base_url())
    if not hasattr(client, "videos"):
        raise RuntimeError(
            "The installed OpenAI SDK does not expose client.videos. "
            "Upgrade with `pip install openai --upgrade`."
        )

    create_kwargs: dict[str, Any] = {
        "model": _sora_model(),
        "prompt": prompt.strip(),
        "size": size,
        "seconds": str(normalized_seconds),
    }

    reference_file = None
    try:
        if reference_path:
            ref = Path(reference_path).expanduser()
            if not ref.is_absolute():
                ref = Path(cwd) / ref
            if not ref.is_file():
                raise RuntimeError(f"Reference file not found: {ref}")
            reference_file = ref.open("rb")
            create_kwargs["input_reference"] = reference_file

        video = client.videos.create(**create_kwargs)
    finally:
        if reference_file is not None:
            reference_file.close()

    video_id = getattr(video, "id", None)
    if not video_id:
        raise RuntimeError(f"Sora did not return a video id: {_as_dict(video)}")

    deadline = time.monotonic() + max(1, int(poll_timeout_seconds))
    poll = max(1, int(poll_interval_seconds))
    while getattr(video, "status", "") not in TERMINAL_VIDEO_STATUSES:
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Sora video {video_id} did not finish within {poll_timeout_seconds}s; "
                f"last status={getattr(video, 'status', None)!r}, "
                f"progress={getattr(video, 'progress', None)!r}."
            )
        time.sleep(min(poll, max(0.0, deadline - time.monotonic())))
        video = client.videos.retrieve(video_id)

    if getattr(video, "status", "") != "completed":
        raise RuntimeError(f"Sora video {video_id} ended with {_as_dict(video)}")

    out = _resolve_output_path(cwd, output_path, str(video_id))
    content = client.videos.download_content(video_id, variant="video")
    content.write_to_file(str(out))

    result = {
        "provider": "azure_sora",
        "model": _sora_model(),
        "video_id": video_id,
        "status": getattr(video, "status", "completed"),
        "progress": getattr(video, "progress", None),
        "size": getattr(video, "size", size),
        "seconds": getattr(video, "seconds", normalized_seconds),
        "requested_seconds": requested_seconds,
        "path": str(out),
        "bytes": out.stat().st_size if out.exists() else None,
        "reference_path": reference_path or "",
    }
    return json.dumps(result, indent=2, sort_keys=True)
