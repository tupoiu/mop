"""scripts/seed_demo_blocks.py: idempotent, and its rows match what the app persists."""

import asyncio
import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType

import pytest

from app import blocks, sqlite_dal
from app.tools import ToolContext
from app.tools.html_blocks import build_tools

_REPO = Path(__file__).resolve().parent.parent
_QUALIFIED = {
    "mcp__local__create_html_block",
    "mcp__local__update_html_block",
    "mcp__local__read_html_block",
}


def _load_seed() -> ModuleType:
    path = _REPO / "scripts" / "seed_demo_blocks.py"
    spec = importlib.util.spec_from_file_location("seed_demo_blocks", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def seed() -> ModuleType:
    return _load_seed()


@pytest.fixture
async def seeded(seed: ModuleType, tmp_path: Path) -> Path:
    db_path = tmp_path / "demo.db"
    # The script calls asyncio.run, so it runs off the test's event loop.
    inserted = await asyncio.to_thread(seed.seed, db_path, tmp_path / "backups")
    assert inserted == [seed.CHAT_BOIDS, seed.CHAT_TIMER]
    return db_path


async def _counts(db_path: Path) -> tuple[int, ...]:
    sessions = await sqlite_dal.list_sessions(db_path)
    messages = [m for s in sessions for m in await sqlite_dal.list_messages(db_path, s.id)]
    versions = [
        v
        for b in await sqlite_dal.list_blocks(db_path)
        for v in await sqlite_dal.list_block_versions(db_path, b.id)
    ]
    return len(sessions), len(messages), len(await sqlite_dal.list_blocks(db_path)), len(versions)


async def test_seed_is_idempotent(seed: ModuleType, seeded: Path, tmp_path: Path) -> None:
    before = await _counts(seeded)
    assert before[0] == 2
    assert before[2:] == (2, 3)

    again = await asyncio.to_thread(seed.seed, seeded, tmp_path / "backups")

    assert again == []
    assert await _counts(seeded) == before


async def test_blocks_versions_and_star(seed: ModuleType, seeded: Path, tmp_path: Path) -> None:
    boids = await sqlite_dal.get_block(seeded, seed.BOIDS_ID)
    timer = await sqlite_dal.get_block(seeded, seed.TIMER_ID)
    assert boids is not None
    assert timer is not None
    assert (boids.session_id, boids.version, boids.starred) == (seed.CHAT_BOIDS, 2, False)
    assert (timer.session_id, timer.version, timer.starred) == (seed.CHAT_TIMER, 1, True)
    # No grant: the access request in chat 2 is still pending.
    assert await sqlite_dal.granted_block_ids(seeded, seed.CHAT_TIMER) == set()
    for block_id, version in ((seed.BOIDS_ID, 1), (seed.BOIDS_ID, 2), (seed.TIMER_ID, 1)):
        assert (tmp_path / "backups" / block_id / f"v{version}.html.gz").is_file()


async def test_rows_match_persisted_shapes(seed: ModuleType, seeded: Path) -> None:
    for chat_id in (seed.CHAT_BOIDS, seed.CHAT_TIMER):
        rows = await sqlite_dal.list_messages(seeded, chat_id)
        assert rows[0].role == "user"
        assert rows[0].kind == "text"
        calls: dict[str, dict[str, object]] = {}
        for row in rows:
            content = json.loads(row.content_json)
            if row.kind == "text":
                assert set(content) == {"text"}
            elif row.kind == "tool_call":
                assert row.role == "assistant"
                assert set(content) == {"id", "name", "input"}
                assert content["name"] in _QUALIFIED
                calls[content["id"]] = content
            elif row.kind == "tool_result":
                assert row.role == "user"
                assert set(content) == {"tool_use_id", "output", "is_error"}
                assert content["tool_use_id"] in calls
                assert content["is_error"] is False
                output = json.loads(content["output"])
                assert "mop_block" in output or "mop_block_request" in output
            else:
                raise AssertionError(f"unexpected kind {row.kind}")


async def test_results_match_live_tool_output(
    seed: ModuleType, seeded: Path, tmp_path: Path
) -> None:
    """Chat 2's stored read result is what the real tool returns on the seeded data."""
    ctx = ToolContext(db_path=seeded, session_id=seed.CHAT_TIMER, blocks_backup_dir=tmp_path / "bk")
    read = {t.name: t for t in build_tools(ctx)}["read_html_block"]
    live = await read.handler({"block_id": seed.BOIDS_ID})

    rows = await sqlite_dal.list_messages(seeded, seed.CHAT_TIMER)
    stored = [json.loads(r.content_json) for r in rows if r.kind == "tool_result"]
    assert json.loads(stored[-1]["output"]) == json.loads(live["content"][0]["text"])

    boids_rows = await sqlite_dal.list_messages(seeded, seed.CHAT_BOIDS)
    results = [json.loads(r.content_json) for r in boids_rows if r.kind == "tool_result"]
    refs = [json.loads(r["output"])["mop_block"] for r in results]
    assert [(r["id"], r["version"], r["url"]) for r in refs] == [
        (seed.BOIDS_ID, 1, f"/b/{seed.BOIDS_ID}/v/1"),
        (seed.BOIDS_ID, 2, f"/b/{seed.BOIDS_ID}/v/2"),
    ]


async def test_stored_html_matches_tool_call_input(seed: ModuleType, seeded: Path) -> None:
    rows = await sqlite_dal.list_messages(seeded, seed.CHAT_BOIDS)
    inputs = [json.loads(r.content_json)["input"] for r in rows if r.kind == "tool_call"]
    assert await sqlite_dal.get_block_html(seeded, seed.BOIDS_ID, 1) == inputs[0]["html"]
    assert await sqlite_dal.get_block_html(seeded, seed.BOIDS_ID, 2) == inputs[1]["html"]


def test_demo_html_is_self_contained(seed: ModuleType) -> None:
    for chat in seed.demo_chats():
        for version in chat.block.versions:
            html = version.html
            blocks.check_html(html)
            assert html.lstrip().lower().startswith("<!doctype html>")
            # The block CSP blocks every remote load.
            assert not re.search(r"https?://|//[a-z]", html, re.IGNORECASE)
            assert not re.search(r"<(link|iframe|img)\b|\bsrc=|@import|fetch\(", html)
