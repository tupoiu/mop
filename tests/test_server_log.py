"""The server's log reaches a file as JSON lines, with the time and any traceback."""

import json
import logging
from pathlib import Path

from app.server_log import log_to_file


def test_records_are_written_as_json_lines(tmp_path: Path) -> None:
    path = log_to_file(tmp_path / "logs")
    logger = logging.getLogger("app.test_server_log")
    logger.setLevel(logging.INFO)

    logger.info("voice call %s started", "c1")
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("the turn failed")
    for handler in logging.getLogger("app").handlers:
        handler.flush()

    first, second = [json.loads(line) for line in path.read_text().splitlines()[-2:]]
    assert (first["level"], first["message"]) == ("INFO", "voice call c1 started")
    assert first["logger"] == "app.test_server_log"
    assert first["time"].endswith("+00:00")
    assert second["message"] == "the turn failed"
    assert "ValueError: boom" in second["traceback"]
