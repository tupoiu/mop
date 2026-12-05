"""A voice call over HTTP: the event stream out, the browser's input in.

The models are fakes. The engine, the call wiring and the stored chat are real.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.events import DoneEvent, ErrorEvent, TextEvent, ToolCallEvent
from app.voice import call as voice_call
from app.voice.models import REPORTER_SYSTEM, SUMMARY_SYSTEM, VOICE_SYSTEM

CHAT_REPLY = "## The tide\n\n- It turns at **14:10**.\n- High water is 4.2 m."
SUMMARY = "It turns at ten past two. High water is four point two metres."


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("VOICE_FAST_MODEL", "fast-model")
    monkeypatch.setenv("VOICE_REPORTER_MODEL", "reporter-model")
    monkeypatch.setenv("VOICE_LOG_DIR", str(tmp_path / "voice-logs"))
    monkeypatch.setenv("VOICE_STT_API_KEY", "stt-test")
    monkeypatch.setenv("VOICE_TTS_API_KEY", "tts-test")
    # The test's browser never reports the end of speech. Do not wait for it.
    monkeypatch.setattr(voice_call, "SPEECH_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(voice_call, "SPEECH_CHARS_PER_SECOND", 10_000.0)
    monkeypatch.setattr("app.voice.speak.HttpVoice.speak", _fake_speak)

    from app.main import app

    receive_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    send_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    task = asyncio.ensure_future(
        app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive_q.get, send_q.put)
    )
    await receive_q.put({"type": "lifespan.startup"})
    assert (await send_q.get())["type"] == "lifespan.startup.complete"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as c:
        yield c

    await receive_q.put({"type": "lifespan.shutdown"})
    assert (await send_q.get())["type"] == "lifespan.shutdown.complete"
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


@pytest.fixture
def fast_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Fake the fast model. Roylance speaks once for the user, and repeats spoken reports."""
    calls: list[tuple[str, str, str]] = []

    async def complete(
        self: Any, settings: Any, *, prompt: str, model: str, system: str | None = None
    ) -> str:
        calls.append((model, system or "", prompt))
        if system == VOICE_SYSTEM:
            last = prompt.rsplit("\n\n", 1)[-1]
            if last.startswith("REPORT: ") and "(spoken): " in last:
                return json.dumps({"say": last.split("(spoken): ", 1)[1]})
            if "YOU SAID" not in prompt:
                return json.dumps({"say": "Let me look.", "delegate": None})
            return json.dumps({"say": None})
        if system == SUMMARY_SYSTEM:
            return SUMMARY
        if system == REPORTER_SYSTEM:
            return '{"supersede": [], "contradict": []}'
        return "DONE"

    monkeypatch.setattr("app.backends.claude_code.ClaudeCodeBackend.complete", complete)
    return calls


# The fake speech endpoint: 2 ms of audio at 8 kHz, in two chunks, one of odd length.
FAKE_RATE = 8000
FAKE_CHUNKS = (b"\x01" * 17, b"\x02" * 15)


@contextlib.asynccontextmanager
async def _fake_speak(self: Any, text: str) -> AsyncIterator[Any]:
    from app.voice.speak import Speech

    async def chunks() -> AsyncIterator[bytes]:
        for chunk in FAKE_CHUNKS:
            yield chunk

    yield Speech(FAKE_RATE, chunks())


def _spoken(call: voice_call.Call) -> tuple[list[dict[str, Any]], list[bytes]]:
    """What the call sent down the audio socket: announcements, then audio messages."""
    said, audio = [], []
    while not call.audio_out.empty():
        message = call.audio_out.get_nowait()
        if isinstance(message, str):
            said.append(json.loads(message))
        else:
            audio.append(message)
    return said, audio


