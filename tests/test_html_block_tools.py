"""The HTML block tools, called through their handlers on a temp database."""

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import SdkMcpTool

from app import blocks, sqlite_dal, tools
from app.backends.claude_code import build_options
from app.config import Settings
from app.sqlite_dal import create_session, init_db
from app.tools import ToolContext
from app.tools.html_blocks import NOT_VISIBLE_MESSAGE, build_tools

BLOCK_TOOL_NAMES = [
    "create_html_block",
    "update_html_block",
    "list_html_blocks",
    "read_html_block",
]
QUALIFIED = [f"mcp__local__{name}" for name in BLOCK_TOOL_NAMES]


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await init_db(path)
    return path


@pytest.fixture
async def ctx(db_path: Path, tmp_path: Path) -> ToolContext:
    session = await create_session(db_path, title="mine")
    return ToolContext(
        db_path=db_path, session_id=session.id, blocks_backup_dir=tmp_path / "backups"
    )


@pytest.fixture
async def other_ctx(ctx: ToolContext) -> ToolContext:
    session = await create_session(ctx.db_path, title="other")
    return ToolContext(
        db_path=ctx.db_path, session_id=session.id, blocks_backup_dir=ctx.blocks_backup_dir
    )


def _tools(ctx: ToolContext) -> dict[str, SdkMcpTool[Any]]:
    return {t.name: t for t in build_tools(ctx)}


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[Any, bool]:
    result = await _tools(ctx)[name].handler(args)
    assert [c["type"] for c in result["content"]] == ["text"]
    return json.loads(result["content"][0]["text"]), result["is_error"]


async def _create(ctx: ToolContext, title: str = "Demo", html: str = "<p>1</p>") -> str:
    payload, is_error = await _call(ctx, "create_html_block", {"title": title, "html": html})
    assert not is_error, payload
    block_id: str = payload["mop_block"]["id"]
    return block_id


def test_build_tools_names(ctx: ToolContext) -> None:
    assert [t.name for t in build_tools(ctx)] == BLOCK_TOOL_NAMES


def test_block_tools_are_not_static() -> None:
    from app.tools import html_blocks

    assert not hasattr(html_blocks, "TOOLS")


# ----- create -----


async def test_create_returns_mop_block_and_writes_backup(ctx: ToolContext) -> None:
    payload, is_error = await _call(
        ctx, "create_html_block", {"title": "Clock", "html": "<p>tick</p>"}
    )

    assert is_error is False
    block_id = payload["mop_block"]["id"]
    assert payload == {
        "mop_block": {
            "id": block_id,
            "version": 1,
            "title": "Clock",
            "url": f"/b/{block_id}/v/1",
        }
    }
    block = await sqlite_dal.get_block(ctx.db_path, block_id)
    assert block is not None
    assert block.session_id == ctx.session_id
    assert (ctx.blocks_backup_dir / block_id / "v1.html.gz").is_file()
    assert (ctx.blocks_backup_dir / block_id / "meta.json").is_file()


@pytest.mark.parametrize(
    "args",
    [
        {"title": "x" * 121, "html": "<p></p>"},
        {"title": "", "html": "<p></p>"},
        {"title": "ok", "html": "a" * (blocks.MAX_HTML_BYTES + 1)},
        {"title": "ok"},
        {"html": "<p></p>", "title": 7},
    ],
)
async def test_create_limit_and_argument_errors_are_tool_errors(
    ctx: ToolContext, args: dict[str, Any]
) -> None:
    payload, is_error = await _call(ctx, "create_html_block", args)
    assert is_error is True
    assert isinstance(payload["error"], str)
    assert payload["error"]
    assert await sqlite_dal.list_blocks(ctx.db_path) == []


