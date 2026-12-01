"""One live voice call: the engine, wired to the chat, the fast model and the browser.

The browser hears and speaks. It sends what it heard as input, and it gets
server-sent event frames: what to say, the chat's own turn, and the engine's trace.
"""

import asyncio
import json
import logging
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app import backends
from app.config import Settings
from app.sqlite_dal import MessageRow, message_text
from app.voice.call_log import CallLog
from app.voice.engine import Engine, Event, Msg, Trace
from app.voice.models import (
    Ask,
    ChatTextModel,
    FastTextModel,
    LiveReporter,
    LiveSummariser,
    LiveVoiceModel,
    RunTurn,
    fast_system,
)
from app.voice.tools import ChatTools

logger = logging.getLogger(__name__)

# The chat history a call starts with: the newest messages that fit, each one cut.
HISTORY_CHARS = 24_000
HISTORY_MESSAGE_CHARS = 2_000
# Speech length is a guess until the browser says the speech ended.
SPEECH_CHARS_PER_SECOND = 19.0
# If the browser never says so, the speech is over after the guess plus this.
SPEECH_GRACE_SECONDS = 4.0

_SETUP = (
    "You are on a live voice call that the user started from a chat in the app mop. "
    "The chat so far follows. Messages are numbered."
)
# Trace fields the browser's call panel shows.
_TRACE_FIELDS = ("t", "actor", "kind", "text", "state", "role", "sub", "tier", "completeness")


def frame(name: str, payload: Mapping[str, object]) -> bytes:
    """One server-sent event."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {name}\ndata: {data}\n\n".encode()


def base_context(history: list[MessageRow]) -> list[Msg]:
    """The context every agent of the call starts with."""
    kept: list[Msg] = []
    size = 0
    for row in reversed(history):
        if row.kind != "text":
            continue
        text = message_text(row).strip()
        if not text:
            continue
        if len(text) > HISTORY_MESSAGE_CHARS:
            text = f"{text[:HISTORY_MESSAGE_CHARS]} [cut: read message {row.ord} for the rest]"
        if kept and size + len(text) > HISTORY_CHARS:
            break
        role = "chat_user" if row.role == "user" else "chat_assistant"
        kept.append(Msg(role, f"[#{row.ord}] {text}"))
        size += len(text)
    return [Msg("system", _SETUP), *reversed(kept)]


class BrowserSpeaker:
    """Speech happens in the browser. A snippet ends when the browser says so."""

    def __init__(self, outbox: "asyncio.Queue[bytes]") -> None:
        self._outbox = outbox
        self._ended: dict[str, asyncio.Event] = {}

    def seconds(self, text: str) -> float:
        return round(0.3 + len(text) / SPEECH_CHARS_PER_SECOND, 3)

    async def say(self, snippet: str, text: str) -> None:
        ended = self._ended[snippet] = asyncio.Event()
        self._outbox.put_nowait(frame("say", {"snippet": snippet, "text": text}))
        try:
            await asyncio.wait_for(ended.wait(), self.seconds(text) + SPEECH_GRACE_SECONDS)
        except TimeoutError:
            logger.info("voice snippet %s: the browser did not report its end", snippet)
        finally:
            del self._ended[snippet]

    def spoken(self, snippet: str) -> None:
        """The browser finished speaking the snippet."""
        if snippet in self._ended:
            self._ended[snippet].set()
        else:
            logger.info("voice snippet %s: the browser reported its end after the timeout", snippet)


@dataclass
class Call:
    id: str
    session_id: str
    engine: Engine
    speaker: BrowserSpeaker
    # Frames for the browser, in order.
    outbox: "asyncio.Queue[bytes]"
    log: CallLog
    # Why the call ended. A stream that closes on its own keeps this one.
    reason: str = "The page closed the call's stream."

    def end(self, reason: str) -> None:
        """End the call, and tell the browser why."""
        self.reason = reason
        self.close()
        self.outbox.put_nowait(frame("ended", {"reason": reason}))

    def close(self) -> None:
        self.engine.close()


class _Forwarder:
    """Send the engine's trace to the browser, and time the first spoken word."""

    def __init__(self, session_id: str, outbox: "asyncio.Queue[bytes]", log: CallLog) -> None:
        self._session_id = session_id
        self._outbox = outbox
        self._log = log
        self._heard_at: float | None = None

    def __call__(self, event: Event) -> None:
        # The whole event: the browser gets only the fields its panel shows.
        self._log.write("event", **event)
        self._outbox.put_nowait(
            frame("trace", {key: event[key] for key in _TRACE_FIELDS if key in event})
        )
        if event["actor"] == "Engine" and event["kind"] == "error":
            logger.warning("voice call session=%s: %s", self._session_id, event["text"])
        elif event.get("role") == "user" and event["actor"] == "Roylance":
            self._heard_at = event["t"]
        elif event["kind"] == "say_start" and self._heard_at is not None:
            seconds = round(event["t"] - self._heard_at, 2)
            self._heard_at = None
            logger.info(
                "voice first word session=%s after %.2fs: %r",
                self._session_id,
                seconds,
                event["text"][:60],
            )
            self._outbox.put_nowait(frame("latency", {"seconds": seconds}))


def start_call(
    settings: Settings,
    db_path: Path,
    session_id: str,
    history: list[MessageRow],
    run_turn: RunTurn,
    outbox: "asyncio.Queue[bytes]",
    *,
    web_fetch: bool = False,
) -> Call:
    """Build a call on the chat. `run_turn` runs one turn of the chat's own model."""
    backend = backends.get_backend(settings)
    call_id = secrets.token_urlsafe(12)
    log = CallLog(settings.voice_log_dir, call_id)

    def ask(role: str, model: str) -> Ask:
        async def complete(system: str, prompt: str) -> str:
            return await backend.complete(settings, prompt=prompt, model=model, system=system)

        return log.ask(role, model, complete)

    fast = settings.voice_fast_model
    reporter = settings.voice_reporter_model if settings.voice_reporter else "off"
    log.write(
        "start", call_id=call_id, session_id=session_id, fast_model=fast, reporter_model=reporter
    )
    tools = ChatTools(db_path, session_id, web_fetch)
    speaker = BrowserSpeaker(outbox)
    engine = Engine(
        Trace(_Forwarder(session_id, outbox, log), keep=False),
        speaker,
        LiveVoiceModel(ask("voice", fast)),
        {
            "fast": FastTextModel(ask("fast", fast), fast_system(tools.commands())),
            "slow": ChatTextModel(log.run_turn(run_turn)),
        },
        tools,
        base_context(history),
        LiveReporter(ask("reporter", reporter)) if settings.voice_reporter else None,
        LiveSummariser(ask("summary", fast)),
    )
    logger.info(
        "voice call %s started session=%s fast_model=%s reporter_model=%s log=%s",
        call_id,
        session_id,
        fast,
        reporter,
        log.path,
    )
    return Call(call_id, session_id, engine, speaker, outbox, log)
