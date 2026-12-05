import asyncio
import contextlib
import json
from pathlib import Path

import aiosqlite
import pytest

from app.sqlite_dal import (
    Kind,
    MessageRow,
    Role,
    SessionRow,
    append_message,
    create_session,
    get_session,
    init_db,
    list_messages,
    list_sessions,
    search_messages,
    touch_session,
    update_session_sdk_id,
)


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await init_db(path)
    return path


async def test_init_db_is_idempotent_and_creates_schema(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    await init_db(path)
    await init_db(path)  # must not raise on second call

    async with aiosqlite.connect(path) as conn:
        cursor = await conn.execute("PRAGMA journal_mode")
        row = await cursor.fetchone()
        assert row is not None
        assert row[0] == "wal"

        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        tables = [r[0] for r in await cursor.fetchall()]
        assert "sessions" in tables
        assert "messages" in tables

        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        )
        indexes = {r[0] for r in await cursor.fetchall()}
        assert "idx_messages_session" in indexes
        assert "idx_sessions_updated" in indexes


async def test_create_and_get_session(db_path: Path) -> None:
    session = await create_session(db_path, title="hello")
    assert isinstance(session, SessionRow)
    assert session.title == "hello"
    assert session.sdk_session_id is None
    assert session.created_at == session.updated_at

    fetched = await get_session(db_path, session.id)
    assert fetched == session


async def test_get_unknown_session_returns_none(db_path: Path) -> None:
    assert await get_session(db_path, "no-such-id") is None


async def test_list_sessions_orders_by_updated_at_desc(db_path: Path) -> None:
    first = await create_session(db_path, title="a")
    await asyncio.sleep(0.005)
    second = await create_session(db_path, title="b")

    listed = await list_sessions(db_path)
    assert [s.id for s in listed] == [second.id, first.id]

    await asyncio.sleep(0.005)
    await touch_session(db_path, first.id)
    listed = await list_sessions(db_path)
    assert listed[0].id == first.id


async def test_update_session_sdk_id_persists(db_path: Path) -> None:
    session = await create_session(db_path, title=None)
    await update_session_sdk_id(db_path, session.id, "sdk-abc")

    fetched = await get_session(db_path, session.id)
    assert fetched is not None
    assert fetched.sdk_session_id == "sdk-abc"


async def test_append_and_list_messages_in_order(db_path: Path) -> None:
    session = await create_session(db_path, title="t")

    m1 = await append_message(
        db_path,
        session_id=session.id,
        role="user",
        kind="text",
        content_json=json.dumps({"text": "hi"}),
    )
    m2 = await append_message(
        db_path,
        session_id=session.id,
        role="assistant",
        kind="text",
        content_json=json.dumps({"text": "hello"}),
    )
    m3 = await append_message(
        db_path,
        session_id=session.id,
        role="assistant",
        kind="tool_call",
        content_json=json.dumps({"id": "t1", "name": "echo", "input": {}}),
    )
    m4 = await append_message(
        db_path,
        session_id=session.id,
        role="assistant",
        kind="tool_result",
        content_json=json.dumps({"tool_use_id": "t1", "output": "x", "is_error": False}),
    )
    m5 = await append_message(
        db_path,
        session_id=session.id,
        role="assistant",
        kind="error",
        content_json=json.dumps({"message": "boom"}),
    )

    assert m1.ord < m2.ord < m3.ord < m4.ord < m5.ord
    msgs = await list_messages(db_path, session.id)
    assert [m.ord for m in msgs] == [m1.ord, m2.ord, m3.ord, m4.ord, m5.ord]
    assert all(isinstance(m, MessageRow) for m in msgs)
    assert msgs[2].kind == "tool_call"
    assert msgs[4].kind == "error"


async def test_messages_for_unknown_session_is_empty(db_path: Path) -> None:
    assert await list_messages(db_path, "no-such-id") == []


async def test_append_message_rejects_invalid_kind(db_path: Path) -> None:
    session = await create_session(db_path, title=None)
    with pytest.raises(aiosqlite.IntegrityError):
        await append_message(
            db_path,
            session_id=session.id,
            role="user",
            kind="garbage",  # type: ignore[arg-type]
            content_json="{}",
        )


# ---------------------------------------------------------------------------
# search_messages
# ---------------------------------------------------------------------------


async def _text(db_path: Path, session_id: str, text: str, role: Role = "user") -> int:
    row = await append_message(
        db_path,
        session_id=session_id,
        role=role,
        kind="text",
        content_json=json.dumps({"text": text}),
    )
    return row.ord


async def test_search_is_case_insensitive_and_joins_the_title(db_path: Path) -> None:
    session = await create_session(db_path, title="Chat A")
    ord_ = await _text(db_path, session.id, "The Quick Brown Fox", role="assistant")

    [hit] = await search_messages(db_path, "quick BROWN")
    assert (hit.session_id, hit.session_title, hit.ord, hit.role) == (
        session.id,
        "Chat A",
        ord_,
        "assistant",
    )
    assert hit.snippet == "The Quick Brown Fox"
    assert hit.snippet[hit.match_start : hit.match_end] == "Quick Brown"


