"""Make Roylance's speech on the server. See `specs/voice/speech-output.md`.

The speech endpoint is OpenAI-compatible (`/audio/speech`). It streams raw 16-bit mono
PCM. The sample rate is in the response's Content-Type.
"""

import re
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

import httpx

# A first byte takes about half a second. Longer means the request is stuck.
TIMEOUT_SECONDS = 20.0
# OpenRouter's PCM, when the Content-Type does not say.
DEFAULT_RATE = 24_000


def speakable(markdown: str) -> str:
    """Markdown is for the eye. Speech gets the words only."""
    text = re.sub(r"```[\s\S]*?(```|$)", " ", markdown)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_~|]", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def rate_of(content_type: str) -> int:
    """The sample rate from `audio/pcm;rate=24000;channels=1`."""
    found = re.search(r"rate=(\d+)", content_type)
    return int(found.group(1)) if found else DEFAULT_RATE


@dataclass(frozen=True)
class Speech:
    """One snippet's audio as it arrives: its rate, then its PCM chunks."""

    rate: int
    chunks: AsyncIterator[bytes]


class Voice(Protocol):
    model: str

    def speak(self, text: str) -> AbstractAsyncContextManager[Speech]: ...


class HttpVoice:
    """One streamed POST to the speech endpoint for each snippet."""

    def __init__(
        self,
        url: str,
        model: str,
        voice: str,
        provider: str,
        speed: float,
        api_key: str,
    ) -> None:
        self.model = model
        self._url = url
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._body: dict[str, object] = {
            "model": model,
            "response_format": "pcm",
            "speed": speed,
        }
        if voice:
            self._body["voice"] = voice
        if provider:
            # One provider, so the voice does not change during a call.
            self._body["provider"] = {"order": [provider], "allow_fallbacks": False}

    @asynccontextmanager
    async def speak(self, text: str) -> AsyncIterator[Speech]:
        """Open the request. Leaving the block closes it, so a cut snippet costs no more."""
        async with (
            httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client,
            client.stream(
                "POST", self._url, headers=self._headers, json={**self._body, "input": text}
            ) as response,
        ):
            if response.status_code != 200:
                body = (await response.aread()).decode(errors="replace")[:300]
                raise httpx.HTTPStatusError(
                    f"speech endpoint answered {response.status_code}: {body}",
                    request=response.request,
                    response=response,
                )
            content_type = response.headers.get("content-type", "")
            if not content_type.startswith("audio/"):
                raise ValueError(f"speech endpoint sent {content_type!r}, not audio")
            yield Speech(rate_of(content_type), response.aiter_bytes())


def audio_frame(snippet: str, pcm: bytes) -> bytes:
    """A binary socket message: the snippet id's length, the id, then PCM.

    No PCM means the snippet's audio is complete.
    """
    name = snippet.encode()
    return bytes([len(name)]) + name + pcm
