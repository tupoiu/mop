#!/usr/bin/env python3
"""Print a second-by-second timeline of the words in an audio file, as CSV.

Each line is one second of the audio: its time and the words that start in it.
A second with no word start is "-". Whisper runs locally, so it costs nothing.

    uv run --no-project --python 3.13 --with faster-whisper \
        python scripts/wav_timeline.py call.wav

--no-project keeps uv off the project venv. Without it, --python rebuilds that venv.

The transcript is rough. The timeline is for seeing gaps and how long things take.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

WHISPER_RATE = 16_000


def samples(path: Path) -> np.ndarray:
    """A 16-bit PCM WAV as mono float samples at Whisper's rate."""
    with wave.open(str(path)) as audio:
        if audio.getsampwidth() != 2:
            raise SystemExit(f"{path}: only 16-bit PCM WAV is read")
        rate, channels = audio.getframerate(), audio.getnchannels()
        pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype=np.int16)
    mono = pcm.reshape(-1, channels).mean(axis=1) / 32768.0
    at = np.arange(0, len(mono) / rate, 1 / WHISPER_RATE)
    return np.interp(at, np.arange(len(mono)) / rate, mono).astype(np.float32)


def timeline(path: Path, model_size: str) -> list[list[str]]:
    audio = samples(path)
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    # The VAD filter cuts silence before Whisper sees it. Word times stay correct.
    segments, _ = model.transcribe(audio, word_timestamps=True, vad_filter=True)
    seconds: list[list[str]] = [[] for _ in range(math.ceil(len(audio) / WHISPER_RATE) + 1)]
    for segment in segments:
        for word in segment.words or []:
            second = min(int(word.start), len(seconds) - 1)
            seconds[second].append(word.word.strip())
    return seconds


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("audio", type=Path, help="A WAV file")
    parser.add_argument("--model", default="base.en", help="The Whisper model size")
    args = parser.parse_args()
    out = csv.writer(sys.stdout, lineterminator="\n")
    for second, words in enumerate(timeline(args.audio, args.model)):
        out.writerow([f"{second // 60:02d}:{second % 60:02d}", " ".join(words) or "-"])


if __name__ == "__main__":
    main()
