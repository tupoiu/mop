"""The fast text agents' tools. Every one only reads."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import sqlite_dal
from app.voice import tools as voice_tools
from app.voice.tools import RESULT_CHARS, ChatTools


async def _say(db: Path, session_id: str, role: str, text: str) -> int:
    row = await sqlite_dal.append_message(
        db,
        session_id=session_id,
        role=role,  # type: ignore[arg-type]
        kind="text",
        content_json=json.dumps({"text": text}),
    )
    return row.ord


@pytest.fixture
async def db(tmp_path: Path) -> Path:
    path = tmp_path / "voice.db"
    await sqlite_dal.init_db(path)
    return path


async def test_search_finds_messages_in_this_chat_and_in_others(db: Path) -> None:
    here = await sqlite_dal.create_session(db, title="House jobs")
    other = await sqlite_dal.create_session(db, title="Heating")
    first = await _say(db, here.id, "user", "The boiler service is on 3 November.")
    second = await _say(db, other.id, "assistant", "Bleed the radiators before the boiler runs.")

    lines = (await ChatTools(db, here.id).run("search boiler")).splitlines()
    assert len(lines) == 2
    assert lines[0].startswith(f'#{second} in the chat "Heating", ')
    assert lines[0].endswith("assistant: Bleed the radiators before the boiler runs.")
    assert lines[1].startswith(f"#{first} in this chat, ")
    assert await ChatTools(db, here.id).run('search "no such words"') == "(no matches)"


async def test_message_reads_one_message_of_this_chat_in_full(db: Path) -> None:
    here = await sqlite_dal.create_session(db)
    other = await sqlite_dal.create_session(db)
    mine = await _say(db, here.id, "user", "x" * 3000)
    theirs = await _say(db, other.id, "user", "private to the other chat")

    tools = ChatTools(db, here.id)
    assert (await tools.run(f"message #{mine}")).endswith(": " + "x" * 3000)
    assert await tools.run(f"message {theirs}") == (
        f"error: this chat has no text message #{theirs}"
    )
    assert (await tools.run("message soon")).startswith("error: ValueError")


async def test_blocks_are_listed_and_read_only_when_the_chat_can_see_them(db: Path) -> None:
    here = await sqlite_dal.create_session(db)
    other = await sqlite_dal.create_session(db)
    mine = await sqlite_dal.create_block(
        db, session_id=here.id, title="Orders page", html="<h1>Orders</h1>"
    )
    theirs = await sqlite_dal.create_block(
        db, session_id=other.id, title="Secret page", html="<h1>Secret</h1>"
    )

    tools = ChatTools(db, here.id)
    assert await tools.run("blocks") == f'{mine.id}: "Orders page", version 1'
    assert await tools.run(f"block {mine.id}") == "<h1>Orders</h1>"
    assert await tools.run(f"block {theirs.id}") == (f"error: this chat has no block {theirs.id!r}")
    assert await ChatTools(db, other.id).run(f"block {mine.id}") == (
        f"error: this chat has no block {mine.id!r}"
    )


async def test_a_long_result_is_cut(db: Path) -> None:
    here = await sqlite_dal.create_session(db)
    block = await sqlite_dal.create_block(
        db, session_id=here.id, title="Big", html="y" * (RESULT_CHARS + 50)
    )
    result = await ChatTools(db, here.id).run(f"block {block.id}")
    assert result == "y" * RESULT_CHARS + "\n[cut: 50 more characters]"


async def test_an_unknown_command_lists_the_commands(db: Path) -> None:
    result = await ChatTools(db, "s1").run("rm -rf /")
    assert result.startswith("error: 'rm' is not a command. Use:\n- search WORDS")
    assert "fetch" not in result


async def test_fetch_is_offered_only_while_web_fetch_is_on(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []
    page = (
        f"Elephants {'filler ' * 200} In the wild they live about 60 years. {'filler ' * 200}"
        "In captivity the median lifespan is shorter."
    )

    async def fake_fetch(url: str) -> str:
        fetched.append(url)
        return page

    monkeypatch.setattr(voice_tools, "fetch_text", fake_fetch)

    off = ChatTools(db, "s1")
    assert (await off.run("fetch https://example.com")).startswith("error: 'fetch' is not")
    assert fetched == []

    on = ChatTools(db, "s1", web_fetch=True)
    assert "- fetch URL WORDS: read a public web page as text." in on.commands()
    assert (await on.run("fetch https://example.com")).startswith("Elephants filler filler")
    # With words, only the passages around them are shown. Any word counts.
    found = await on.run("fetch https://example.com lifespan wild captivity")
    assert "In the wild they live about 60 years." in found
    assert "In captivity the median lifespan is shorter." in found
    # The passage with more of the words comes first.
    assert found.index("median lifespan") < found.index("In the wild")
    assert len(found) < 1500
    assert await on.run("fetch https://example.com giraffes") == (
        "(the page does not contain 'giraffes')"
    )
    assert fetched == ["https://example.com"] * 3
