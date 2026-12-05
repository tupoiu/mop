"""Turn an utterance's audio into text with an OpenAI-compatible transcription endpoint."""

from typing import Protocol

import httpx

# A transcription takes about a second. Longer means the request is stuck.
TIMEOUT_SECONDS = 30.0


class Transcriber(Protocol):
    async def __call__(self, wav: bytes) -> str: ...


class HttpTranscriber:
    """One multipart POST for each utterance."""

    def __init__(self, url: str, model: str, api_key: str) -> None:
        self.model = model
        self._url = url
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def __call__(self, wav: bytes) -> str:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(
                self._url,
                headers=self._headers,
                data={"model": self.model},
                files={"file": ("utterance.wav", wav, "audio/wav")},
            )
        response.raise_for_status()
        return str(response.json().get("text", "")).strip()
