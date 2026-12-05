"""Hear the user on the server: voice activity, utterances, saved clips.

See `specs/voice/speech-recognition.md`. The page streams 16 kHz mono 16-bit frames of
512 samples. Silero VAD scores each frame. The segmenter turns scores into the start and
the end of an utterance.
"""

import io
import logging
import threading
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime

logger = logging.getLogger(__name__)

RATE = 16_000
FRAME_SAMPLES = 512
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_SECONDS = FRAME_SAMPLES / RATE
# Silero VAD v6.2, MIT licence: https://github.com/snakers4/silero-vad
MODEL = Path(__file__).parent / "data" / "silero_vad.onnx"
# Silero reads the end of the previous frame with each frame.
_CONTEXT = 64
# A frame at or above this is speech. Below the lower one, it is silence.
SPEECH_SCORE = 0.5
SILENCE_SCORE = 0.35
# Speech starts after this much speech.
START_SECONDS = 0.25
# Audio kept from before the start, so the first word is not cut.
PRE_ROLL_SECONDS = 0.3
# An utterance this long ends as if silence came.
MAX_SECONDS = 300.0


def _frames(seconds: float) -> int:
    return max(1, round(seconds / FRAME_SECONDS))


class Vad:
    """Silero VAD. One instance for each stream: it keeps state between frames."""

    def __init__(self, model: Path = MODEL) -> None:
        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        self._session = onnxruntime.InferenceSession(str(model), options)
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT, dtype=np.float32)
        self._rate = np.array(RATE, dtype=np.int64)

    def score(self, frame: bytes) -> float:
        """The chance that the frame is speech. `frame` is 512 samples of 16-bit PCM."""
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768.0
        window = np.concatenate([self._context, samples])[np.newaxis, :]
        output, self._state = self._session.run(
            None, {"input": window, "state": self._state, "sr": self._rate}
        )
        self._context = samples[-_CONTEXT:]
        return float(output[0][0])


@dataclass(frozen=True)
class Start:
    """The user started to speak."""


@dataclass(frozen=True)
class End:
    """The utterance ended. `audio` is its 16-bit PCM, with the pre-roll."""

    audio: bytes


class Segmenter:
    """Turn frame scores into utterances. It has no model, so tests can script the scores."""

    def __init__(self, end_silence: float) -> None:
        self._start = _frames(START_SECONDS)
        self._end = _frames(end_silence)
        self._max = _frames(MAX_SECONDS)
        self._before: deque[bytes] = deque(maxlen=_frames(PRE_ROLL_SECONDS) + self._start)
        self._speech_run = 0
        self._silence_run = 0
        self._audio: list[bytes] | None = None

    @property
    def speaking(self) -> bool:
        return self._audio is not None

    def push(self, score: float, frame: bytes) -> Start | End | None:
        if self._audio is None:
            self._before.append(frame)
            self._speech_run = self._speech_run + 1 if score >= SPEECH_SCORE else 0
            if self._speech_run < self._start:
                return None
            self._audio = list(self._before)
            self._before.clear()
            self._speech_run = 0
            self._silence_run = 0
            return Start()
        self._audio.append(frame)
        self._silence_run = self._silence_run + 1 if score < SILENCE_SCORE else 0
        if self._silence_run < self._end and len(self._audio) < self._max:
            return None
        audio = b"".join(self._audio)
        self._audio = None
        return End(audio)


def wav_bytes(pcm: bytes) -> bytes:
    """16 kHz mono 16-bit PCM as a WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return out.getvalue()


# Every call's clips share one folder and one cap. Saves run in threads, one at a time.
_CLIPS_LOCK = threading.Lock()


class ClipStore:
    """Each utterance's audio, as `{log_dir}/{call}/{n}.wav`. Over the cap, the oldest go.

    `save` reads every clip's size, so callers run it in a thread, off the event loop.
    `number` is taken on the loop, so clips are numbered in the order they were spoken.
    """

    def __init__(self, log_dir: Path, call_id: str, max_bytes: int) -> None:
        self._root = log_dir
        self._dir = log_dir / call_id
        self._max = max_bytes
        self._count = 0

    def number(self) -> int:
        self._count += 1
        return self._count

    def path(self, number: int) -> Path | None:
        """Where clip `number` is saved, or None when no clips are saved."""
        return self._dir / f"{number}.wav" if self._max > 0 else None

    def save(self, wav: bytes, number: int | None = None) -> Path | None:
        path = self.path(number or self.number())
        if path is None:
            return None
        with _CLIPS_LOCK:
            try:
                self._dir.mkdir(parents=True, exist_ok=True)
                path.write_bytes(wav)
            except OSError as error:
                logger.warning("voice clip %s cannot be saved: %s", path, error)
                return None
            try:
                self._enforce_cap()
            except OSError as error:
                logger.warning("voice clip cap cannot be enforced: %s", error)
        return path if path.exists() else None

    def _enforce_cap(self) -> None:
        clips = sorted(self._root.glob("*/*.wav"), key=lambda p: p.stat().st_mtime_ns)
        total = sum(p.stat().st_size for p in clips)
        for clip in clips:
            if total <= self._max:
                return
            total -= clip.stat().st_size
            clip.unlink()
            if not any(clip.parent.iterdir()):
                clip.parent.rmdir()