def _chat_model(monkeypatch: pytest.MonkeyPatch, *events: Any) -> list[str]:
    """Fake the chat's own turn. Returns the list of the prompts it got."""
    prompts: list[str] = []

    async def fake_stream_turn(
        settings: Any,
        db_path: Any,
        session: Any,
        user_content: str,
        web: Any = None,
        voice_call_log: Any = None,
    ) -> AsyncIterator[Any]:
        prompts.append(user_content)
        for event in events:
            yield event

    monkeypatch.setattr("app.agent.stream_turn", fake_stream_turn)
    return prompts


def _frames(raw: bytes) -> list[tuple[str, dict[str, Any]]]:
    frames = []
    for block in raw.decode().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            frames.append((fields["event"], json.loads(fields["data"])))
    return frames


async def _until(ready: Callable[[], bool]) -> None:
    """Poll, but never hang: a regression must fail the test."""
    async with asyncio.timeout(4):
        while True:
            if ready():
                return
            await asyncio.sleep(0.01)


class _Stream:
    """A call's event stream, read to its end in the background."""

    def __init__(self, client: httpx.AsyncClient, session_id: str, **body: Any) -> None:
        self._client = client
        self._task = asyncio.ensure_future(
            client.post(f"/api/sessions/{session_id}/voice", json=body)
        )
        self.session_id = session_id

    async def call(self) -> voice_call.Call:
        from app.main import app

        async with asyncio.timeout(4):
            while True:
                for call in app.state.voice_calls.values():
                    if call.session_id == self.session_id:
                        return call  # type: ignore[no-any-return]
                await asyncio.sleep(0.01)

    async def send(self, call_id: str, **body: Any) -> None:
        response = await self._client.post(f"/api/voice/{call_id}/input", json=body)
        assert response.status_code == 204, response.text

    async def frames(self) -> list[tuple[str, dict[str, Any]]]:
        response = await self._task
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        return _frames(response.content)


class _AudioSocket:
    """The page's microphone socket, driven over ASGI. httpx cannot open a WebSocket."""

    def __init__(self, call_id: str) -> None:
        from app.main import app

        self._in: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._out: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        path = f"/api/voice/{call_id}/audio"
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "subprotocols": [],
            "server": ("test", 80),
            "client": ("test", 1),
        }
        self._task = asyncio.ensure_future(app(scope, self._in.get, self._out.put))

    async def open(self) -> str:
        await self._in.put({"type": "websocket.connect"})
        return str((await self._out.get())["type"])

    async def send(self, audio: bytes) -> None:
        for i in range(0, len(audio), 4096):
            await self._in.put({"type": "websocket.receive", "bytes": audio[i : i + 4096]})
        await asyncio.sleep(0)

    async def close(self) -> None:
        await self._in.put({"type": "websocket.disconnect", "code": 1000})
        await self._task


def _speech() -> bytes:
    """Two Piper clips, 1.5 s apart, as 16 kHz PCM."""
    import wave

    fixture = Path(__file__).parent / "fixtures" / "voice" / "two_utterances.wav"
    with wave.open(str(fixture)) as w:
        return w.readframes(w.getnframes())


@dataclasses.dataclass
class _Transcripts:
    """The fake transcription endpoint. It returns the next reply, or raises it."""

    heard: list[bytes] = dataclasses.field(default_factory=list)
    replies: list[str | Exception] = dataclasses.field(default_factory=list)


@pytest.fixture
def transcripts(monkeypatch: pytest.MonkeyPatch) -> _Transcripts:
    fake = _Transcripts()

    async def transcribe(self: Any, wav: bytes) -> str:
        fake.heard.append(wav)
        reply = fake.replies.pop(0) if fake.replies else "what is the tide doing"
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("app.voice.transcribe.HttpTranscriber.__call__", transcribe)
    return fake


async def _new_session(client: httpx.AsyncClient) -> str:
    return str((await client.post("/api/sessions", json={})).json()["id"])


