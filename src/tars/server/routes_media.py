from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import Response

from tars.agentic.integrations.image_generation import generate_azure_image
from tars.agentic.integrations.narration_generation import generate_azure_narration
from tars.agentic.integrations.video_generation import generate_sora_video
from tars.server.server_context import ServerContext


def register_media_routes(app: FastAPI, ctx: ServerContext) -> None:

    @app.post("/api/media/image/generate")
    async def api_media_image_generate(
        prompt: str = Form(...),
        size: str = Form("1024x1024"),
        quality: str = Form("medium"),
    ) -> Response:
        with tempfile.TemporaryDirectory(prefix="tars-image-") as tmp:
            tmp_path = Path(tmp)
            out = tmp_path / "image.png"
            result_text = await asyncio.to_thread(
                generate_azure_image,
                prompt=prompt,
                cwd=str(tmp_path),
                output_path="image.png",
                size=size,
                quality=quality,
            )
            metadata = json.loads(result_text)
            content = await asyncio.to_thread(out.read_bytes)

        return Response(
            content=content,
            media_type="image/png",
            headers={"X-TARS-Image-Metadata": json.dumps(metadata, sort_keys=True)},
        )

    @app.post("/api/media/sora/generate")
    async def api_media_sora_generate(
        prompt: str = Form(...),
        size: str = Form("720x1280"),
        seconds: int = Form(4),
        file: UploadFile | None = File(default=None),
    ) -> Response:
        with tempfile.TemporaryDirectory(prefix="tars-sora-") as tmp:
            tmp_path = Path(tmp)
            reference_path = None
            if file is not None:
                suffix = Path(file.filename or "reference.bin").suffix or ".bin"
                reference = tmp_path / f"reference{suffix}"
                await asyncio.to_thread(reference.write_bytes, await file.read())
                reference_path = str(reference)

            out = tmp_path / "sora.mp4"
            result_text = await asyncio.to_thread(
                generate_sora_video,
                prompt=prompt,
                cwd=str(tmp_path),
                output_path=str(out),
                size=size,
                seconds=seconds,
                reference_path=reference_path,
            )
            metadata = json.loads(result_text)
            content = await asyncio.to_thread(out.read_bytes)

        return Response(
            content=content,
            media_type="video/mp4",
            headers={
                "X-TARS-Video-Metadata": json.dumps(metadata, sort_keys=True),
            },
        )

    async def _generate_narration_response(
        text: str = Form(...),
        voice: str = Form(""),
        speaker_profile_id: str = Form(""),
        rate: str = Form("-6%"),
    ) -> Response:
        with tempfile.TemporaryDirectory(prefix="tars-narration-") as tmp:
            tmp_path = Path(tmp)
            out = tmp_path / "narration.wav"
            result_text = await asyncio.to_thread(
                generate_azure_narration,
                text=text,
                cwd=str(tmp_path),
                output_path=str(out),
                voice=voice or None,
                speaker_profile_id=speaker_profile_id or None,
                rate=rate,
            )
            metadata = json.loads(result_text)
            content = await asyncio.to_thread(out.read_bytes)

        return Response(
            content=content,
            media_type="audio/wav",
            headers={
                "X-TARS-Audio-Metadata": json.dumps(metadata, sort_keys=True),
            },
        )

    app.post("/api/media/narration/generate")(_generate_narration_response)
    app.post("/api/media/speech/generate")(_generate_narration_response)
