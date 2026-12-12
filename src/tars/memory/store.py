import datetime as dt
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

_log = logging.getLogger("tars.memory.store")


@dataclass(frozen=True)
class Fact:
    id: int
    key: str
    value: str
    source: str
    created_at: str
    updated_at: str
    pinned: bool


class EventStore:
    def __init__(self, path: Path):
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: dict) -> None:
        event.setdefault("ts", dt.datetime.now(dt.UTC).isoformat())
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def read_all(self) -> list[dict]:
        if not self._path.exists():
            return []
        lines = self._path.read_text(encoding="utf-8").splitlines()
        return [json.loads(ln) for ln in lines if ln.strip()]

    @property
    def path(self) -> Path:
        return self._path


class FactStore:
    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        pinned INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_facts_key ON facts(key);
    """

    def __init__(self, path: Path):
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._path), timeout=15.0)
        self._conn.execute("PRAGMA busy_timeout = 15000")
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        self._conn.executescript(self._SCHEMA)

    def upsert(self, key: str, value: str, source: str = "") -> Fact:
        now = dt.datetime.now(dt.UTC).isoformat()
        row = self._conn.execute(
            "SELECT id FROM facts WHERE key = ?", (key,)
        ).fetchone()
        if row:
            self._conn.execute(
                "UPDATE facts SET value = ?, source = ?, updated_at = ? WHERE id = ?",
                (value, source, now, row[0]),
            )
            self._conn.commit()
            return self.get(row[0])
        cursor = self._conn.execute(
            "INSERT INTO facts (key, value, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (key, value, source, now, now),
        )
        self._conn.commit()
        return self.get(cursor.lastrowid)

    def get(self, fact_id: int) -> Fact:
        row = self._conn.execute(
            "SELECT id, key, value, source, created_at, updated_at, pinned FROM facts WHERE id = ?",
            (fact_id,),
        ).fetchone()
        if not row:
            raise KeyError(f"Fact {fact_id} not found")
        return Fact(*row[:6], pinned=bool(row[6]))

    _LIKE_ESCAPE = str.maketrans({"%": "\\%", "_": "\\_", "\\": "\\\\"})

    def search(self, query: str, limit: int = 20) -> list[Fact]:
        escaped = query.translate(self._LIKE_ESCAPE)
        pattern = f"%{escaped}%"
        rows = self._conn.execute(
            "SELECT id, key, value, source, created_at, updated_at, pinned "
            "FROM facts WHERE key LIKE ? ESCAPE '\\' OR value LIKE ? ESCAPE '\\' "
            "ORDER BY pinned DESC, updated_at DESC, id ASC LIMIT ?",
            (pattern, pattern, limit),
        ).fetchall()
        return [Fact(*r[:6], pinned=bool(r[6])) for r in rows]

    def list_all(self, limit: int = 50) -> list[Fact]:
        rows = self._conn.execute(
            "SELECT id, key, value, source, created_at, updated_at, pinned "
            "FROM facts ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [Fact(*r[:6], pinned=bool(r[6])) for r in rows]

    def pin(self, fact_id: int) -> None:
        self._conn.execute("UPDATE facts SET pinned = 1 WHERE id = ?", (fact_id,))
        self._conn.commit()

    def unpin(self, fact_id: int) -> None:
        self._conn.execute("UPDATE facts SET pinned = 0 WHERE id = ?", (fact_id,))
        self._conn.commit()

    def delete(self, fact_id: int) -> None:
        self._conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
        self._conn.commit()

    def pinned(self) -> list[Fact]:
        rows = self._conn.execute(
            "SELECT id, key, value, source, created_at, updated_at, pinned "
            "FROM facts WHERE pinned = 1 ORDER BY updated_at DESC",
        ).fetchall()
        return [Fact(*r[:6], pinned=bool(r[6])) for r in rows]

    def close(self) -> None:
        self._conn.close()


def _project_memory_dir(working_dir: str) -> Path:
    return Path(working_dir) / ".tars_memory"


def open_event_store(working_dir: str) -> EventStore:
    return EventStore(_project_memory_dir(working_dir) / "events.jsonl")


def open_fact_store(working_dir: str) -> FactStore:
    return FactStore(_project_memory_dir(working_dir) / "facts.db")
