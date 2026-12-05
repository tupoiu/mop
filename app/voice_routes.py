"""Routes for live voice calls. See `specs/voice/spec.md`.

A call is one event stream to the browser, and one socket of microphone audio from it.
The browser posts what it said. The call ends when either stream closes.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app import agent, sqlite_dal
from app.backends.base import WebAccess
from app.config import Settings
from app.events import ErrorEvent, TextEvent, ToolCallEvent
from app.voice.call import Call, frame, start_call
from app.voice.models import ChatTurnError, RunTurn

logger = logging.getLogger(__name__)

api = APIRouter(prefix="/api")

# A comment frame this often keeps a quiet call's connection open through proxies.
KEEPALIVE_SECONDS = 15.0


class _StartCallBody(BaseModel):
    web_search: bool = True
    web_fetch: bool = False


class _InputBody(BaseModel):
    """What the browser heard, or finished saying."""

    type: Literal["speech_start", "utterance", "speech_abandoned", "spoken", "hangup"]
    # The utterance. On speech_start, what the user heard of the snippet they cut off.
    # On hangup, why the page ended the call.
    text: str | None = None
    # The snippet that was spoken to its end.
    snippet: str | None = None


def _calls(request: Request) -> dict[str, Call]:
    calls: dict[str, Call] = request.app.state.voice_calls
    return calls


def _chat_turns(
    request: Request,
    session_id: str,
    web: WebAccess,
    outbox: "asyncio.Queue[bytes]",
    call_log: Callable[[], str],
) -> RunTurn:
    """One turn of the chat's own model: stored and streamed like a typed message."""
    settings: Settings = request.app.state.settings
    db_path = settings.conversations_db_path
    locks: dict[str, asyncio.Lock] = request.app.state.session_locks
    # The call holds the chat's lock while any of its turns runs. Forked turns run together.
    gate = asyncio.Lock()
    running = 0
    turns = 0

    @contextlib.asynccontextmanager
    async def hold_chat() -> AsyncIterator[None]:
        nonlocal running
        lock = locks.setdefault(session_id, asyncio.Lock())
        async with gate:
            if not running:
                # A typed message may hold the chat. The spoken turn waits for it.
                await lock.acquire()
            running += 1
        try:
            yield
        finally:
            running -= 1
            if not running:
                lock.release()

    async def run_turn(text: str) -> str:
        nonlocal turns
        turns += 1
        turn = turns
        async with hold_chat():
            session = await sqlite_dal.get_session(db_path, session_id)
            if session is None:
                raise ChatTurnError("the chat was deleted")
            await sqlite_dal.append_message(
                db_path,
                session_id=session_id,
                role="user",
                kind="text",
                content_json=json.dumps({"text": text}),
            )
            outbox.put_nowait(frame("user_message", {"text": text, "turn": turn}))
            reply: list[str] = []
            stream = agent.stream_turn(settings, db_path, session, text, web, call_log)
            async with aclosing(stream) as events:
                async for event in events:
                    # Forked turns stream together. The page draws each turn apart.
                    payload = {k: v for k, v in asdict(event).items() if k != "kind"}
                    outbox.put_nowait(frame(event.kind, {**payload, "turn": turn}))
                    if isinstance(event, TextEvent):
                        reply.append(event.text)
                    elif isinstance(event, ToolCallEvent):
                        reply.append("\n\n")
                    elif isinstance(event, ErrorEvent):
                        raise ChatTurnError(event.message)
            return "".join(reply)

    return run_turn


@api.post("/sessions/{session_id}/voice")
async def _start_call(
    request: Request, session_id: str, body: _StartCallBody | None = None
) -> StreamingResponse:
    settings: Settings = request.app.state.settings
    db_path = settings.conversations_db_path
    if await sqlite_dal.get_session(db_path, session_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    if not settings.voice_stt_api_key or not settings.voice_tts_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Voice calls need speech keys: set OPENROUTER_API_KEY, or "
            "VOICE_STT_API_KEY and VOICE_TTS_API_KEY.",
        )
    body = body or _StartCallBody()
    web = WebAccess(search=body.web_search, fetch=body.web_fetch)
    calls = _calls(request)
    # One call for each chat. A new one replaces a call left open by another tab.
    for old in [c for c in calls.values() if c.session_id == session_id]:
        old.end("A newer call took over this chat.")
        del calls[old.id]

    outbox: asyncio.Queue[bytes] = asyncio.Queue()
    call = start_call(
        settings,
        db_path,
        session_id,
        await sqlite_dal.list_messages(db_path, session_id),
        # `call` is bound below. Chat's turns run only after the call starts.
        _chat_turns(request, session_id, web, outbox, lambda: call.engine.spoken_log()),
        outbox,
        web_fetch=web.fetch,
    )
    calls[call.id] = call
    # Speech works differently in each browser. The log says which one made the call.
    logger.info("voice call %s browser=%s", call.id, request.headers.get("user-agent", "unknown"))

    async def _frames() -> AsyncIterator[bytes]:
        try:
            yield frame("call", {"call_id": call.id, "fast_model": settings.voice_fast_model})
            while True:
                try:
                    data = await asyncio.wait_for(outbox.get(), KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield b": keepalive\n\n"
                    continue
                yield data
                if data.startswith(b"event: ended\n"):
                    return
        finally:
            call.close()
            calls.pop(call.id, None)
            call.log.write("end", reason=call.reason)
            logger.info(
                "voice call %s ended session=%s reason=%s", call.id, session_id, call.reason
            )

    return StreamingResponse(
        _frames(),
        media_type="text/event-stream; charset=utf-8",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api.websocket("/voice/{call_id}/audio")
async def _audio(websocket: WebSocket, call_id: str) -> None:
    """In: the microphone, 16 kHz mono 16-bit PCM. Out: Roylance's speech."""
    calls: dict[str, Call] = websocket.app.state.voice_calls
    call = calls.get(call_id)
    if call is None or call.audio_taken:
        await websocket.close(code=4404, reason="call not found")
        return
    call.audio_taken = True
    await websocket.accept()

    async def send() -> None:
        while True:
            message = await call.audio_out.get()
            if isinstance(message, str):
                await websocket.send_text(message)
            else:
                await websocket.send_bytes(message)

    sender = asyncio.create_task(send())
    try:
        while True:
            call.hearing.feed(await websocket.receive_bytes())
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        # `wait` lets a cancel of this handler through, and does not raise the sender's error.
        await asyncio.wait({sender})
        if not sender.cancelled() and (error := sender.exception()):
            logger.warning("voice call %s: sending audio failed: %s", call_id, error)
    if calls.get(call_id) is call:
        call.end("Voice call ended: the microphone's audio stream closed.")


@api.post("/voice/{call_id}/input", status_code=status.HTTP_204_NO_CONTENT)
async def _input(request: Request, call_id: str, body: _InputBody) -> Response:
    call = _calls(request).get(call_id)
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="call not found")
    if body.type == "speech_start":
        call.engine.speech_started(heard=body.text)
    elif body.type == "utterance":
        call.engine.utterance(body.text or "")
    elif body.type == "speech_abandoned":
        call.engine.speech_abandoned()
    elif body.type == "spoken":
        call.speaker.spoken(body.snippet or "")
    else:
        call.end(body.text or "The call was hung up.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
