import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tars import model_provider
from tars.codebase.chunker import chunk_file
from tars.codebase.file_discovery import discover_files as _discover_files

_log = logging.getLogger("tars.codebase.indexer")

_TABLE = "code_chunks"
_META_TABLE = "file_meta"
_INDEX_FILE_BATCH = 48
_BG_INDEX_INTERVAL = int(os.environ.get("TARS_INDEX_INTERVAL", "30"))


def _embedding_dim() -> int:
    configured = os.environ.get("TARS_EMBEDDING_DIM")
    if configured:
        return int(configured)
    return 3072 if "text-embedding-3-large" in model_provider.embedding_model() else 1536


def _embed_batch(texts: list[str]) -> list[list[float]]:
    resp = model_provider.embedding(model=model_provider.embedding_model(), input=texts)
    return [item.embedding for item in resp.data]


def _file_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def _db_path(project_dir: str) -> Path:
    return Path(project_dir) / ".tars" / "codebase_index"


class CodebaseIndex:
    """Local LanceDB index; requires the ``vector`` extra."""

    _lock = threading.Lock()

    def __init__(self, project_dir: str):
        import lancedb

        self._project_dir = project_dir
        db_dir = _db_path(project_dir)
        db_dir.mkdir(parents=True, exist_ok=True)
        self._db = lancedb.connect(str(db_dir))
        self._ensure_tables()
        self._last_indexed_at: float = 0.0
        self._indexing: bool = False
        self._bg_thread: threading.Thread | None = None
        self._bg_stop = threading.Event()

    def _ensure_tables(self) -> None:
        import pyarrow as pa

        embedding_dim = _embedding_dim()
        chunks_schema = pa.schema([
            pa.field("file_path", pa.utf8()),
            pa.field("chunk_name", pa.utf8()),
            pa.field("chunk_kind", pa.utf8()),
            pa.field("start_line", pa.int32()),
            pa.field("end_line", pa.int32()),
            pa.field("content", pa.utf8()),
            pa.field("file_hash", pa.utf8()),
            pa.field("vector", pa.list_(pa.float32(), embedding_dim)),
        ])
        meta_schema = pa.schema([
            pa.field("file_path", pa.utf8()),
            pa.field("file_hash", pa.utf8()),
            pa.field("mtime", pa.float64()),
            pa.field("file_size", pa.int64()),
        ])
        if _TABLE in self._db.table_names():
            existing = self._db.open_table(_TABLE)
            vec_field = existing.schema.field("vector")
            existing_dim = vec_field.type.list_size if vec_field else 0
            if existing_dim != embedding_dim:
                _log.info(
                    "embedding dimension changed (%d → %d), rebuilding index",
                    existing_dim, embedding_dim,
                )
                self._db.drop_table(_TABLE)
                self._chunks = self._db.create_table(_TABLE, schema=chunks_schema)
                if _META_TABLE in self._db.table_names():
                    self._db.drop_table(_META_TABLE)
            else:
                self._chunks = existing
        else:
            self._chunks = self._db.create_table(_TABLE, schema=chunks_schema)

        if _META_TABLE in self._db.table_names():
            existing = self._db.open_table(_META_TABLE)
            existing_names = {f.name for f in existing.schema}
            if "mtime" not in existing_names or "file_size" not in existing_names:
                _log.info("meta table schema outdated, rebuilding (triggers full reindex)")
                self._db.drop_table(_META_TABLE)
                self._meta = self._db.create_table(_META_TABLE, schema=meta_schema)
            else:
                self._meta = existing
        else:
            self._meta = self._db.create_table(_META_TABLE, schema=meta_schema)

    # ------------------------------------------------------------------
    # Indexed metadata helpers
    # ------------------------------------------------------------------

    def _indexed_meta(self) -> dict[str, tuple[str, float, int]]:
        """Return {rel_path: (file_hash, mtime, size)}."""
        if self._meta.count_rows() == 0:
            return {}
        rows = self._meta.to_pandas()
        return {
            row["file_path"]: (row["file_hash"], float(row["mtime"]), int(row["file_size"]))
            for _, row in rows.iterrows()
        }

    # ------------------------------------------------------------------
    # Synchronous index (called by background thread or manually)
    # ------------------------------------------------------------------

    def index(
        self, on_progress: Callable[[str], None] | None = None,
    ) -> dict[str, int]:
        with self._lock:
            self._indexing = True
            try:
                result = self._index_impl(on_progress)
                self._last_indexed_at = time.monotonic()
                return result
            finally:
                self._indexing = False

    def _index_impl(
        self, on_progress: Callable[[str], None] | None,
    ) -> dict[str, int]:
        files = _discover_files(self._project_dir)
        indexed = self._indexed_meta()
        current_files: set[str] = set()

        to_index: list[tuple[str, str, str, float, int]] = []
        for abs_path, rel_path, mtime, size in files:
            current_files.add(rel_path)
            prev = indexed.get(rel_path)

            # Fast path: mtime + size unchanged → skip entirely (no file read)
            if prev is not None and prev[1] == mtime and prev[2] == size:
                continue

            # mtime or size differs (or new file): read + hash to confirm
            try:
                content = Path(abs_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            h = _file_hash(content)
            if prev is not None and prev[0] == h:
                # Content identical despite mtime/size change (e.g. `touch`);
                # refresh metadata so next scan fast-paths this file.
                escaped = rel_path.replace("'", "''")
                self._meta.delete(f"file_path = '{escaped}'")
                self._meta.add([{
                    "file_path": rel_path, "file_hash": h,
                    "mtime": mtime, "file_size": size,
                }])
                continue
            to_index.append((abs_path, rel_path, h, mtime, size))

        deleted = set(indexed.keys()) - current_files

        stats = {
            "files_scanned": len(files),
            "files_indexed": len(to_index),
            "files_unchanged": len(files) - len(to_index),
            "files_deleted": len(deleted),
            "chunks_added": 0,
        }

        to_remove = {rel for _, rel, *_ in to_index} | deleted
        for rel in to_remove:
            escaped = rel.replace("'", "''")
            self._chunks.delete(f"file_path = '{escaped}'")
            self._meta.delete(f"file_path = '{escaped}'")

        if not to_index:
            _log.info("codebase index up to date: %d files", len(files))
            return stats

        total_chunks = 0
        n_files = len(to_index)
        for batch_start in range(0, n_files, _INDEX_FILE_BATCH):
            batch = to_index[batch_start : batch_start + _INDEX_FILE_BATCH]
            batch_end = min(batch_start + len(batch), n_files)
            if on_progress:
                on_progress(f"Indexing files {batch_start + 1}-{batch_end} of {n_files}...")

            all_chunks: list[tuple[Any, str]] = []
            for abs_path, rel_path, h, _mt, _sz in batch:
                try:
                    content = Path(abs_path).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for chunk in chunk_file(abs_path, rel_path, content):
                    all_chunks.append((chunk, h))

            if not all_chunks:
                meta_rows = [
                    {"file_path": rel, "file_hash": h, "mtime": mt, "file_size": sz}
                    for _, rel, h, mt, sz in batch
                ]
                self._meta.add(meta_rows)
                continue

            texts = [c.embedding_text for c, _ in all_chunks]
            embed_batch_size = 256
            all_vectors: list[list[float]] = []
            for i in range(0, len(texts), embed_batch_size):
                part = texts[i : i + embed_batch_size]
                all_vectors.extend(_embed_batch(part))
                if on_progress:
                    on_progress(
                        f"Embedding {min(i + len(part), len(texts))}/{len(texts)} chunks "
                        f"(files {batch_start + 1}-{batch_end} of {n_files})..."
                    )

            rows = []
            for (chunk, h), vec in zip(all_chunks, all_vectors):
                rows.append({
                    "file_path": chunk.file_path,
                    "chunk_name": chunk.name,
                    "chunk_kind": chunk.kind,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "content": chunk.content,
                    "file_hash": h,
                    "vector": vec,
                })
            self._chunks.add(rows)

            meta_rows = [
                {"file_path": rel, "file_hash": h, "mtime": mt, "file_size": sz}
                for _, rel, h, mt, sz in batch
            ]
            self._meta.add(meta_rows)
            total_chunks += len(rows)

        stats["chunks_added"] = total_chunks
        _log.info(
            "codebase indexed: %d files → %d chunks (%d unchanged, %d deleted)",
            stats["files_indexed"], stats["chunks_added"],
            stats["files_unchanged"], stats["files_deleted"],
        )
        return stats

    # ------------------------------------------------------------------
    # Background indexing daemon (Cursor-style)
    # ------------------------------------------------------------------

    def start_background(self, interval: int = _BG_INDEX_INTERVAL) -> None:
        """Start a daemon thread that re-indexes periodically."""
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return
        self._bg_stop.clear()
        self._bg_thread = threading.Thread(
            target=self._bg_loop, args=(interval,), daemon=True, name="tars-indexer",
        )
        self._bg_thread.start()
        _log.info("background indexer started (interval=%ds)", interval)

    def _bg_loop(self, interval: int) -> None:
        try:
            self.index()
        except Exception:
            _log.exception("background index (initial) failed")
        while not self._bg_stop.wait(timeout=interval):
            try:
                self.index()
            except Exception:
                _log.exception("background index failed")

    # ------------------------------------------------------------------
    # Status / properties
    # ------------------------------------------------------------------

    @property
    def is_indexing(self) -> bool:
        return self._indexing

    @property
    def last_indexed_at(self) -> float:
        """Monotonic timestamp of last completed index pass (0 if never)."""
        return self._last_indexed_at

    def status(self) -> dict[str, Any]:
        ago = (
            round(time.monotonic() - self._last_indexed_at, 1)
            if self._last_indexed_at > 0
            else None
        )
        return {
            "chunks": self.chunk_count(),
            "indexing": self._indexing,
            "last_indexed_secs_ago": ago,
        }

    # ------------------------------------------------------------------
    # Search (non-blocking — uses whatever index state exists now)
    # ------------------------------------------------------------------

    def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if self._chunks.count_rows() == 0:
            return []
        embedding = _embed_batch([query])[0]
        results = self._chunks.search(embedding).limit(limit).to_list()
        return [
            {
                "file_path": r["file_path"],
                "chunk_name": r["chunk_name"],
                "chunk_kind": r["chunk_kind"],
                "start_line": r["start_line"],
                "end_line": r["end_line"],
                "content": r["content"],
                "score": r.get("_distance", 0.0),
            }
            for r in results
        ]

    def chunk_count(self) -> int:
        return self._chunks.count_rows()


_instances: dict[str, CodebaseIndex] = {}
_instances_lock = threading.Lock()


def get_index(project_dir: str) -> CodebaseIndex:
    """Return (or create + start background indexing for) the project index."""
    with _instances_lock:
        if project_dir not in _instances:
            idx = CodebaseIndex(project_dir)
            idx.start_background()
            _instances[project_dir] = idx
        return _instances[project_dir]
