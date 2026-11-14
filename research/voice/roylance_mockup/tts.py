"""Speech clips from Piper, a local text-to-speech program."""

from __future__ import annotations

import hashlib
import re
import subprocess
import wave
from pathlib import Path

from .engine import Clip

HERE = Path(__file__).parent
VOICES = {"roylance": "en_GB-alan-medium", "user": "en_US-amy-medium"}
# Piper's length scale. Below 1 is faster speech.
# Roylance is 20% faster than 0.82, picked by ear on the live models page.
PACE = {"roylance": 0.683, "user": 1.0}
# Roylance's pace choices: the base, then 10% to 40% faster speech.
SPEEDUPS = (0, 10, 20, 30, 40)


def faster(speedup: int) -> float:
    """Roylance's length scale for speech this many percent faster than the base."""
    return round(PACE["roylance"] / (1 + speedup / 100), 3)


PIPER = ["uv", "run", "--no-project", "--with", "piper-tts", "python", "-m"]


def spoken_form(text: str) -> str:
    """Rewrite file names so the voice reads them the way a person would."""
    text = re.sub(r"(\w+)\.py\b", r"\1 dot pie", text)
    return text.replace("OpenAI", "open A I")


class PiperSpeaker:
    """Render each clip once and keep it in `audio/`."""

    def __init__(self, roylance_pace: float = PACE["roylance"]) -> None:
        self.pace = {**PACE, "roylance": roylance_pace}
        self.paths: dict[str, Path] = {}
        self.voices = HERE / "voices"
        self.audio = HERE / "audio"
        self.voices.mkdir(exist_ok=True)
        self.audio.mkdir(exist_ok=True)

    def clip(self, voice: str, text: str) -> Clip:
        model = VOICES[voice]
        digest = hashlib.sha1(f"{model}|{self.pace[voice]}|{text}".encode()).hexdigest()
        clip_id = f"{voice}-{digest[:10]}"
        path = self.audio / f"{clip_id}.wav"
        if not path.exists():
            self._render(model, self.pace[voice], text, path)
        self.paths[clip_id] = path
        with wave.open(str(path)) as audio:
            return Clip(clip_id, round(audio.getnframes() / audio.getframerate(), 3))

    def _render(self, model: str, pace: float, text: str, path: Path) -> None:
        if not (self.voices / f"{model}.onnx").exists():
            subprocess.run(
                [*PIPER, "piper.download_voices", model],
                cwd=self.voices,
                check=True,
                capture_output=True,
            )
        subprocess.run(
            [
                *PIPER,
                "piper",
                "-m",
                str(self.voices / f"{model}.onnx"),
                "-f",
                str(path),
                "--length-scale",
                str(pace),
            ],
            input=spoken_form(text).encode(),
            check=True,
            capture_output=True,
        )
