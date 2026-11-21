"""A model call cut off by a barge-in or a hang-up is still in the call's record."""

import asyncio
import json
from pathlib import Path

from app.voice.call_log import CallLog


async def test_a_cancelled_model_call_is_recorded(tmp_path: Path) -> None:
    log = CallLog(tmp_path, "call1")
    started = asyncio.Event()

    async def slow(system: str, prompt: str) -> str:
        started.set()
        await asyncio.Event().wait()
        return "never"

    task = asyncio.create_task(log.ask("voice", "fast-model", slow)("SYSTEM", "What next?"))
    await started.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    [record] = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert record["type"] == "model"
    assert (record["role"], record["prompt"], record["cancelled"]) == ("voice", "What next?", True)
    assert "reply" not in record
