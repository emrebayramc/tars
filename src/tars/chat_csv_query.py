"""Bounded, read-only analysis over one session-owned CSV."""

from __future__ import annotations

import csv
import json
import math
import sqlite3
from contextlib import closing
from itertools import chain
from time import monotonic
from typing import Any

from tars.chat_text import MAX_TEXT_BYTES, attachment_path, text_encoding

_MAX_COLUMNS = 256
_MAX_SQL_LENGTH = 8000
_MAX_RESULT_CHARS = 22000
_MAX_RESULT_ROWS = 100
_SAFE_FUNCTIONS = {
    "abs", "avg", "coalesce", "count", "date", "glob", "ifnull", "instr", "length",
    "like", "lower", "ltrim", "max", "min", "nullif", "replace", "round", "rtrim",
    "strftime", "substr", "sum", "total", "trim", "typeof", "upper",
}

QUERY_CHAT_ATTACHMENT_DEFINITION = {
    "type": "function",
    "function": {
        "name": "QueryChatAttachment",
        "description": (
            "Analyze a CSV in this chat without loading the file into model context. "
            "Omit sql to get the row count and the c1, c2, ... column mapping. "
            "Otherwise run one read-only SQLite SELECT on the attachment table. "
            "Cells are text; CAST explicitly for arithmetic. Results are bounded."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "attachment_id": {"type": "string"},
                "sql": {"type": "string", "description": "One SQLite SELECT statement, or omit to inspect."},
                "has_header": {"type": "boolean", "description": "First row contains column names; defaults to true."},
                "delimiter": {"type": "string", "enum": [",", ";", "\t"], "description": "Defaults to comma."},
            },
            "required": ["attachment_id"],
        },
    },
}


def _query_authorizer(action, first, second, database, _origin):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and database == "main" and first == "attachment":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second in _SAFE_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _json_value(value):
    if isinstance(value, bytes):
        return {"blob_bytes": len(value)}
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _column_label(text: str) -> str:
    return "".join(char if char.isprintable() else " " for char in text[:32])


def _query_result(cursor: sqlite3.Cursor) -> str:
    columns = [_column_label(column[0]) for column in cursor.description]
    remaining = _MAX_RESULT_CHARS - len(json.dumps(columns, ensure_ascii=False))
    rows, truncated = [], False
    for row in cursor:
        values = [_json_value(value) for value in row]
        remaining -= len(json.dumps(values, ensure_ascii=False)) + 2
        if remaining < 0 or len(rows) == _MAX_RESULT_ROWS:
            truncated = True
            break
        rows.append(values)
    return json.dumps({"columns": columns, "rows": rows, "truncated": truncated}, ensure_ascii=False)


def query_chat_attachment(args: dict[str, Any], state: dict[str, Any] | None) -> str:
    path = attachment_path(args.get("attachment_id"), state, csv_only=True)
    if path is None:
        return "ERROR: Unknown CSV attachment in this chat."
    sql = args.get("sql")
    has_header = args.get("has_header", True)
    delimiter = args.get("delimiter", ",")
    if sql is not None and (not isinstance(sql, str) or not sql.strip() or len(sql) > _MAX_SQL_LENGTH):
        return "ERROR: Provide one non-empty SELECT of at most 8,000 characters."
    if type(has_header) is not bool or delimiter not in (",", ";", "\t"):
        return "ERROR: Invalid CSV header or delimiter option."

    deadline = monotonic() + 8
    try:
        with path.open("rb") as raw:
            encoding = text_encoding(raw.read(3))
        with path.open(encoding=encoding, newline="") as source, closing(sqlite3.connect(":memory:")) as db:
            reader = csv.reader(source, delimiter=delimiter, strict=True)

            def nonempty_records():
                for record in reader:
                    if monotonic() > deadline:
                        raise ValueError("CSV read time limit reached.")
                    if record:
                        yield record

            records = nonempty_records()
            first = next(records, None)
            if not first:
                return json.dumps({"columns": {}, "row_count": 0})
            width = len(first)
            if width > _MAX_COLUMNS:
                return "ERROR: CSV queries support at most 256 columns."
            names = [f"c{index}" for index in range(1, width + 1)]
            headers = first if has_header else names
            remaining_records = records if has_header else chain((first,), records)

            def rows():
                for record in remaining_records:
                    if len(record) > width:
                        raise ValueError(f"CSV record near line {reader.line_num} has more than {width} cells.")
                    yield [*record, *([None] * (width - len(record)))]

            if sql is None:
                return json.dumps({
                    "columns": dict(zip(names, map(_column_label, headers), strict=True)),
                    "row_count": sum(1 for _ in rows()),
                }, ensure_ascii=False)
            db.execute("PRAGMA page_size = 4096")
            db.execute("PRAGMA max_page_count = 16384")
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, _MAX_COLUMNS)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_TEXT_BYTES)
            db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
            db.execute(f"CREATE TABLE attachment ({', '.join(name + ' TEXT' for name in names)})")
            db.executemany(f"INSERT INTO attachment VALUES ({', '.join('?' for _ in names)})", rows())
            db.commit()
            db.execute("PRAGMA query_only = ON")
            db.set_authorizer(_query_authorizer)
            return _query_result(db.execute(sql))
    except FileNotFoundError:
        return "ERROR: This CSV attachment is no longer available on the server."
    except (sqlite3.Error, csv.Error, ValueError) as exc:
        return f"ERROR: CSV analysis failed: {exc}"
