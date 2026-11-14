"""The optional system prompt: one text file, read at the start of every turn.

It is read each time, so an edit to the file applies to the next message
without a restart.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def read_system_prompt(path: Path | None) -> str | None:
    """The file's text, or None when no file is set, it is empty, or it cannot be read."""
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning("system prompt file %s cannot be read: %s", path, exc)
        return None
    return text or None