async def test_search_treats_like_wildcards_literally(db_path: Path) -> None:
    session = await create_session(db_path, title=None)
    await _text(db_path, session.id, "growth was 50% this year")
    await _text(db_path, session.id, "growth was 500 this year")
    await _text(db_path, session.id, "call snake_case here")
    await _text(db_path, session.id, "call snakeXcase here")
    await _text(db_path, session.id, "a C:\\temp path")
    await _text(db_path, session.id, "a C:temp path")

    async def snippets(query: str) -> list[str]:
        return [h.snippet for h in await search_messages(db_path, query)]

    assert await snippets("50%") == ["growth was 50% this year"]
    assert await snippets("%") == ["growth was 50% this year"]
    assert await snippets("e_c") == ["call snake_case here"]
    assert await snippets(":\\t") == ["a C:\\temp path"]


async def test_search_only_matches_text_rows(db_path: Path) -> None:
    session = await create_session(db_path, title=None)
    other: list[tuple[Kind, dict[str, object]]] = [
        ("tool_call", {"id": "t1", "name": "needle", "input": {"text": "needle"}}),
        ("tool_result", {"tool_use_id": "t1", "output": "needle", "is_error": False}),
        ("error", {"message": "needle"}),
    ]
    for kind, content in other:
        await append_message(
            db_path,
            session_id=session.id,
            role="assistant",
            kind=kind,
            content_json=json.dumps(content),
        )
    # The key "text" is in the JSON, not in the text. It must not match.
    await _text(db_path, session.id, "no match here")
    # A malformed row is skipped, not an error.
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute(
            "INSERT INTO messages (session_id, role, kind, content_json, created_at) "
            "VALUES (?, 'user', 'text', 'needle {not json', 'now')",
            (session.id,),
        )
        await conn.commit()

    assert await search_messages(db_path, "needle") == []
    assert await search_messages(db_path, "text") == []


async def test_search_is_newest_first_one_hit_per_message_and_limited(db_path: Path) -> None:
    a = await create_session(db_path, title="a")
    b = await create_session(db_path, title=None)
    ords = [
        await _text(db_path, a.id, "apple apple apple"),
        await _text(db_path, b.id, "an apple"),
        await _text(db_path, a.id, "no fruit"),
        await _text(db_path, b.id, "APPLE pie"),
    ]

    hits = await search_messages(db_path, "apple")
    assert [h.ord for h in hits] == [ords[3], ords[1], ords[0]]
    assert hits[0].session_title is None
    # The first occurrence is highlighted.
    assert (hits[2].match_start, hits[2].match_end) == (0, 5)

    limited = await search_messages(db_path, "apple", limit=2)
    assert [h.ord for h in limited] == [ords[3], ords[1]]


async def test_search_snippet_offsets_survive_collapsing(db_path: Path) -> None:
    session = await create_session(db_path, title=None)
    text = "日本語 " * 20 + "\n\n\t  Ünïcode   NEEDLE\n\n  🎉 tail " + "ß " * 60
    await _text(db_path, session.id, text)

    [hit] = await search_messages(db_path, "needle")
    assert hit.snippet[hit.match_start : hit.match_end] == "NEEDLE"
    assert "Ünïcode NEEDLE 🎉 tail" in hit.snippet
    assert hit.snippet.startswith("…")
    assert hit.snippet.endswith("…")


async def test_search_with_empty_query_returns_nothing(db_path: Path) -> None:
    session = await create_session(db_path, title=None)
    await _text(db_path, session.id, "anything")
    assert await search_messages(db_path, "") == []


async def test_a_call_cancelled_while_connecting_closes_its_connection(db_path: Path) -> None:
    # Hanging up a voice call cancels the agents' DAL calls, some mid-connect.
    # aiosqlite still opens the connection in its thread and drops it unclosed.
    import gc
    import warnings

    from app.sqlite_dal import get_session

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for _ in range(20):
            task = asyncio.ensure_future(get_session(db_path, "nope"))
            await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await asyncio.sleep(0.3)
        gc.collect()
    leaked = [w for w in caught if "unclosed database" in str(w.message)]
    assert leaked == []


async def test_a_call_cancelled_twice_while_connecting_closes_its_connection(
    db_path: Path,
) -> None:
    import gc
    import warnings

    from app.sqlite_dal import get_session

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for _ in range(20):
            task = asyncio.ensure_future(get_session(db_path, "nope"))
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await asyncio.sleep(0.3)
        gc.collect()
    leaked = [w for w in caught if "unclosed database" in str(w.message)]
    assert leaked == []