async def test_failed_backup_does_not_fail_create(
    ctx: ToolContext, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    broken = ToolContext(db_path=ctx.db_path, session_id=ctx.session_id, blocks_backup_dir=blocker)
    with caplog.at_level(logging.ERROR, logger="app.blocks"):
        payload, is_error = await _call(
            broken, "create_html_block", {"title": "t", "html": "<p></p>"}
        )
    assert is_error is False
    assert payload["mop_block"]["version"] == 1
    assert any("backup failed" in r.getMessage() for r in caplog.records)


# ----- update -----


async def test_update_own_block_adds_version(ctx: ToolContext) -> None:
    block_id = await _create(ctx)
    payload, is_error = await _call(
        ctx,
        "update_html_block",
        {"block_id": block_id, "html": "<p>2</p>", "title": "Demo 2"},
    )
    assert is_error is False
    assert payload == {
        "mop_block": {
            "id": block_id,
            "version": 2,
            "title": "Demo 2",
            "url": f"/b/{block_id}/v/2",
        }
    }
    assert await sqlite_dal.get_block_html(ctx.db_path, block_id) == "<p>2</p>"
    assert (ctx.blocks_backup_dir / block_id / "v2.html.gz").is_file()


@pytest.mark.parametrize(
    ("block_id", "fragment"),
    [("NOT-AN-ID", "12 lowercase hex"), ("0123456789ab", "no block")],
)
async def test_update_bad_or_missing_id_is_error(
    ctx: ToolContext, block_id: str, fragment: str
) -> None:
    payload, is_error = await _call(
        ctx, "update_html_block", {"block_id": block_id, "html": "<p></p>"}
    )
    assert is_error is True
    assert fragment in payload["error"]


async def test_update_over_limit_is_error(ctx: ToolContext) -> None:
    block_id = await _create(ctx)
    payload, is_error = await _call(
        ctx, "update_html_block", {"block_id": block_id, "html": "x", "title": "t" * 121}
    )
    assert is_error is True
    assert "title" in payload["error"]
    block = await sqlite_dal.get_block(ctx.db_path, block_id)
    assert block is not None
    assert block.version == 1


async def test_update_needs_ownership_or_grant(ctx: ToolContext, other_ctx: ToolContext) -> None:
    block_id = await _create(ctx)

    payload, is_error = await _call(
        other_ctx, "update_html_block", {"block_id": block_id, "html": "<p>x</p>"}
    )
    assert is_error is True
    assert "not visible" in payload["error"]
    assert await sqlite_dal.get_block_html(ctx.db_path, block_id) == "<p>1</p>"

    await sqlite_dal.grant_block(ctx.db_path, other_ctx.session_id, block_id)
    payload, is_error = await _call(
        other_ctx, "update_html_block", {"block_id": block_id, "html": "<p>x</p>"}
    )
    assert is_error is False
    assert payload["mop_block"]["version"] == 2
    owner = await sqlite_dal.get_block(ctx.db_path, block_id)
    assert owner is not None
    assert owner.session_id == ctx.session_id


# ----- read -----


async def test_read_own_block_returns_html(ctx: ToolContext) -> None:
    block_id = await _create(ctx, html="<p>body</p>")
    payload, is_error = await _call(ctx, "read_html_block", {"block_id": block_id})
    assert is_error is False
    assert payload == {"id": block_id, "title": "Demo", "version": 1, "html": "<p>body</p>"}
    assert "mop_block" not in payload


async def test_read_without_grant_returns_access_request(
    ctx: ToolContext, other_ctx: ToolContext
) -> None:
    block_id = await _create(ctx, title="Secret", html="<p>hidden</p>")

    payload, is_error = await _call(other_ctx, "read_html_block", {"block_id": block_id})
    assert is_error is False
    assert payload == {
        "mop_block_request": {"id": block_id, "title": "Secret"},
        "message": NOT_VISIBLE_MESSAGE,
    }

    await sqlite_dal.grant_block(ctx.db_path, other_ctx.session_id, block_id)
    payload, _ = await _call(other_ctx, "read_html_block", {"block_id": block_id})
    assert payload["html"] == "<p>hidden</p>"


async def test_read_missing_or_bad_id_is_error(ctx: ToolContext) -> None:
    for block_id in ("0123456789ab", "zz"):
        payload, is_error = await _call(ctx, "read_html_block", {"block_id": block_id})
        assert is_error is True
        assert payload["error"]


# ----- list -----


async def test_list_shows_own_granted_starred_and_recent_without_html(
    ctx: ToolContext, other_ctx: ToolContext
) -> None:
    own = await _create(ctx, title="own")
    granted = await _create(other_ctx, title="granted")
    starred = await _create(other_ctx, title="starred")
    hidden = await _create(other_ctx, title="hidden")
    await sqlite_dal.grant_block(ctx.db_path, ctx.session_id, granted)
    await sqlite_dal.set_block_starred(ctx.db_path, starred, True)
    # Push the older blocks out of the 10 most recent.
    recent = [await _create(other_ctx, title=f"recent {i}") for i in range(10)]

    payload, is_error = await _call(ctx, "list_html_blocks", {})
    assert is_error is False
    rows = {r["id"]: r for r in payload["blocks"]}

    assert set(rows) == {own, granted, starred, *recent}
    assert hidden not in rows
    assert rows[own]["visible"] is True
    assert rows[own]["own"] is True
    assert rows[granted]["visible"] is True
    assert rows[granted]["own"] is False
    assert rows[starred]["visible"] is False
    assert rows[starred]["starred"] is True
    assert rows[recent[0]]["visible"] is False
    for row in rows.values():
        assert set(row) == {
            "id",
            "title",
            "version",
            "starred",
            "own",
            "visible",
            "created_at",
            "updated_at",
        }
    assert "<p>" not in json.dumps(payload)


# ----- registry and backend wiring -----


def test_build_registry_without_context_is_static_registry() -> None:
    assert tools.build_registry(None) is tools.discover_tools()


def test_build_registry_with_context_adds_block_tools(ctx: ToolContext) -> None:
    registry = tools.build_registry(ctx)
    assert sorted(registry.allowed_tools) == sorted(["mcp__local__echo", *QUALIFIED])


def test_build_registry_skips_a_failing_builder(
    ctx: ToolContext, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_ctx: ToolContext) -> list[SdkMcpTool[Any]]:
        raise RuntimeError("boom")

    monkeypatch.setattr(tools, "_builders", lambda: (broken, build_tools))
    with caplog.at_level(logging.ERROR, logger="app.tools"):
        registry = tools.build_registry(ctx)
    assert set(QUALIFIED) <= set(registry.allowed_tools)
    assert any("failed" in r.getMessage() for r in caplog.records)


def _settings() -> Settings:
    return Settings(conversations_db_path=Path("/dev/null"), anthropic_model=None)


def test_build_options_lists_block_tools_only_with_context(ctx: ToolContext) -> None:
    with_ctx = build_options(_settings(), None, tool_context=ctx)
    without = build_options(_settings(), None)

    assert set(QUALIFIED) <= set(with_ctx.allowed_tools)
    assert not set(QUALIFIED) & set(without.allowed_tools)
    assert "mcp__local__echo" in without.allowed_tools


async def test_stream_turn_passes_tool_context_to_backend(
    db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent import stream_turn
    from app.ally import AllyAnalysis
    from app.backends import ClaudeCodeBackend
    from app.backends.base import Completed

    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="t", classification="Other")

    seen: list[Any] = []

    async def fake_stream(self: Any, settings: Any, **kwargs: Any) -> AsyncIterator[Any]:
        seen.append(kwargs["tool_context"])
        yield Completed(session_id="sdk")

    monkeypatch.setattr("app.ally.analyze", fake_analyze)
    monkeypatch.setattr(ClaudeCodeBackend, "stream", fake_stream)
    session = await create_session(db_path)
    settings = Settings(
        conversations_db_path=db_path,
        anthropic_model=None,
        blocks_backup_dir=tmp_path / "bk",
    )

    _ = [ev async for ev in stream_turn(settings, db_path, session, "hi")]

    assert seen == [
        ToolContext(db_path=db_path, session_id=session.id, blocks_backup_dir=tmp_path / "bk")
    ]
