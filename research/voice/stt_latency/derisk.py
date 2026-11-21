"""De-risk cascaded speech recognition: time OpenRouter's transcription endpoint.

Renders a few utterances with Piper, posts each one as a whole clip, and prints
the time from the start of the upload to the transcript.

    uv run python research/voice/stt_latency/derisk.py [model ...]
"""

from __future__ import annotations

import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
VOICE = ROOT / "research/voice/roylance_mockup/voices/en_US-amy-medium.onnx"
PIPER = ["uv", "run", "--no-project", "--with", "piper-tts", "python", "-m", "piper"]
URL = "https://openrouter.ai/api/v1/audio/transcriptions"

CLIPS = {
    "short": "The interactive thing.",
    "args": "One way it should take args with dash dash JSON, "
    "and the other way should be a little interactive mode.",
    "names": "Send the mock-up to Priya Raman at 14 Elm Street, and tell Jordan it's ready.",
    "long": "Make it so that if nothing happens on screen, like a static image, the video "
    "speeds up two times, and if there is no audio it also speeds up two times, "
    "and you should be able to configure both of those in the interactive mode.",
}
MODELS = [
    "openai/whisper-large-v3-turbo",
    "openai/gpt-4o-mini-transcribe",
    "deepgram/nova-3",
    "nvidia/parakeet-tdt-0.6b-v3",
    "qwen/qwen3-asr-0.6b",
    "mistralai/voxtral-mini-transcribe",
]
REPEATS = 3


def api_key() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "OPENROUTER_API_KEY":
            return value.strip().strip("'\"")
    raise SystemExit("OPENROUTER_API_KEY is not in .env")


def render(name: str, text: str) -> Path:
    path = HERE / "audio" / f"{name}.wav"
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        subprocess.run(
            [*PIPER, "-m", str(VOICE), "-f", str(path)],
            input=text.encode(),
            check=True,
            capture_output=True,
        )
    return path


def seconds(path: Path) -> float:
    with wave.open(str(path)) as audio:
        return audio.getnframes() / audio.getframerate()


def transcribe(client: httpx.Client, model: str, path: Path) -> tuple[float, str]:
    start = time.perf_counter()
    response = client.post(
        URL,
        data={"model": model},
        files={"file": (path.name, path.read_bytes(), "audio/wav")},
    )
    elapsed = time.perf_counter() - start
    if response.status_code != 200:
        return elapsed, f"HTTP {response.status_code}: {response.text[:200]}"
    return elapsed, response.json().get("text", "").strip()


def main() -> None:
    models = sys.argv[1:] or MODELS
    clips = {name: render(name, text) for name, text in CLIPS.items()}
    headers = {"Authorization": f"Bearer {api_key()}"}
    with httpx.Client(headers=headers, timeout=60) as client:
        # Open the connection first, as a call's server would keep it open.
        client.get("https://openrouter.ai/api/v1/models?output_modalities=transcription")
        for model in models:
            print(f"\n## {model}")
            for name, path in clips.items():
                times, text = [], ""
                for _ in range(REPEATS):
                    elapsed, text = transcribe(client, model, path)
                    times.append(elapsed)
                print(
                    f"  {name:6} {seconds(path):4.1f}s audio  "
                    f"median {statistics.median(times):.2f}s  "
                    f"min {min(times):.2f}s  max {max(times):.2f}s"
                )
                print(f"         heard: {text}")


if __name__ == "__main__":
    main()
