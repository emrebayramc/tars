import datetime as dt
import logging
from pathlib import Path

import lancedb

from tars import model_provider

_log = logging.getLogger("tars.memory.vector")

_TABLE_NAME = "memories"
_EMBEDDING_DIM = 1536


def _db_path(working_dir: str) -> Path:
    return Path(working_dir) / ".tars_memory" / "vector_db"


def _embed(texts: list[str]) -> list[list[float]]:
    resp = model_provider.embedding(model=model_provider.embedding_model(), input=texts)
    return [item.embedding for item in resp.data]


class VectorMemory:
    def __init__(self, working_dir: str):
        db_dir = _db_path(working_dir)
        db_dir.parent.mkdir(parents=True, exist_ok=True)
        self._db = lancedb.connect(str(db_dir))
        self._ensure_table()

    def _ensure_table(self) -> None:
        if _TABLE_NAME in self._db.table_names():
            existing = self._db.open_table(_TABLE_NAME)
            vec_field = existing.schema.field("vector")
            existing_dim = vec_field.type.list_size if vec_field else 0
            if existing_dim != _EMBEDDING_DIM:
                _log.info(
                    "memory embedding dimension changed (%d → %d), rebuilding",
                    existing_dim, _EMBEDDING_DIM,
                )
                self._db.drop_table(_TABLE_NAME)
            else:
                self._table = existing
                return
        else:
            import pyarrow as pa
            schema = pa.schema([
                pa.field("text", pa.utf8()),
                pa.field("key", pa.utf8()),
                pa.field("source", pa.utf8()),
                pa.field("created_at", pa.utf8()),
                pa.field("vector", pa.list_(pa.float32(), _EMBEDDING_DIM)),
            ])
            self._table = self._db.create_table(_TABLE_NAME, schema=schema)

    def store(self, key: str, text: str, source: str = "") -> None:
        now = dt.datetime.now(dt.UTC).isoformat()
        embedding = _embed([text])[0]
        self._table.add([{
            "text": text,
            "key": key,
            "source": source,
            "created_at": now,
            "vector": embedding,
        }])
        _log.info("stored vector memory: key=%s, text_len=%d", key, len(text))

    def recall(self, query: str, limit: int = 10) -> list[dict]:
        if self._table.count_rows() == 0:
            return []
        embedding = _embed([query])[0]
        results = self._table.search(embedding).limit(limit).to_list()
        return [
            {
                "key": r["key"],
                "text": r["text"],
                "source": r["source"],
                "score": r.get("_distance", 0.0),
            }
            for r in results
        ]

    def forget(self, key: str) -> int:
        before = self._table.count_rows()
        self._table.delete(f"key = '{key}'")
        after = self._table.count_rows()
        removed = before - after
        _log.info("forgot %d memories with key=%s", removed, key)
        return removed

    def count(self) -> int:
        return self._table.count_rows()


def open_vector_memory(working_dir: str) -> VectorMemory:
    return VectorMemory(working_dir)