async def test_a_spoken_question_gets_a_quick_line_a_chat_turn_and_a_spoken_summary(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    prompts = _chat_model(
        monkeypatch,
        TextEvent(text=CHAT_REPLY, message_ord=2),
        DoneEvent(session_id="sdk-1", usage={}, is_error=False),
    )
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()

    await stream.send(call.id, type="speech_start")
    await stream.send(call.id, type="utterance", text="What is the tide doing?")
    await call.engine.settle()
    await stream.send(call.id, type="hangup")
    frames = await stream.frames()

    names = [name for name, _ in frames]
    assert frames[0] == ("call", {"call_id": call.id, "fast_model": "fast-model"})
    assert names[-1] == "ended"
    # The chat's own turn: the same events a typed message streams.
    assert prompts == ["What is the tide doing?"]
    turn = [(n, d) for n, d in frames if n in ("user_message", "text", "done")]
    assert turn[0] == ("user_message", {"text": "What is the tide doing?", "turn": 1})
    assert turn[1] == ("text", {"text": CHAT_REPLY, "message_ord": 2, "turn": 1})
    assert turn[2][0] == "done"
    # Roylance speaks at once, then says the summary of the chat's reply.
    said, audio = _spoken(call)
    assert [(d["snippet"], d["text"], d["rate"]) for d in said] == [
        ("S1", "Let me look.", FAKE_RATE),
        ("S2", SUMMARY, FAKE_RATE),
    ]
    # Each snippet's audio: whole 16-bit samples, then an empty message that ends it.
    assert audio[:3] == [b"\x02S1" + b"\x01" * 16, b"\x02S1\x01" + b"\x02" * 15, b"\x02S1"]
    assert [n for n in names if n == "latency"] == ["latency"]
    # The engine's trace reaches the browser, without the agents' whole chats.
    traces = [d for n, d in frames if n == "trace"]
    assert {"Roylance", "Engine", "TA1(F)", "Chat", "Reporter", "Summary"} <= {
        d["actor"] for d in traces
    }
    assert all("chat" not in d for d in traces)

    # The spoken words are stored as the chat's user message.
    rows = (await client.get(f"/api/sessions/{session_id}/messages")).json()["messages"]
    assert [json.loads(r["content_json"])["text"] for r in rows] == ["What is the tide doing?"]
    # Every fast call used the fast model, the reporter its own. The summary read the reply.
    assert {m for m, system, _ in fast_calls if system != REPORTER_SYSTEM} == {"fast-model"}
    assert {m for m, system, _ in fast_calls if system == REPORTER_SYSTEM} <= {"reporter-model"}
    summary_prompt = next(p for _, system, p in fast_calls if system == SUMMARY_SYSTEM)
    assert summary_prompt.endswith(f"The written reply:\n{CHAT_REPLY}")


async def test_a_call_writes_its_whole_record_to_a_file(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    from app.main import app

    _chat_model(
        monkeypatch,
        TextEvent(text=CHAT_REPLY, message_ord=2),
        DoneEvent(session_id="sdk-1", usage={}, is_error=False),
    )
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    await stream.send(call.id, type="utterance", text="What is the tide doing?")
    await call.engine.settle()
    await stream.send(call.id, type="hangup")
    await stream.frames()

    [path] = (app.state.settings.voice_log_dir).glob(f"*_{call.id}.jsonl")
    records = [json.loads(line) for line in path.read_text().splitlines()]
    start = records[0]
    assert (start["type"], start["session_id"]) == ("start", session_id)
    assert (start["fast_model"], start["reporter_model"]) == ("fast-model", "reporter-model")
    # Every model call, with what it was given and what it said.
    models = [r for r in records if r["type"] == "model"]
    assert len(models) == len(fast_calls)
    assert {r["role"] for r in models} == {"voice", "fast", "summary", "reporter"}
    summary = next(r for r in models if r["role"] == "summary")
    assert summary["system"] == SUMMARY_SYSTEM
    assert summary["prompt"].endswith(CHAT_REPLY)
    assert summary["reply"] == SUMMARY
    turns = [r for r in records if r["type"] == "chat_turn"]
    assert [(r["prompt"], r["reply"]) for r in turns] == [("What is the tide doing?", CHAT_REPLY)]
    # Every trace event, in full.
    events = [r for r in records if r["type"] == "event"]
    assert any(r["kind"] == "say_start" and r["text"] == "Let me look." for r in events)
    assert any(r["actor"] == "Reporter" for r in events)


async def test_chat_can_read_what_was_said_on_the_call(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    from app.tools import ToolContext, turn_tools

    seen: list[str] = []

    async def fake_stream_turn(
        settings: Any,
        db_path: Any,
        session: Any,
        user_content: str,
        web: Any = None,
        voice_call_log: Any = None,
    ) -> AsyncIterator[Any]:
        # The real tool list for this turn, as the backend would offer it.
        ctx = ToolContext(db_path, session.id, Path("bk"), voice_call_log=voice_call_log)
        [tool] = [t for t in turn_tools(ctx) if t.name == "read_voice_call"]
        seen.append((await tool.handler({}))["content"][0]["text"])
        yield DoneEvent(session_id="sdk-1", usage={}, is_error=False)

    monkeypatch.setattr("app.agent.stream_turn", fake_stream_turn)
    stream = _Stream(client, await _new_session(client))
    call = await stream.call()
    await stream.send(call.id, type="utterance", text="What is the tide doing?")
    await call.engine.settle()
    await stream.send(call.id, type="utterance", text="And tomorrow?")
    await call.engine.settle()
    await stream.send(call.id, type="hangup")
    await stream.frames()

    # Chat's second turn sees the first exchange: the user's words and Roylance's line.
    assert "USER SAID: What is the tide doing?" in seen[1]
    assert "ROYLANCE SAID: Let me look." in seen[1]
    assert "USER SAID: And tomorrow?" in seen[1]
    # Typed turns get no such tool.
    no_call = ToolContext(Path("db"), "s", Path("bk"))
    assert "read_voice_call" not in [t.name for t in turn_tools(no_call)]


async def test_the_call_starts_with_the_chats_history(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    from app.main import app
    from app.sqlite_dal import append_message

    _chat_model(monkeypatch, DoneEvent(session_id="sdk-1", usage={}, is_error=False))
    session_id = await _new_session(client)
    db = app.state.settings.conversations_db_path
    for role, text in (("user", "The boiler service is on 3 November."), ("assistant", "Noted.")):
        await append_message(
            db,
            session_id=session_id,
            role=role,
            kind="text",
            content_json=json.dumps({"text": text}),
        )
    stream = _Stream(client, session_id)
    call = await stream.call()
    await stream.send(call.id, type="utterance", text="When is the boiler service?")
    await call.engine.settle()
    await stream.send(call.id, type="hangup")
    await stream.frames()

    voice_prompt = next(p for _, system, p in fast_calls if system == VOICE_SYSTEM)
    assert "EARLIER IN THE CHAT, THE USER WROTE: [#1] The boiler service is on 3 November." in (
        voice_prompt
    )
    assert "EARLIER IN THE CHAT, THE CHAT MODEL WROTE: [#2] Noted." in voice_prompt
    assert voice_prompt.endswith("ENGINE NOTE: [Chat started on the user's words.]")


async def test_a_failed_chat_turn_is_shown_and_reported_to_roylance(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    _chat_model(
        monkeypatch,
        ToolCallEvent(id="t1", name="echo", input={}, message_ord=2),
        ErrorEvent(message="model overloaded"),
    )
    stream = _Stream(client, await _new_session(client))
    call = await stream.call()
    await stream.send(call.id, type="utterance", text="Build the page.")
    await call.engine.settle()
    await stream.send(call.id, type="hangup")
    frames = await stream.frames()

    assert ("error", {"message": "model overloaded", "turn": 1}) in frames
    reports = [d["text"] for n, d in frames if n == "trace" and d.get("role") == "report"]
    assert "Chat (specific): Chat could not answer. The error: model overloaded" in reports


async def test_the_browser_ends_a_snippet_and_a_typed_message_holds_the_chat(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    from app.main import app

    monkeypatch.setattr(voice_call, "SPEECH_GRACE_SECONDS", 60.0)
    prompts = _chat_model(monkeypatch, DoneEvent(session_id="sdk-1", usage={}, is_error=False))
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()

    # A typed message is being answered. The spoken one waits for the chat.
    lock = app.state.session_locks.setdefault(session_id, asyncio.Lock())
    await lock.acquire()
    await stream.send(call.id, type="utterance", text="Hello there.")
    await _until(lambda: bool(call.speaker._ended))
    assert prompts == []
    # Only the browser's word ends the snippet.
    await stream.send(call.id, type="spoken", snippet="S1")
    lock.release()
    await call.engine.settle()
    assert prompts == ["Hello there."]
    await stream.send(call.id, type="hangup")
    said_end = [d for n, d in await stream.frames() if n == "trace" and d["kind"] == "say_end"]
    assert len(said_end) == 1


async def test_a_new_call_on_a_chat_ends_the_old_one(
    client: httpx.AsyncClient, fast_calls: list[tuple[str, str, str]]
) -> None:
    session_id = await _new_session(client)
    old = _Stream(client, session_id)
    old_call = await old.call()
    new = _Stream(client, session_id)
    frames = await old.frames()
    assert frames[-1] == ("ended", {"reason": "A newer call took over this chat."})

    new_call = await new.call()
    assert new_call.id != old_call.id
    assert (
        await client.post(f"/api/voice/{old_call.id}/input", json={"type": "hangup"})
    ).status_code == 404
    await new.send(new_call.id, type="hangup")
    await new.frames()

    from app.main import app

    assert app.state.voice_calls == {}


async def test_a_forked_chat_turn_runs_beside_the_busy_one(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fast_calls: list[tuple[str, str, str]],
) -> None:
    monkeypatch.setattr("app.voice.engine.FORK_SETTLE", 0.0)
    fork_started = asyncio.Event()
    prompts: list[str] = []

    async def stream_turn(
        settings: Any, db_path: Any, session: Any, text: str, *args: Any
    ) -> AsyncIterator[Any]:
        prompts.append(text)
        if len(prompts) == 1:
            # The first turn ends only once the fork's turn has started beside it.
            await fork_started.wait()
        else:
            fork_started.set()
        yield TextEvent(text=f"Reply to {text}", message_ord=0)
        yield DoneEvent(session_id="sdk-1", usage={}, is_error=False)

    monkeypatch.setattr("app.agent.stream_turn", stream_turn)
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    await stream.send(call.id, type="utterance", text="Build the page.")
    await _until(lambda: len(prompts) == 1)
    await stream.send(call.id, type="utterance", text="Also look up the tide.")
    async with asyncio.timeout(4):
        await call.engine.settle()
    await stream.send(call.id, type="hangup")
    frames = await stream.frames()

    assert prompts == ["Build the page.", "Also look up the tide."]
    # Each turn's events carry its turn, so the page can draw them apart.
    texts = {d["text"]: d["turn"] for n, d in frames if n == "text"}
    assert texts["Reply to Build the page."] != texts["Reply to Also look up the tide."]


async def test_the_reason_a_call_ended_is_logged(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A real call ended on a browser error, and no log said why.
    reason = "Voice call ended: speech recognition failed (network)."
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    with caplog.at_level("INFO", logger="app.voice_routes"):
        await stream.send(call.id, type="hangup", text=reason)
        frames = await stream.frames()

    assert frames[-1] == ("ended", {"reason": reason})
    assert any(reason in r.getMessage() for r in caplog.records)
    [log] = (tmp_path / "voice-logs").glob("*.jsonl")
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert records[-1]["type"] == "end"
    assert records[-1]["reason"] == reason


async def test_speech_on_the_audio_socket_is_heard_and_reaches_roylance(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    transcripts: _Transcripts,
    tmp_path: Path,
) -> None:
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    assert await socket.open() == "websocket.accept"
    await socket.send(_speech())
    await _until(lambda: len(transcripts.heard) == 2)
    await _until(lambda: sum(m.role == "user" for m in call.engine.va.chat) == 2)
    await stream.send(call.id, type="hangup", text="bye")
    frames = await stream.frames()
    await socket.close()

    hearing = [name for name, data in frames if name in ("hearing", "heard")]
    # The audio arrives faster than speech, so both starts can come before a transcript.
    assert sorted(hearing) == ["heard", "heard", "hearing", "hearing"]
    assert hearing[0] == "hearing"
    assert ("heard", {"text": "what is the tide doing", "lost": False}) in frames
    # Each utterance is posted as a WAV file and kept for later study.
    assert all(wav.startswith(b"RIFF") for wav in transcripts.heard)
    clips = sorted((tmp_path / "voice-logs" / call.id).glob("*.wav"))
    assert [c.name for c in clips] == ["1.wav", "2.wav"]
    [log] = (tmp_path / "voice-logs").glob("*.jsonl")
    utterances = [
        r for line in log.read_text().splitlines() if (r := json.loads(line))["type"] == "utterance"
    ]
    assert [u["text"] for u in utterances] == ["what is the tide doing"] * 2
    assert 2.0 < utterances[0]["audio_seconds"] < 3.5


async def test_a_call_takes_one_audio_socket_only(
    client: httpx.AsyncClient, fast_calls: list[tuple[str, str, str]]
) -> None:
    # The call id is the socket's key. Once the page holds the socket, the key is spent.
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    assert await _AudioSocket("not-a-call").open() == "websocket.close"
    first = _AudioSocket(call.id)
    assert await first.open() == "websocket.accept"
    second = _AudioSocket(call.id)
    assert await second.open() == "websocket.close"
    assert not call.ended
    await stream.send(call.id, type="hangup", text="bye")
    await stream.frames()
    await first.close()


async def test_speech_that_starts_before_the_last_transcript_keeps_roylance_quiet(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    transcripts: _Transcripts,
) -> None:
    # The user pauses for a second, then speaks again while the first part is transcribed.
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    speech = _speech()
    second_start = int(5.2 * 32000) // 1024 * 1024  # 0.6 s into the second clip
    await socket.send(speech[:second_start])
    await _until(lambda: any(m.role == "user" for m in call.engine.va.chat))
    # The second clip is still being spoken. Roylance must wait for it.
    assert not call.engine._user_quiet.is_set()
    await stream.send(call.id, type="hangup", text="bye")
    await stream.frames()
    await socket.close()


async def test_a_failed_transcription_is_tried_again_then_roylance_says_the_words_were_lost(
    client: httpx.AsyncClient, fast_calls: list[tuple[str, str, str]], transcripts: _Transcripts
) -> None:
    transcripts.replies += [RuntimeError("503"), "the tide", RuntimeError("503")]
    transcripts.replies += [RuntimeError("503")]
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    await socket.send(_speech())
    await _until(lambda: len(transcripts.heard) == 4)
    await _until(lambda: any("speech recognition failed" in m.text for m in call.engine.va.chat))
    await stream.send(call.id, type="hangup", text="bye")
    frames = await stream.frames()
    await socket.close()

    heard = [data for name, data in frames if name == "heard"]
    assert heard == [{"text": "the tide", "lost": False}, {"text": "", "lost": True}]
    assert [m.text for m in call.engine.va.chat if m.role == "user"] == ["the tide"]


async def test_an_unexpected_error_while_hearing_still_tells_roylance(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    transcripts: _Transcripts,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Roylance must not sit silent for the engine's 30 s watch.
    def broken_wav(pcm: bytes) -> bytes:
        raise RuntimeError("bad audio")

    monkeypatch.setattr(voice_call, "wav_bytes", broken_wav)
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    await socket.send(_speech())
    await _until(lambda: any("speech recognition failed" in m.text for m in call.engine.va.chat))
    await stream.send(call.id, type="hangup", text="bye")
    await stream.frames()
    await socket.close()


async def test_a_stalled_clip_save_does_not_delay_the_utterance(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    transcripts: _Transcripts,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Saving the clip is for later study. The words must not wait for a slow disk.
    import threading

    disk = threading.Event()

    def stalled_save(self: Any, wav: bytes, number: int | None = None) -> None:
        disk.wait(10)

    monkeypatch.setattr("app.voice.listen.ClipStore.save", stalled_save)
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    await socket.send(_speech())
    try:
        await _until(lambda: any(m.role == "user" for m in call.engine.va.chat))
    finally:
        disk.set()
    await stream.send(call.id, type="hangup", text="bye")
    await stream.frames()
    await socket.close()


async def test_each_start_of_speech_the_server_hears_restarts_the_noise_watch(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    transcripts: _Transcripts,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # After Space the page starts the watch, but speech may begin up to 5 s later.
    continued: list[bool] = []
    monkeypatch.setattr(
        "app.voice.engine.Engine.speech_continues", lambda self: continued.append(True)
    )
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    await socket.send(_speech())
    await _until(lambda: len(transcripts.heard) == 2)
    await stream.send(call.id, type="hangup", text="bye")
    await stream.frames()
    await socket.close()
    assert continued == [True, True]


def test_transcription_gives_up_before_the_engine_takes_speech_for_noise() -> None:
    # The engine's watch restarts every STILL_SPEAKING_SECONDS while speech goes on, so
    # at the end of an utterance it may have only SPEECH_TIMEOUT minus that left.
    from app.voice.engine import SPEECH_TIMEOUT

    assert voice_call.TRANSCRIBE_SECONDS < SPEECH_TIMEOUT - voice_call.STILL_SPEAKING_SECONDS


async def test_a_transcription_that_never_returns_is_given_up(
    client: httpx.AsyncClient,
    fast_calls: list[tuple[str, str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Giving up must come before the engine's 30 s watch treats the speech as noise.
    async def stuck(self: Any, wav: bytes) -> str:
        await asyncio.sleep(3600)
        return ""

    monkeypatch.setattr("app.voice.transcribe.HttpTranscriber.__call__", stuck)
    monkeypatch.setattr(voice_call, "TRANSCRIBE_SECONDS", 0.2)
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    await socket.send(_speech())
    await _until(lambda: any("speech recognition failed" in m.text for m in call.engine.va.chat))
    await stream.send(call.id, type="hangup", text="bye")
    await stream.frames()
    await socket.close()


async def test_closing_the_audio_socket_ends_the_call(
    client: httpx.AsyncClient, fast_calls: list[tuple[str, str, str]], transcripts: _Transcripts
) -> None:
    session_id = await _new_session(client)
    stream = _Stream(client, session_id)
    call = await stream.call()
    socket = _AudioSocket(call.id)
    await socket.open()
    await socket.close()
    frames = await stream.frames()
    assert frames[-1] == (
        "ended",
        {"reason": "Voice call ended: the microphone's audio stream closed."},
    )


async def test_a_call_needs_a_speech_recognition_key(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.main import app

    settings = app.state.settings
    monkeypatch.setattr(app.state, "settings", dataclasses.replace(settings, voice_stt_api_key=""))
    session_id = await _new_session(client)
    response = await client.post(f"/api/sessions/{session_id}/voice", json={})
    assert response.status_code == 503
    assert "OPENROUTER_API_KEY" in response.json()["detail"]


async def test_unknown_chats_and_calls_are_404(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/sessions/nope/voice", json={})).status_code == 404
    response = await client.post("/api/voice/nope/input", json={"type": "utterance", "text": "x"})
    assert response.status_code == 404
    session_id = await _new_session(client)
    assert (
        await client.post(f"/api/voice/{session_id}/input", json={"type": "sing"})
    ).status_code == 422
