"""A later chat turn must still reach the source of what an earlier turn quoted.

Two real turns through the message route, the stored history and the openrouter
backend. Only the provider and the web page are fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.ally import AllyAnalysis
from app.events import TopicClass
from tests.test_backends import _mock_transport, _sse

PAGE_URL = "https://en.wikipedia.org/wiki/Asian_elephant"
# Voice study 5b: the figure sat about 37,000 characters into an 88,000-character page.
SOURCE = (
    "About half of the global zoo elephant population is kept in European zoos, where "
    "they have less than half (18.9 years) the median life span of conspecifics "
    "(41.6 years) in protected populations in range countries."
)
PAGE = f"<html><body><p>{'w ' * 18_500}</p><p>{SOURCE}</p><p>{'w ' * 25_500}</p></body></html>"
QUOTE = "European zoo elephants live a median 18.9 years, against 41.6 in the wild."


def _read_url_call() -> bytes:
    call = {"index": 0, "id": "call_page", "type": "function"}
    call["function"] = {"name": "mcp__local__read_url", "arguments": json.dumps({"url": PAGE_URL})}
    return _sse(
        {"id": "gen-1", "choices": [{"delta": {"tool_calls": [call]}}]},
        {"id": "gen-1", "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )


def _reply(text: str) -> bytes:
    return _sse(
        {"id": "gen-2", "choices": [{"delta": {"content": text}}]},
        {"id": "gen-2", "choices": [{"delta": {}, "finish_reason": "stop"}]},
    )


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.test/api/v1")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("ALLY_CHECKINS", "off")

    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="Elephants", classification=TopicClass.OTHER)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)

    from app.main import app

    receive_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    send_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    task = asyncio.ensure_future(
        app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive_q.get, send_q.put)
    )
    await receive_q.put({"type": "lifespan.startup"})
    assert (await send_q.get())["type"] == "lifespan.startup.complete"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as c:
        yield c

    await receive_q.put({"type": "lifespan.shutdown"})
    assert (await send_q.get())["type"] == "lifespan.shutdown.complete"
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def _provider(monkeypatch: pytest.MonkeyPatch, *turns: bytes) -> list[dict[str, Any]]:
    """Answer the model's requests in order, and serve the page. Returns the model requests."""
    queue = list(turns)
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "en.wikipedia.org":
            return httpx.Response(200, text=PAGE, headers={"content-type": "text/html"})
        requests.append(json.loads(request.content))
        return httpx.Response(200, content=queue.pop(0))

    async def public(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr("app.tools.read_url._resolve", public)
    _mock_transport(monkeypatch, handler)
    return requests


async def _say(client: httpx.AsyncClient, session_id: str, text: str) -> None:
    body = {"content": text, "web_fetch": True}
    async with client.stream("POST", f"/api/sessions/{session_id}/messages", json=body) as resp:
        assert resp.status_code == 200
        await resp.aread()


@pytest.mark.xfail(strict=True, reason="Not fixed yet: the replay keeps only the page's start.")
async def test_a_later_turn_still_sees_the_source_of_a_quoted_fact(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # In study 5b, Chat could not find the figure on the next turn. It then told the
    # user the figure had come from memory.
    session_id = str((await client.post("/api/sessions", json={})).json()["id"])
    requests = _provider(monkeypatch, _read_url_call(), _reply(QUOTE), _reply("ok"))

    await _say(client, session_id, "How long do zoo elephants live? Look it up.")
    await _say(client, session_id, "Where did that number come from?")

    # Turn one read the whole page.
    [page] = [m for m in requests[1]["messages"] if m["role"] == "tool"]
    assert SOURCE in page["content"]
    # Turn two must still be able to see it.
    assert SOURCE in json.dumps(requests[2]["messages"], ensure_ascii=False)
