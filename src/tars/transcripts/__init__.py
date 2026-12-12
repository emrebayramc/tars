"""On-disk transcript log for `<agent_transcripts>`.

User and assistant messages are queued for append to
``<TRANSCRIPTS_DIR>/<session_id>.jsonl`` as JSON events, one per line.
Lets future TARS turns (in this or any later
session) `bash`/`grep` the folder to recall what was said before, and lets the
chat UI render `[title](session_id)` citations as clickable links.

Storage layout
--------------
- Directory: ``$TARS_TRANSCRIPTS_DIR`` if set, else ``~/.tars/transcripts``.
- Active and previous segments: ``<session_id>.jsonl`` and
  ``<session_id>.previous.jsonl``, up to 4 MiB per new segment.
- Read-only legacy directory: ``$TARS_LEGACY_TRANSCRIPTS_DIR`` if set,
  otherwise ``~/.tars/transcripts`` when different from the write directory.
- Event shape: ``{"ts": "<ISO-8601>", "role": "<user|assistant|system>",
                  "content": "<str>", "turn_id": <int|None>, "tag": "<str|None>",
                  "extras": {...}}``.

Retention
---------
- File count cap: ``TARS_TRANSCRIPT_MAX_FILES`` (default 200).
- Age cap: ``TARS_TRANSCRIPT_MAX_AGE_DAYS`` (default 30).
- Directory byte budget: ``TARS_TRANSCRIPT_MAX_BYTES`` (default 128 MiB).
- The background writer prunes the oldest files (by mtime) to make room
  before appending. It skips the event if it cannot stay within the budget.

Failure mode
------------
Disk errors must NEVER crash a live turn — losing a transcript line is bad,
but losing the user's response would be worse. ``OSError`` (disk full,
permission denied, ENOSPC, etc.) is logged at ERROR level and the turn
continues. Events are also skipped with a warning if the bounded write
backlog fills. Programming errors are surfaced rather than ignored.
"""

from __future__ import annotations

from tars.transcripts.retention import enforce_retention
from tars.transcripts.writer import (
    TRANSCRIPTS_DIR,
    append_event,
    open_transcript_segments,
    record_assistant,
    record_user,
    transcript_path_for,
)

__all__ = [
    "TRANSCRIPTS_DIR",
    "append_event",
    "enforce_retention",
    "open_transcript_segments",
    "record_assistant",
    "record_user",
    "transcript_path_for",
]
