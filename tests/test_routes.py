"""Integration tests for the session API routes (task 7.2).

Covers: POST /api/sessions, GET /api/sessions, GET /api/sessions/{id}/messages.
Uses httpx.AsyncClient against the real ASGI app with a per-test SQLite file so
rows created in one call are visible to subsequent calls within the same test.

Requirements: 1.3, 2.1, 2.2, 2.3, 2.4
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app.sqlite_dal import append_message


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    """Start the app via its ASGI lifespan, yield a client bound to it."""
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(db_file))

    from app.main import app

    receive_q: asyncio.Queue[dict] = asyncio.Queue()  # type: ignore[type-arg]
    send_q: asyncio.Queue[dict] = asyncio.Queue()  # type: ignore[type-arg]

    async def _receive() -> dict:  # type: ignore[return]
        return await receive_q.get()

    async def _send(msg: dict) -> None:  # type: ignore[type-arg]
        await send_q.put(msg)

    task = asyncio.ensure_future(
        app({"type": "lifespan", "asgi": {"version": "3.0"}}, _receive, _send)
    )
    await receive_q.put({"type": "lifespan.startup"})
    startup = await send_q.get()
    assert startup["type"] == "lifespan.startup.complete", startup

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as c:
        yield c

    await receive_q.put({"type": "lifespan.shutdown"})
    shutdown = await send_q.get()
    assert shutdown["type"] == "lifespan.shutdown.complete", shutdown
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


# ---------------------------------------------------------------------------
# POST /api/sessions
# ---------------------------------------------------------------------------


async def test_create_session_returns_session_fields(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/sessions", json={})
    assert resp.status_code == 200
    body = resp.json()
    assert "id" in body
    assert "title" in body
    assert "created_at" in body
    assert "updated_at" in body
    assert "sdk_session_id" not in body


async def test_create_session_with_title(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/sessions", json={"title": "My Session"})
    assert resp.status_code == 200
    assert resp.json()["title"] == "My Session"


# ---------------------------------------------------------------------------
# GET /api/sessions
# ---------------------------------------------------------------------------


async def test_list_sessions_includes_created_session(client: httpx.AsyncClient) -> None:
    session_id = (await client.post("/api/sessions", json={})).json()["id"]

    resp = await client.get("/api/sessions")
    assert resp.status_code == 200
    ids = [s["id"] for s in resp.json()["sessions"]]
    assert session_id in ids


async def test_list_sessions_ordered_most_recent_first(client: httpx.AsyncClient) -> None:
    id1 = (await client.post("/api/sessions", json={})).json()["id"]
    await asyncio.sleep(0.005)  # ensure distinct updated_at timestamps
    id2 = (await client.post("/api/sessions", json={})).json()["id"]

    ids = [s["id"] for s in (await client.get("/api/sessions")).json()["sessions"]]
    assert ids.index(id2) < ids.index(id1)


# ---------------------------------------------------------------------------
# GET /api/sessions/{id}/messages
# ---------------------------------------------------------------------------


async def test_get_messages_empty_for_new_session(client: httpx.AsyncClient) -> None:
    session_id = (await client.post("/api/sessions", json={})).json()["id"]
    resp = await client.get(f"/api/sessions/{session_id}/messages")
    assert resp.status_code == 200
    assert resp.json() == {"messages": []}


async def test_get_messages_returns_404_for_unknown_id(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/sessions/does-not-exist/messages")
    assert resp.status_code == 404


async def test_get_model_reports_backend_and_models(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/model")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backend"] == "claude_code"
    # ANTHROPIC_MODEL is unset in this fixture, so the SDK picks the model.
    assert body["model"] == "CLI default"
    assert body["ally_model"] == "claude-haiku-4-5-20251001"


# ---------------------------------------------------------------------------
# GET /api/search
# ---------------------------------------------------------------------------


async def _add_texts(db_file: Path, session_id: str, texts: list[str]) -> None:
    for text in texts:
        await append_message(
            db_file,
            session_id=session_id,
            role="user",
            kind="text",
            content_json=json.dumps({"text": text}),
        )


async def test_search_returns_hits_in_the_documented_shape(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    session = (await client.post("/api/sessions", json={"title": "Fruit"})).json()
    await _add_texts(tmp_path / "test.db", session["id"], ["I like Apples a lot"])

    resp = await client.get("/api/search", params={"q": "  apple  "})
    assert resp.status_code == 200
    [hit] = resp.json()["results"]
    assert set(hit) == {
        "session_id",
        "session_title",
        "ord",
        "role",
        "created_at",
        "snippet",
        "match_start",
        "match_end",
    }
    assert hit["session_id"] == session["id"]
    assert hit["session_title"] == "Fruit"
    assert hit["role"] == "user"
    assert hit["snippet"][hit["match_start"] : hit["match_end"]] == "Apple"


async def test_search_ignores_queries_under_two_chars(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    session = (await client.post("/api/sessions", json={})).json()
    await _add_texts(tmp_path / "test.db", session["id"], ["a b c"])

    for q in ["", "a", " a ", "   "]:
        resp = await client.get("/api/search", params={"q": q})
        assert resp.status_code == 200
        assert resp.json() == {"results": []}
    assert (await client.get("/api/search")).json() == {"results": []}


async def test_search_clamps_limit(client: httpx.AsyncClient, tmp_path: Path) -> None:
    session = (await client.post("/api/sessions", json={})).json()
    await _add_texts(tmp_path / "test.db", session["id"], [f"hit {i}" for i in range(105)])

    async def count(limit: int) -> int:
        resp = await client.get("/api/search", params={"q": "hit", "limit": limit})
        assert resp.status_code == 200
        return len(resp.json()["results"])

    assert await count(0) == 1
    assert await count(-5) == 1
    assert await count(3) == 3
    assert await count(1000) == 100
    default = await client.get("/api/search", params={"q": "hit"})
    assert len(default.json()["results"]) == 50


# ----- rename and delete -----


async def test_rename_session_trims_and_persists(client: httpx.AsyncClient) -> None:
    created = (await client.post("/api/sessions", json={})).json()

    resp = await client.patch(f"/api/sessions/{created['id']}", json={"title": "  Tide tables  "})

    assert resp.status_code == 200
    assert resp.json()["title"] == "Tide tables"
    listed = (await client.get("/api/sessions")).json()["sessions"]
    assert [s["title"] for s in listed if s["id"] == created["id"]] == ["Tide tables"]


@pytest.mark.parametrize("title", ["", "   ", "x" * 121])
async def test_rename_session_rejects_bad_titles(client: httpx.AsyncClient, title: str) -> None:
    created = (await client.post("/api/sessions", json={})).json()
    resp = await client.patch(f"/api/sessions/{created['id']}", json={"title": title})
    assert resp.status_code == 422


async def test_rename_and_delete_unknown_session_are_404(client: httpx.AsyncClient) -> None:
    assert (await client.patch("/api/sessions/nope", json={"title": "x"})).status_code == 404
    assert (await client.delete("/api/sessions/nope")).status_code == 404


async def test_delete_session_removes_it_and_its_messages(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from app.sqlite_dal import list_messages

    db = tmp_path / "test.db"
    keep = (await client.post("/api/sessions", json={"title": "keep"})).json()["id"]
    gone = (await client.post("/api/sessions", json={"title": "gone"})).json()["id"]
    for sid in (keep, gone):
        await append_message(
            db, session_id=sid, role="user", kind="text", content_json='{"text": "hi"}'
        )

    resp = await client.delete(f"/api/sessions/{gone}")

    assert resp.status_code == 204
    assert resp.content == b""
    ids = [s["id"] for s in (await client.get("/api/sessions")).json()["sessions"]]
    assert ids == [keep]
    assert await list_messages(db, gone) == []
    assert len(await list_messages(db, keep)) == 1
    assert (await client.get(f"/api/sessions/{gone}/messages")).status_code == 404


async def test_delete_session_refused_while_a_turn_runs(client: httpx.AsyncClient) -> None:
    from app.main import app

    sid = (await client.post("/api/sessions", json={})).json()["id"]
    lock = asyncio.Lock()
    await lock.acquire()
    app.state.session_locks[sid] = lock
    try:
        resp = await client.delete(f"/api/sessions/{sid}")
    finally:
        lock.release()

    assert resp.status_code == 409
    assert (await client.get(f"/api/sessions/{sid}/messages")).status_code == 200
