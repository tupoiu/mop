"""End-to-end test harness.

Spins up a minimal FastAPI stub backend in a background thread that:
- Serves the real `frontend/` directory at `/` (so the SPA loads exactly as it
  would in production).
- Stubs the `/api/*` surface with minimal responses so the shell can render
  without a real agent or database.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing_extensions import TypedDict

from app.snippet import find_match, make_snippet


class _SessionRow(TypedDict):
    id: str
    title: str | None
    created_at: str
    updated_at: str


class _ModelRow(TypedDict):
    backend: str
    model: str
    ally_model: str


class _MessageRow(TypedDict):
    ord: int
    session_id: str
    role: str
    kind: str
    content_json: str
    created_at: str


class _SearchHit(TypedDict):
    session_id: str
    session_title: str | None
    ord: int
    role: str
    created_at: str
    snippet: str
    match_start: int
    match_end: int


class _VoiceInput(BaseModel):
    type: str
    text: str | None = None
    snippet: str | None = None


def _voice_frame(name: str, payload: dict[str, object]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode()


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

# Pinned SSE fixture used by test_sse_consumer.py and test_ally_panel.py. Each
# chunk is one complete event block (event + data + blank line). The order
# mirrors a real turn: ally_metrics (immediate, reflects the just-sent user
# message) → text preamble → tool call → tool result → text response →
# ally_summary (just before done) → done.
#
# The ally_metrics / ally_summary blocks carry no `id:` line because, like the
# real serializer (app/events.py), those events have no message_ord. The
# ally_summary sets warning:true with a Scientific classification so the
# warning-state e2e test has deterministic data to assert. ally events route to
# the sidebar panel (frontend/app.js), not the conversation, so they do not add
# conversation bubbles and do not affect test_sse_consumer.py's bubble
# assertions.
_SSE_FIXTURE_CHUNKS: list[bytes] = [
    b'event: ally_metrics\ndata: {"agent_words":0,"user_words":2,"message_count":1,"uk_time":"01:30"}\n\n',
    b'event: text\nid: 1\ndata: {"text": "Hello ", "message_ord": 1}\n\n',
    b'event: tool_call\nid: 2\ndata: {"id": "tc1", "name": "echo", "input": {"text": "hi"}, "message_ord": 2}\n\n',
    b'event: tool_result\nid: 3\ndata: {"tool_use_id": "tc1", "output": "hi", "is_error": false, "message_ord": 3}\n\n',
    b'event: text\nid: 4\ndata: {"text": "world", "message_ord": 4}\n\n',
    b'event: ally_summary\ndata: {"topic":"Quantum entanglement","classification":"Scientific","agent_words":2,"user_words":2,"message_count":2,"uk_time":"01:30","warning":true}\n\n',
    b'event: done\ndata: {"session_id": "stub-session", "usage": {}, "is_error": false}\n\n',
]


# A stored chat with every row kind, in the shapes app/agent.py persists.
# The assistant text carries Markdown and two XSS probes.
HISTORY_SESSION_ID = "history-session"
SLOW_SESSION_ID = "slow-session"

_HISTORY_MARKDOWN = (
    "Here is **bold** and a [link](https://example.com).\n\n"
    "- one\n- two\n\n"
    "```python\nprint('hi')\n```\n\n"
    "![chart](https://example.com/leak.png?q=secret)\n\n"
    '<img src=x onerror="window.__xss=1"><script>window.__xss=1</script>'
)


def _row(ord_: int, role: str, kind: str, content: dict[str, object]) -> _MessageRow:
    return _MessageRow(
        ord=ord_,
        session_id=HISTORY_SESSION_ID,
        role=role,
        kind=kind,
        content_json=json.dumps(content),
        created_at="2025-12-01T00:00:00Z",
    )


_HISTORY_ROWS: list[_MessageRow] = [
    _row(1, "user", "text", {"text": "look it up"}),
    # The emoji is two UTF-16 units. It tests the search offset conversion.
    _row(2, "assistant", "text", {"text": "🔍 Checking."}),
    _row(3, "assistant", "tool_call", {"id": "t1", "name": "echo", "input": {"text": "hi"}}),
    _row(4, "user", "tool_result", {"tool_use_id": "t1", "output": "hi", "is_error": False}),
    _row(5, "assistant", "text", {"text": _HISTORY_MARKDOWN}),
    _row(6, "assistant", "error", {"message": "model overloaded"}),
]


def _search_history(query: str, limit: int) -> list[_SearchHit]:
    """Text search over _HISTORY_ROWS, shaped like the real /api/search."""
    hits: list[_SearchHit] = []
    for row in reversed(_HISTORY_ROWS):
        if row["kind"] != "text":
            continue
        text = json.loads(row["content_json"])["text"]
        span = find_match(text, query)
        if span is None:
            continue
        snippet = make_snippet(text, *span)
        hits.append(
            _SearchHit(
                session_id=row["session_id"],
                session_title="Stored history",
                ord=row["ord"],
                role=row["role"],
                created_at=row["created_at"],
                snippet=snippet.text,
                match_start=snippet.match_start,
                match_end=snippet.match_end,
            )
        )
    return hits[:limit]


def _build_stub_app() -> FastAPI:
    app = FastAPI()

    @app.post("/api/sessions")
    async def create_session() -> _SessionRow:
        return _SessionRow(
            id="stub-session",
            title=None,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )

    @app.get("/api/model")
    async def get_model() -> _ModelRow:
        return _ModelRow(
            backend="claude_code",
            model="claude-opus-5",
            ally_model="claude-haiku-5-5",
        )

    @app.get("/api/sessions")
    async def list_sessions() -> dict[str, list[_SessionRow]]:
        return {
            "sessions": [
                _SessionRow(
                    id="stub-session",
                    title=None,
                    created_at="2026-01-01T00:00:00Z",
                    updated_at="2026-01-01T00:00:00Z",
                ),
                _SessionRow(
                    id=HISTORY_SESSION_ID,
                    title="Stored history",
                    created_at="2025-12-01T00:00:00Z",
                    updated_at="2025-12-01T00:00:00Z",
                ),
                _SessionRow(
                    id=SLOW_SESSION_ID,
                    title="Slow reply",
                    created_at="2025-11-01T00:00:00Z",
                    updated_at="2025-11-01T00:00:00Z",
                ),
            ]
        }

    @app.get("/api/sessions/{session_id}/messages")
    async def get_messages(session_id: str) -> dict[str, list[_MessageRow]]:
        return {"messages": _HISTORY_ROWS if session_id == HISTORY_SESSION_ID else []}

    @app.get("/api/search")
    async def search(q: str = "", limit: int = 50) -> dict[str, list[_SearchHit]]:
        query = q.strip()
        return {"results": _search_history(query, limit) if len(query) >= 2 else []}

    @app.post("/api/sessions/{session_id}/messages")
    async def send_message(session_id: str) -> StreamingResponse:
        async def stream() -> AsyncIterator[bytes]:
            for chunk in _SSE_FIXTURE_CHUNKS:
                # The slow chat never gets past its first text, so Stop can be tested.
                if session_id == SLOW_SESSION_ID and b"event: tool_call" in chunk:
                    await asyncio.sleep(30)
                yield chunk

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # --- Voice call. A scripted call: the page's speech wiring is what is tested. ---
    voice_queues: dict[str, asyncio.Queue[dict[str, object]]] = {}
    # What the page posted, for each call. A late hang-up of an older call stays with it.
    voice_inputs: dict[str, list[dict[str, object]]] = {}
    # Microphone bytes the page streamed, and the open audio socket, for each call.
    voice_audio: dict[str, int] = {}
    voice_sockets: dict[str, WebSocket] = {}
    # What the stub's server says down each call's socket: announcements and audio.
    voice_out: dict[str, asyncio.Queue[str | bytes]] = {}
    # The order the server saw the page's hang-up and its audio socket close.
    voice_order: dict[str, list[str]] = {}
    # Test switches: hold each snippet's end until released; fail the next snippet's speech.
    speech = {"hold": False, "fail": False}
    held: list[tuple[str, bytes]] = []

    def say(call_id: str, snippet: str, text: str) -> None:
        """Speak as the server does: an announcement, 0.2 s of audio at 24 kHz, an end."""
        out = voice_out[call_id]
        header = bytes([len(snippet)]) + snippet.encode()
        if speech["fail"]:
            speech["fail"] = False
            message = {
                "type": "say",
                "snippet": snippet,
                "text": text,
                "rate": None,
                "error": "HTTPStatusError: 503",
            }
            out.put_nowait(json.dumps(message))
            return
        message = {"type": "say", "snippet": snippet, "text": text, "rate": 24000, "error": None}
        out.put_nowait(json.dumps(message))
        for _ in range(2):
            out.put_nowait(header + b"\0\0" * 2400)
        if speech["hold"]:
            held.append((call_id, header))
        else:
            out.put_nowait(header)

    @app.post("/api/sessions/{session_id}/voice")
    async def start_voice(session_id: str) -> StreamingResponse:
        call_id = f"call-{len(voice_queues) + 1}"
        queue = voice_queues[call_id] = asyncio.Queue()
        voice_inputs[call_id] = []
        voice_out[call_id] = asyncio.Queue()

        def trace(actor: str, kind: str, text: str, **more: object) -> bytes:
            return _voice_frame(
                "trace", {"t": 0.0, "actor": actor, "kind": kind, "text": text, **more}
            )

        async def stream() -> AsyncIterator[bytes]:
            yield _voice_frame("call", {"call_id": call_id, "fast_model": "stub-fast"})
            yield trace("Roylance", "spawn", "The voice agent starts.", state="idle")
            while True:
                body = await queue.get()
                if body["type"] == "hangup":
                    yield _voice_frame("ended", {"reason": "The call was hung up."})
                    return
                if body["type"] == "_hearing":
                    yield _voice_frame("hearing", {})
                    continue
                if body["type"] == "_hear":
                    # The server's VAD heard speech start, then the transcript came back.
                    yield _voice_frame("hearing", {})
                    await asyncio.sleep(0.05)
                    yield _voice_frame("heard", {"text": body["text"], "lost": False})
                if body["type"] in ("utterance", "_hear"):
                    yield trace("TA1(F)", "spawn", "Fresh agent.", state="working")
                    yield trace("Chat", "spawn", "Fresh agent.", state="working")
                    say(call_id, "S1", "Let me look.")
                    yield _voice_frame("latency", {"seconds": 0.4})
                elif body == {"type": "spoken", "text": None, "snippet": "S1"}:
                    yield _voice_frame("user_message", {"text": "what is the tide doing"})
                    for chunk in _SSE_FIXTURE_CHUNKS:
                        yield chunk
                    yield trace("TA1(F)", "state", "Task finished.", state="idle")
                    yield trace("Summary", "spawn", "The summary agent.", state="working")
                    yield trace("Summary", "state", "Summary over.", state="idle")
                    yield trace("Chat", "state", "Task finished.", state="idle")
                    say(call_id, "S2", "Hello world. The rest is on screen.")

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/voice/{call_id}/input", status_code=204)
    async def voice_input(call_id: str, body: _VoiceInput) -> None:
        voice_inputs[call_id].append(body.model_dump())
        voice_order.setdefault(call_id, []).append(body.type)
        await voice_queues[call_id].put(body.model_dump())

    @app.websocket("/api/voice/{call_id}/audio")
    async def voice_audio_socket(websocket: WebSocket, call_id: str) -> None:
        await websocket.accept()
        voice_sockets[call_id] = websocket
        voice_audio[call_id] = 0

        async def send() -> None:
            out = voice_out[call_id]
            while True:
                message = await out.get()
                if isinstance(message, str):
                    await websocket.send_text(message)
                else:
                    await websocket.send_bytes(message)

        sender = asyncio.create_task(send())
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                voice_audio[call_id] += len(await websocket.receive_bytes())
        sender.cancel()
        voice_order.setdefault(call_id, []).append("audio closed")

    @app.get("/api/test/voice-order")
    async def get_voice_order() -> list[str]:
        return list(voice_order.values())[-1] if voice_order else []

    @app.post("/api/test/voice-speech")
    async def voice_speech(body: dict[str, bool]) -> None:
        """Switch `hold` or `fail`. Turning `hold` off ends the held snippets."""
        speech.update(body)
        if not speech["hold"]:
            for call_id, header in held:
                voice_out[call_id].put_nowait(header)
            held.clear()

    @app.post("/api/test/voice-hear")
    async def voice_hear(body: _VoiceInput) -> None:
        """Act as if the server heard the user say `text`."""
        await list(voice_queues.values())[-1].put({"type": "_hear", "text": body.text})

    @app.post("/api/test/voice-hearing")
    async def voice_hearing() -> None:
        """Act as if the server heard speech start, with no transcript yet."""
        await list(voice_queues.values())[-1].put({"type": "_hearing"})

    @app.get("/api/test/voice-audio")
    async def get_voice_audio() -> int:
        return list(voice_audio.values())[-1] if voice_audio else 0

    @app.post("/api/test/voice-drop-audio")
    async def drop_voice_audio() -> None:
        await list(voice_sockets.values())[-1].close()

    @app.get("/api/test/voice-inputs")
    async def get_voice_inputs() -> list[dict[str, object]]:
        return list(voice_inputs.values())[-1] if voice_inputs else []

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
    return app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def browser_type_launch_args(
    browser_type_launch_args: dict[str, object], browser_name: str
) -> dict[str, object]:
    """Chromium's fake microphone: a test tone, with no permission prompt."""
    if browser_name != "chromium":
        return browser_type_launch_args
    args = [*browser_type_launch_args.get("args", []), *_FAKE_MIC]  # type: ignore[misc]
    return {**browser_type_launch_args, "args": args}


_FAKE_MIC = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]


@pytest.fixture(scope="session")
def stub_url() -> Iterator[str]:
    port = _free_port()
    config = uvicorn.Config(
        app=_build_stub_app(),
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=2.0)
        raise RuntimeError("stub backend failed to start within 5s")

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=2.0)
