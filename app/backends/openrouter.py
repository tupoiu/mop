"""OpenRouter backend: streaming chat completions, text only.

No tool use — see `specs/pluggable-backends/spec.md`. OpenRouter keeps no
conversation state, so every turn replays the stored transcript.
"""

import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, TypedDict

import httpx

from app.backends.base import DEFAULT_WEB, AssistantText, BackendEvent, Completed, Delta, WebAccess
from app.config import Settings
from app.db import MessageRow, Role, message_text
from app.tools._context import ToolContext

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
# Bound replay cost the same way the ally transcript is bounded.
_HISTORY_MESSAGE_CAP = 60


class _ChatMessage(TypedDict):
    role: Role
    content: str


def build_messages(history: list[MessageRow], prompt: str) -> list[_ChatMessage]:
    """Replay the stored transcript as OpenAI-style chat messages.

    Tool rows are dropped (this backend is text only). ``prompt`` is appended
    only when the history does not already end with it — the caller persists
    the user message before the turn starts.
    """
    messages: list[_ChatMessage] = [
        _ChatMessage(role=row.role, content=message_text(row))
        for row in history
        if row.kind == "text" and message_text(row).strip()
    ][-_HISTORY_MESSAGE_CAP:]
    if not messages or messages[-1] != _ChatMessage(role="user", content=prompt):
        messages.append(_ChatMessage(role="user", content=prompt))
    return messages


def _parse_sse_line(line: str) -> dict[str, Any] | None:
    """Return the JSON payload of a ``data:`` line, or None to skip it."""
    if not line.startswith("data:"):
        return None
    data = line[len("data:") :].strip()
    if not data or data == "[DONE]":
        return None
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError:
        logger.debug("skipping unparseable OpenRouter SSE line: %r", line)
        return None
    return parsed if isinstance(parsed, dict) else None


class OpenRouterBackend:
    name = "openrouter"

    def get_model(self, settings: Settings) -> str:
        return settings.openrouter_model

    def _headers(self, settings: Settings) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {settings.openrouter_api_key}",
            "Content-Type": "application/json",
        }

    async def stream(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
        web: WebAccess = DEFAULT_WEB,
        tool_context: ToolContext | None = None,
    ) -> AsyncGenerator[BackendEvent, None]:
        # Text only: no tools are offered, so ``web`` and ``tool_context`` are ignored.
        body = {
            "model": settings.openrouter_model,
            "messages": build_messages(history, prompt),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        chunks: list[str] = []
        completion_id = resume_id or ""
        usage: dict[str, Any] = {}

        async with (
            httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client,
            client.stream(
                "POST",
                f"{settings.openrouter_base_url}/chat/completions",
                headers=self._headers(settings),
                json=body,
            ) as response,
        ):
            if response.status_code >= 400:
                detail = (await response.aread()).decode(errors="replace")[:500]
                raise RuntimeError(f"OpenRouter returned {response.status_code}: {detail}")
            async for line in response.aiter_lines():
                payload = _parse_sse_line(line)
                if payload is None:
                    continue
                if isinstance(payload.get("id"), str):
                    completion_id = payload["id"]
                if isinstance(payload.get("usage"), dict):
                    usage = payload["usage"]
                for choice in payload.get("choices") or []:
                    text = (choice.get("delta") or {}).get("content")
                    if isinstance(text, str) and text:
                        chunks.append(text)
                        yield Delta(text=text)

        full = "".join(chunks)
        if full:
            yield AssistantText(text=full)
        yield Completed(session_id=completion_id, usage=usage, is_error=False)

    async def complete(self, settings: Settings, *, prompt: str, model: str) -> str:
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
            response = await client.post(
                f"{settings.openrouter_base_url}/chat/completions",
                headers=self._headers(settings),
                json={
                    "model": model,
                    "messages": [_ChatMessage(role="user", content=prompt)],
                },
            )
            response.raise_for_status()
            payload = response.json()
        choices = payload.get("choices") or []
        if not choices:
            return ""
        content = (choices[0].get("message") or {}).get("content")
        return content if isinstance(content, str) else ""
