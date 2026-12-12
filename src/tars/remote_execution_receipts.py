"""Result protocol version for executor clients; stdout never determines process success."""
from __future__ import annotations

REMOTE_RESULT_SCHEMA_VERSION = "1"
REMOTE_RESULT_SCHEMA_HEADER = "X-Tars-Tool-Result-Schema"
