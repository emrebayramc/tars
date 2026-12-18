"""Embedding proxy used by the IDE-side codebase index.

The IDE owns the index.
The provider key stays on the server, so the IDE batches chunk text and
query text here to obtain vectors.
"""
from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tars import model_provider
from tars.codebase.indexer import _embed_batch
from tars.server.server_context import ServerContext

_log = logging.getLogger("tars.server.codebase")

_embed_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tars-embed")

_MAX_TEXTS_PER_REQUEST = 256
# text-embedding-3-large hard limit is 8192 tokens.
# Dense code / SQL tokenizes at 2-3 chars/token; 16 000 chars → ≤8 000 tokens
# even at 2 chars/token. The IDE side applies the same cap so oversized chunks
# are truncated before they ever hit the wire.
_MAX_TEXT_CHARS = 16_000


def register_codebase_routes(app: FastAPI, ctx: ServerContext) -> None:

    @app.post("/api/codebase/embed")
    async def api_codebase_embed(request: Request):
        try:
            payload: dict[str, Any] = await request.json()
        except ValueError:
            return JSONResponse({"error": "invalid json"}, status_code=400)

        texts = payload.get("texts")
        if not isinstance(texts, list) or not texts:
            return JSONResponse(
                {"error": "expected non-empty `texts` array"}, status_code=400,
            )
        if len(texts) > _MAX_TEXTS_PER_REQUEST:
            return JSONResponse(
                {
                    "error": (
                        f"too many texts ({len(texts)}); max "
                        f"{_MAX_TEXTS_PER_REQUEST} per request — batch on the IDE side"
                    ),
                },
                status_code=400,
            )

        cleaned: list[str] = []
        for t in texts:
            if not isinstance(t, str):
                return JSONResponse(
                    {"error": "all `texts` entries must be strings"}, status_code=400,
                )
            cleaned.append(t[:_MAX_TEXT_CHARS])

        try:
            model = model_provider.embedding_model()
        except model_provider.ModelConfigurationError as exc:
            _log.warning("embedding model configuration error: %s", exc)
            return JSONResponse({"error": "Embedding model is not configured"}, status_code=503)
        loop = asyncio.get_running_loop()
        vectors = await loop.run_in_executor(_embed_executor, _embed_batch, cleaned)
        return JSONResponse(
            {"embeddings": vectors, "model": model, "dim": len(vectors[0]) if vectors else 0},
        )
