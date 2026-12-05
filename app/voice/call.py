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
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app import backends
from app.config import Settings
from app.sqlite_dal import MessageRow, message_text
from app.voice.call_log import CallLog
from app.voice.engine import SPEECH_TIMEOUT, Engine, Event, Msg, Trace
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
from app.voice.speak import HttpVoice, Voice, audio_frame, speakable
from app.voice.tools import ChatTools
from app.voice.transcribe import HttpTranscriber, Transcriber

logger = logging.getLogger(__name__)

# The chat history a call starts with: the newest messages that fit, each one cut.
HISTORY_CHARS = 24_000
HISTORY_MESSAGE_CHARS = 2_000
# Speech length is a guess until the audio is made. Kokoro at speed 0.93 is about this fast.
SPEECH_CHARS_PER_SECOND = 19.0
# If the page never says the audio ended, it is over at its length plus this.
SPEECH_GRACE_SECONDS = 1.0
# A failed speech request with no audio sent is tried once more.
SPEECH_TRIES = 2

_SETUP = (
    "You are on a live voice call that the user started from a chat in the app mop. "
    "The chat so far follows. Messages are numbered."
)
# Long speech tells the engine it goes on this often, so the engine does not take it for noise.
STILL_SPEAKING_SECONDS = 10.0
# A failed transcription is tried once more. Then the words are lost.
TRANSCRIBE_TRIES = 2
# All tries together. The engine takes speech with no words for SPEECH_TIMEOUT as noise.
# Its watch restarts every STILL_SPEAKING_SECONDS during speech, so at an utterance's end
# it may have only the difference left. A margin stays for the rest of the delivery.
TRANSCRIBE_SECONDS = SPEECH_TIMEOUT - STILL_SPEAKING_SECONDS - 5.0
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


