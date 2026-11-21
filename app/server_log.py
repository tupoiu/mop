"""The server's log as JSON lines, one file a day. Nothing in the app reads it back.

Query it with jq, or with DuckDB: select * from 'logs/server.jsonl*' where level = 'ERROR'.
"""

import json
import logging
from datetime import UTC, datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

# The app's own records, uvicorn's server messages and its request lines.
_LOGGERS = ("app", "uvicorn.error", "uvicorn.access")


class _JsonLines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["traceback"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def log_to_file(directory: Path) -> Path:
    """Write every record to ``directory/server.jsonl``. At midnight UTC it starts a new file.

    Old files keep the date in their name. None are deleted.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "server.jsonl"
    handler = TimedRotatingFileHandler(path, when="midnight", utc=True, encoding="utf-8")
    handler.setFormatter(_JsonLines())
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        # A second start in one process (tests) replaces the first file handler.
        for old in [h for h in logger.handlers if isinstance(h, TimedRotatingFileHandler)]:
            logger.removeHandler(old)
            old.close()
        logger.addHandler(handler)
    return path
