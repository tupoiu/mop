"""Probe OpenRouter's /audio/speech: time to first byte, chunking, format, cost.

Usage: uv run python research/voice/tts_probe/probe.py
Writes audio/*.wav (for listening) and results.jsonl next to this file.
"""

import json
import os
import time
import wave
from pathlib import Path

import httpx

HERE = Path(__file__).parent
URL = "https://openrouter.ai/api/v1/audio/speech"
KEY = os.environ["OPENROUTER_API_KEY"]
# Real Roylance lines from the 2026-12-01 calls.
TEXTS = {
    "short": "Okay, I hear you. Chat and a text agent are on it.",
    "medium": (
        "No, I don't know who your friend is, and I can't look up people in your life. "
        "The full reply is on screen, along with some ways I can still help."
    ),
    "long": (
        "Got it, it's a test. I said no when asked whether I know a name or your friend, "
        "and I didn't invent anything to fill the gap. The reply on screen lists what I "
        "can do instead: help with a message, a gift idea, or anything you tell me about them."
    ),
}


def probe(model: str, text_id: str, provider: str | None, **extra: object) -> dict[str, object]:
    body: dict[str, object] = {
        "model": model,
        "input": TEXTS[text_id],
        "response_format": "pcm",
        **extra,
    }
    if provider:
        body["provider"] = {"order": [provider], "allow_fallbacks": False}
    start = time.monotonic()
    chunks: list[tuple[float, int]] = []
    data = bytearray()
    with httpx.stream(
        "POST", URL, json=body, headers={"Authorization": f"Bearer {KEY}"}, timeout=60
    ) as r:
        headers = dict(r.headers)
        for chunk in r.iter_bytes():
            chunks.append((round(time.monotonic() - start, 3), len(chunk)))
            data += chunk
    total = time.monotonic() - start
    row: dict[str, object] = {
        "model": model,
        "provider": provider,
        "text": text_id,
        "chars": len(TEXTS[text_id]),
        "extra": extra,
        "status": r.status_code,
        "content_type": headers.get("content-type"),
        "transfer_encoding": headers.get("transfer-encoding"),
        "headers": {k: v for k, v in headers.items() if k.startswith(("x-", "openrouter"))},
        "ttfb": chunks[0][0] if chunks else None,
        "total": round(total, 3),
        "chunks": len(chunks),
        "chunk_times": chunks[:8] + ([("...", 0)] if len(chunks) > 8 else []) + chunks[-2:],
        "bytes": len(data),
        # When half the audio had arrived: early means the body came at once.
        "half_at": next((t for t, _ in _cumulative(chunks) if _ >= len(data) / 2), None),
    }
    if r.status_code != 200 or not headers.get("content-type", "").startswith("audio"):
        row["body"] = data[:600].decode(errors="replace")
        return row
    # 16-bit mono: the audio length at the sample rate we guess.
    row["seconds_at_24k"] = round(len(data) / 2 / 24000, 2)
    name = f"{model.split('/')[1]}_{(provider or 'any').replace('/', '-')}_{text_id}.pcm"
    (HERE / "audio").mkdir(exist_ok=True)
    (HERE / "audio" / name).write_bytes(data)
    return row


def _cumulative(chunks: list[tuple[float, int]]) -> list[tuple[float, int]]:
    total = 0
    out = []
    for t, n in chunks:
        total += n
        out.append((t, total))
    return out


def to_wav(pcm: Path, rate: int) -> None:
    with wave.open(str(pcm.with_suffix(".wav")), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.read_bytes())


if __name__ == "__main__":
    import sys

    runs = json.loads(sys.argv[1])
    with (HERE / "results.jsonl").open("a") as out:
        for run in runs:
            row = probe(**run)
            print(json.dumps(row))
            out.write(json.dumps(row) + "\n")