class ServerSpeaker:
    """Speech is made on the server and streamed to the page over the audio socket.

    A snippet ends when the page says it finished playing, or at its exact length plus
    a grace. See speech-output.md.
    """

    def __init__(self, audio_out: "asyncio.Queue[str | bytes]", voice: Voice, log: CallLog) -> None:
        self._audio_out = audio_out
        self._voice = voice
        self._log = log
        self._ended: dict[str, asyncio.Event] = {}

    def seconds(self, text: str) -> float:
        return round(0.3 + len(text) / SPEECH_CHARS_PER_SECOND, 3)

    def _announce(self, snippet: str, text: str, rate: int | None, error: str | None) -> None:
        message = {"type": "say", "snippet": snippet, "text": text, "rate": rate, "error": error}
        self._audio_out.put_nowait(json.dumps(message, ensure_ascii=False))

    async def say(self, snippet: str, text: str) -> None:
        loop = asyncio.get_running_loop()
        words = speakable(text)
        if not words:
            # Only code or markup: nothing to say.
            return
        ended = self._ended[snippet] = asyncio.Event()
        began = loop.time()
        first: float | None = None
        samples = 0
        rate = 0
        marked = False
        errors: list[str] = []
        try:
            for _ in range(SPEECH_TRIES):
                try:
                    async with self._voice.speak(words) as speech:
                        rate = speech.rate
                        carry = b""
                        async for chunk in speech.chunks:
                            data = carry + chunk
                            # 16-bit samples: an odd byte waits for the next chunk.
                            whole = len(data) - len(data) % 2
                            carry = data[whole:]
                            if not whole:
                                continue
                            if first is None:
                                # Announced with its first audio, so a failure before
                                # any audio gives the page one announcement only.
                                self._announce(snippet, words, rate, None)
                                first = loop.time()
                            samples += whole // 2
                            self._audio_out.put_nowait(audio_frame(snippet, data[:whole]))
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    errors.append(f"{type(error).__name__}: {error}")
                    logger.warning("voice speech for %s failed: %s", snippet, errors[-1])
                    # Audio already sent would play twice. Only a request with none is retried.
                    if first is not None:
                        break
            if first is None:
                self._announce(snippet, words, None, errors[-1] if errors else "no audio")
                return
            # The page plays until this marker, even when the stream broke part-way.
            self._audio_out.put_nowait(audio_frame(snippet, b""))
            marked = True
            left = samples / rate - (loop.time() - first)
            try:
                await asyncio.wait_for(ended.wait(), max(left, 0.0) + SPEECH_GRACE_SECONDS)
            except TimeoutError:
                logger.info("voice snippet %s: the page did not report its end", snippet)
        finally:
            if first is not None and not marked:
                self._audio_out.put_nowait(audio_frame(snippet, b""))
            del self._ended[snippet]
            self._log.write(
                "speech",
                snippet=snippet,
                model=self._voice.model,
                first_audio_seconds=round(first - began, 3) if first is not None else None,
                audio_seconds=round(samples / rate, 2) if rate else None,
                errors=errors,
            )

    def spoken(self, snippet: str) -> None:
        """The page finished playing the snippet."""
        if snippet in self._ended:
            self._ended[snippet].set()
        else:
            logger.info("voice snippet %s: the page reported its end after the timeout", snippet)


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
        self._closed = False

    def feed(self, data: bytes) -> None:
        """Audio from the page: 16 kHz mono 16-bit PCM, in any size of piece."""
        if self._closed:
            return
        self._buffer += data
        while len(self._buffer) >= FRAME_BYTES:
            chunk = bytes(self._buffer[:FRAME_BYTES])
            del self._buffer[:FRAME_BYTES]
            event = self._segmenter.push(self._vad.score(chunk), chunk)
            if isinstance(event, Start):
                self._speech_frames = 0
                # Space may have started the engine's noise watch seconds ago.
                self._engine.speech_continues()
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
        began = time.monotonic()
        text: str | None = None
        number = self._clips.number()
        # Where the clip is saved. The save runs beside the words and may fail.
        clip = self._clips.path(number)
        errors: list[str] = []
        # Whatever fails here, the engine still hears of the utterance below.
        try:
            wav = wav_bytes(audio)
            # The clip is for later study. The words do not wait for the disk.
            self._keep(self._save_clip(wav, number))
            async with asyncio.timeout(TRANSCRIBE_SECONDS):
                for _ in range(TRANSCRIBE_TRIES):
                    try:
                        text = await self._transcriber(wav)
                        break
                    except Exception as error:
                        errors.append(f"{type(error).__name__}: {error}")
                        logger.warning("voice transcription failed: %s", errors[-1])
        except TimeoutError:
            errors.append(f"no transcript in {TRANSCRIBE_SECONDS:.0f} s")
            logger.warning("voice transcription failed: %s", errors[-1])
        except Exception as error:
            errors.append(f"{type(error).__name__}: {error}")
            logger.exception("voice utterance could not be heard")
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
        # The user is speaking again, or said more that is still being transcribed.
        # Roylance waits for that too.
        if self._segmenter.speaking or self._last is not asyncio.current_task():
            self._engine.speech_started()

    def _keep(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _save_clip(self, wav: bytes, number: int) -> None:
        try:
            await asyncio.to_thread(self._clips.save, wav, number)
        except Exception:
            logger.exception("voice clip %s could not be saved", number)

    def close(self) -> None:
        self._closed = True
        for task in list(self._tasks):
            task.cancel()


@dataclass
class Call:
    id: str
    session_id: str
    engine: Engine
    speaker: ServerSpeaker
    # Frames for the browser, in order.
    outbox: "asyncio.Queue[bytes]"
    log: CallLog
    hearing: Hearing
    # Messages for the page's audio socket: speech announcements (text) and audio (bytes).
    audio_out: "asyncio.Queue[str | bytes]"
    # Why the call ended. A stream that closes on its own keeps this one.
    reason: str = "The page closed the call's stream."
    ended: bool = False
    # The page opens one audio socket per call. A second one is refused.
    audio_taken: bool = False

    def end(self, reason: str) -> None:
        """End the call, and tell the browser why. The first reason stands."""
        if self.ended:
            return
        self.ended = True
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
    audio_out: asyncio.Queue[str | bytes] = asyncio.Queue()
    speaker = ServerSpeaker(
        audio_out,
        HttpVoice(
            settings.voice_tts_url,
            settings.voice_tts_model,
            settings.voice_tts_voice,
            settings.voice_tts_provider,
            settings.voice_tts_speed,
            settings.voice_tts_api_key,
        ),
        log,
    )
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
    return Call(call_id, session_id, engine, speaker, outbox, log, hearing, audio_out)
