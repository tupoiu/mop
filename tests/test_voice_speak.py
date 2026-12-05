"""Speech made on the server: what is sent to the page, and when a snippet ends."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from app.voice import call as voice_call
from app.voice.call import ServerSpeaker
from app.voice.call_log import CallLog
from app.voice.speak import Speech, rate_of, speakable


def test_markdown_is_not_read_aloud() -> None:
    text = speakable(
        "**Pi** is about 3.14. See [the docs](https://example.com/a.b).\n\n"
        "```js\nlet x = 1.5;\n```\n- First point!"
    )
    assert text.startswith("Pi is about 3.14. See the docs.")
    assert text.endswith("First point!")
    assert not set("*`[]#") & set(text)
    assert "let x" not in text


def test_the_sample_rate_comes_from_the_content_type() -> None:
    assert rate_of("audio/pcm;rate=24000;channels=1") == 24000
    assert rate_of("audio/pcm") == 24000


class _Voice:
    """A fake speech endpoint. Each request takes the next script: chunks, or an error."""

    model = "fake-tts"

    def __init__(self, *scripts: list[bytes] | Exception, rate: int = 1000) -> None:
        self.scripts = list(scripts)
        self.rate = rate
        self.texts: list[str] = []
        self.closed = 0

    @contextlib.asynccontextmanager
    async def speak(self, text: str) -> AsyncIterator[Speech]:
        self.texts.append(text)
        script = self.scripts.pop(0)
        if isinstance(script, Exception) and not self.texts[1:]:
            raise script

        async def chunks() -> AsyncIterator[bytes]:
            if isinstance(script, Exception):
                raise script
            for chunk in script:
                yield chunk
                await asyncio.sleep(0)

        try:
            yield Speech(self.rate, chunks())
        finally:
            self.closed += 1


def _speaker(voice: _Voice, tmp_path: Path) -> tuple[ServerSpeaker, "asyncio.Queue[str | bytes]"]:
    out: asyncio.Queue[str | bytes] = asyncio.Queue()
    return ServerSpeaker(out, voice, CallLog(tmp_path, "call")), out


def _drain(out: "asyncio.Queue[str | bytes]") -> list[Any]:
    items: list[Any] = []
    while not out.empty():
        item = out.get_nowait()
        items.append(json.loads(item) if isinstance(item, str) else item)
    return items


def _records(log_dir: Path, record_type: str) -> list[dict[str, Any]]:
    lines = next(log_dir.glob("*.jsonl")).read_text().splitlines()
    return [r for line in lines if (r := json.loads(line))["type"] == record_type]


async def test_a_snippet_ends_when_the_page_says_it_finished(tmp_path: Path) -> None:
    # One second of audio. The page reports the end first.
    voice = _Voice([b"\0\0" * 1000])
    speaker, out = _speaker(voice, tmp_path)
    task = asyncio.ensure_future(speaker.say("S1", "**Hello** there."))
    await asyncio.sleep(0.05)
    assert not task.done()
    speaker.spoken("S1")
    await asyncio.wait_for(task, 1)

    sent = _drain(out)
    assert sent[0] == {
        "type": "say",
        "snippet": "S1",
        "text": "Hello there.",
        "rate": 1000,
        "error": None,
    }
    assert sent[1:] == [b"\x02S1" + b"\0\0" * 1000, b"\x02S1"]
    assert voice.texts == ["Hello there."]


async def test_without_the_pages_word_a_snippet_ends_at_its_length_plus_a_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_call, "SPEECH_GRACE_SECONDS", 0.1)
    speaker, _ = _speaker(_Voice([b"\0\0" * 200]), tmp_path)  # 0.2 s at 1 kHz
    began = asyncio.get_running_loop().time()
    await speaker.say("S1", "Hi.")
    assert 0.25 <= asyncio.get_running_loop().time() - began < 0.6


async def test_a_failed_request_is_tried_again(tmp_path: Path) -> None:
    voice = _Voice(RuntimeError("503"), [b"\0\0"])
    speaker, out = _speaker(voice, tmp_path)
    task = asyncio.ensure_future(speaker.say("S1", "Hi."))
    await asyncio.sleep(0.05)
    speaker.spoken("S1")
    await task
    assert voice.texts == ["Hi.", "Hi."]
    assert _drain(out)[0]["rate"] == 1000


async def test_speech_that_fails_twice_is_shown_as_a_caption(tmp_path: Path) -> None:
    voice = _Voice(RuntimeError("503"), RuntimeError("503"))
    speaker, out = _speaker(voice, tmp_path)
    await asyncio.wait_for(speaker.say("S1", "Hi."), 1)
    [said] = _drain(out)
    assert said["rate"] is None
    assert said["text"] == "Hi."
    assert "503" in said["error"]
    [record] = _records(tmp_path, "speech")
    assert record["errors"] == ["RuntimeError: 503", "RuntimeError: 503"]


async def test_a_cut_snippet_closes_its_speech_request(tmp_path: Path) -> None:
    async def endless() -> AsyncIterator[bytes]:
        while True:
            yield b"\0\0"
            await asyncio.sleep(0.01)

    closed = []

    class Endless(_Voice):
        @contextlib.asynccontextmanager
        async def speak(self, text: str) -> AsyncIterator[Speech]:
            try:
                yield Speech(1000, endless())
            finally:
                closed.append(text)

    speaker, out = _speaker(Endless(), tmp_path)
    task = asyncio.ensure_future(speaker.say("S1", "A long story."))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == ["A long story."]
    sent = out.qsize()
    await asyncio.sleep(0.05)
    assert out.qsize() == sent


async def test_speech_that_fails_part_way_still_ends_its_snippet(tmp_path: Path) -> None:
    # The page plays until the end marker. Without it, it stays "speaking" for good.
    async def broken() -> AsyncIterator[bytes]:
        yield b"\0\0" * 10
        raise RuntimeError("connection reset")

    class Broken(_Voice):
        @contextlib.asynccontextmanager
        async def speak(self, text: str) -> AsyncIterator[Speech]:
            yield Speech(1000, broken())

    speaker, out = _speaker(Broken(), tmp_path)
    await asyncio.wait_for(speaker.say("S1", "Hi."), 2)
    assert _drain(out)[-1] == b"\x02S1"
