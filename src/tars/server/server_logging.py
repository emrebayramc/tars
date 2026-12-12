from __future__ import annotations

import copy
import logging
import logging.handlers
import os
import queue
from pathlib import Path

from tars.logging_context import LOG_DATE_FORMAT, LOG_FORMAT, install_logging_context

_log = logging.getLogger("tars.server")
_listener: logging.handlers.QueueListener | None = None
_sinks: list[logging.Handler] = []
_queue_handler: _AsyncQueueHandler | None = None
_log_path: str | None = None
_QUEUE_SIZE = 4096


class _AsyncQueueHandler(logging.handlers.QueueHandler):
    def __init__(self, records: queue.Queue[logging.LogRecord]):
        super().__init__(records)
        self.dropped = 0

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        return copy.copy(record)

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            self.dropped += 1


class _AsyncQueueListener(logging.handlers.QueueListener):
    def enqueue_sentinel(self) -> None:
        while True:
            try:
                self.queue.put_nowait(self._sentinel)
                return
            except queue.Full:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    pass


def dropped_log_records() -> int:
    return _queue_handler.dropped if _queue_handler is not None else 0


def shutdown_server_logging(*, preserve_handlers: bool = False) -> None:
    global _listener, _queue_handler, _sinks, _log_path
    root = logging.getLogger()
    if _queue_handler is not None:
        root.removeHandler(_queue_handler)
    if preserve_handlers:
        for sink in _sinks[:-1]:
            root.addHandler(sink)
        install_logging_context()
    if _listener is not None:
        _listener.stop()
    if not preserve_handlers:
        for sink in _sinks[:-1]:
            sink.close()
    if _sinks:
        _sinks[-1].close()
    _listener = None
    _queue_handler = None
    _sinks = []
    _log_path = None


def attach_server_log_file(working_dir: str) -> None:
    global _listener, _queue_handler, _sinks, _log_path
    raw = os.environ.get("TARS_LOG_FILE")
    if raw:
        log_path = Path(raw).resolve()
    else:
        log_path = (Path(working_dir) / ".tars" / "server.log").resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    path_str = os.path.abspath(str(log_path))
    root = logging.getLogger()
    if _queue_handler is not None and root.handlers == [_queue_handler] and _log_path == path_str:
        return
    shutdown_server_logging(preserve_handlers=_queue_handler is not None and _queue_handler in root.handlers)
    file_handler = logging.handlers.RotatingFileHandler(
        path_str,
        maxBytes=10 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(
        logging.Formatter(
            LOG_FORMAT,
            datefmt=LOG_DATE_FORMAT,
        )
    )
    sinks = [*root.handlers, file_handler]
    records: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=_QUEUE_SIZE)
    handler = _AsyncQueueHandler(records)
    listener = _AsyncQueueListener(records, *sinks, respect_handler_level=True)
    listener.start()
    for sink in root.handlers[:]:
        root.removeHandler(sink)
    root.addHandler(handler)
    _sinks = sinks
    _queue_handler = handler
    _listener = listener
    _log_path = path_str
    install_logging_context()
    logging.getLogger("azure.core.pipeline.policies.http_logging_policy").setLevel(logging.WARNING)
    _log.info("file log: %s", path_str)
