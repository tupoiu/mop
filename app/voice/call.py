"""One live voice call: the engine, wired to the chat, the fast model and the browser.

The browser streams the microphone to the server, which hears the user (`Hearing`).
The browser speaks. It gets server-sent event frames: what to say, what was heard,
the chat's own turn, and the engine's trace.
"""

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app import backends
from app.config import Settings
from app.sqlite_dal import MessageRow, message_text
from app.voice.call_log import CallLog
from app.voice.engine import Engine, Event, Msg, Trace
from app.voice.listen import (
    FRAME_BYTES,
    FRAME_SECONDS,
    RATE,
    ClipStore,
    End,
    Segmenter,
    Start,
    Vad,
    wav_bytes,
)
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
from app.voice.transcribe import HttpTranscriber, Transcriber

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
# The engine treats speech with no words for 30 s as noise. Long speech says it goes on.
STILL_SPEAKING_SECONDS = 10.0
# A failed transcription is tried once more. Then the words are lost.
TRANSCRIBE_TRIES = 2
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


class Hearing:
    """The user's audio, from the page's socket to the engine. See speech-recognition.md."""

    def __init__(
        self,
        engine: Engine,
        outbox: "asyncio.Queue[bytes]",
        log: CallLog,
        transcriber: Transcriber,
        model: str,
        clips: ClipStore,
        end_silence: float,
    ) -> None:
        self._engine = engine
        self._outbox = outbox
        self._log = log
        self._transcriber = transcriber
        self._model = model
        self._clips = clips
        self._vad = Vad()
        self._segmenter = Segmenter(end_silence)
        self._buffer = bytearray()
        self._speech_frames = 0
        self._still_frames = round(STILL_SPEAKING_SECONDS / FRAME_SECONDS)
        # Utterances reach the engine in the order they were spoken.
        self._last: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def feed(self, data: bytes) -> None:
        """Audio from the page: 16 kHz mono 16-bit PCM, in any size of piece."""
        self._buffer += data
        while len(self._buffer) >= FRAME_BYTES:
            chunk = bytes(self._buffer[:FRAME_BYTES])
            del self._buffer[:FRAME_BYTES]
            event = self._segmenter.push(self._vad.score(chunk), chunk)
            if isinstance(event, Start):
                self._speech_frames = 0
                # The page stops Roylance and posts what the user heard of the snippet.
                self._outbox.put_nowait(frame("hearing", {}))
            elif isinstance(event, End):
                self._heard(event.audio)
            elif self._segmenter.speaking:
                self._speech_frames += 1
                if self._speech_frames % self._still_frames == 0:
                    self._engine.speech_started()

    def _heard(self, audio: bytes) -> None:
        task = asyncio.get_running_loop().create_task(self._transcribe(audio, self._last))
        self._last = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _transcribe(self, audio: bytes, before: "asyncio.Task[None] | None") -> None:
        wav = wav_bytes(audio)
        clip = self._clips.save(wav)
        began = time.monotonic()
        text: str | None = None
        errors: list[str] = []
        for _ in range(TRANSCRIBE_TRIES):
            try:
                text = await self._transcriber(wav)
                break
            except Exception as error:
                errors.append(f"{type(error).__name__}: {error}")
                logger.warning("voice transcription failed: %s", errors[-1])
        if before is not None:
            await asyncio.wait({before})
        self._log.write(
            "utterance",
            text=text,
            model=self._model,
            audio_seconds=round(len(audio) / 2 / RATE, 2),
            transcribe_seconds=round(time.monotonic() - began, 3),
            clip=str(clip) if clip else None,
            errors=errors,
        )
        self._outbox.put_nowait(frame("heard", {"text": text or "", "lost": text is None}))
        if text is None:
            self._engine.words_lost()
        elif text:
            self._engine.utterance(text)
        else:
            self._engine.speech_abandoned()

    def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()


@dataclass
class Call:
    id: str
    session_id: str
    engine: Engine
    speaker: BrowserSpeaker
    # Frames for the browser, in order.
    outbox: "asyncio.Queue[bytes]"
    log: CallLog
    hearing: Hearing
    # Why the call ended. A stream that closes on its own keeps this one.
    reason: str = "The page closed the call's stream."

    def end(self, reason: str) -> None:
        """End the call, and tell the browser why."""
        self.reason = reason
        self.close()
        self.outbox.put_nowait(frame("ended", {"reason": reason}))

    def close(self) -> None:
        self.hearing.close()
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
    hearing = Hearing(
        engine,
        outbox,
        log,
        HttpTranscriber(
            settings.voice_stt_url, settings.voice_stt_model, settings.voice_stt_api_key
        ),
        settings.voice_stt_model,
        ClipStore(settings.voice_log_dir, call_id, settings.voice_audio_max_mb * 1_000_000),
        settings.voice_end_silence,
    )
    logger.info(
        "voice call %s started session=%s fast_model=%s reporter_model=%s log=%s",
        call_id,
        session_id,
        fast,
        reporter,
        log.path,
    )
    return Call(call_id, session_id, engine, speaker, outbox, log, hearing)
