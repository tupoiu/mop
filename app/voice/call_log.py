"""The full record of one voice call, as one JSON object per line.

The browser's call log keeps only its newest lines and is lost on reload.
This file keeps everything: the engine's trace, and each model call's prompt and reply.
Nothing in the app reads it back. It is for review.
"""

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.voice.models import Ask, RunTurn

logger = logging.getLogger(__name__)


class CallLog:
    """Append records to one call's file. A failed write is logged once, then dropped."""

    def __init__(self, directory: Path, call_id: str) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.path = directory / f"{stamp}_{call_id}.jsonl"
        self._began = time.monotonic()
        self._broken = False
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self._fail(error)

    def write(self, record_type: str, **data: Any) -> None:
        if self._broken:
            return
        record = {"type": record_type, "wall": round(time.monotonic() - self._began, 3), **data}
        try:
            with self.path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except OSError as error:
            self._fail(error)

    def _fail(self, error: OSError) -> None:
        self._broken = True
        logger.warning("voice call log %s cannot be written: %s", self.path, error)

    def ask(self, role: str, model: str, ask: Ask) -> Ask:
        """`ask`, with each call's prompt and reply written here."""

        async def logged(system: str, prompt: str) -> str:
            began = time.monotonic()
            try:
                reply = await ask(system, prompt)
            except Exception as error:
                self.write(
                    "model",
                    role=role,
                    model=model,
                    system=system,
                    prompt=prompt,
                    error=repr(error),
                    seconds=round(time.monotonic() - began, 3),
                )
                raise
            self.write(
                "model",
                role=role,
                model=model,
                system=system,
                prompt=prompt,
                reply=reply,
                seconds=round(time.monotonic() - began, 3),
            )
            return reply

        return logged

    def run_turn(self, run_turn: RunTurn) -> RunTurn:
        """`run_turn`, with the words Chat got and its reply written here."""

        async def logged(text: str) -> str:
            began = time.monotonic()
            try:
                reply = await run_turn(text)
            except Exception as error:
                self.write(
                    "chat_turn",
                    prompt=text,
                    error=repr(error),
                    seconds=round(time.monotonic() - began, 3),
                )
                raise
            self.write(
                "chat_turn", prompt=text, reply=reply, seconds=round(time.monotonic() - began, 3)
            )
            return reply

        return logged
