"""Storage layer for HTML blocks: rows, versions, limits, visibility, grants, backups."""

import asyncio
import gzip
import importlib.util
import json
import logging
import sqlite3
from pathlib import Path
from types import ModuleType

import aiosqlite
import pytest

from app import blocks, sqlite_dal
from app.blocks import BlockLimitError, BlockRow
from app.sqlite_dal import create_session, init_db

_REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await init_db(path)
    return path


@pytest.fixture
async def session_id(db_path: Path) -> str:
    return (await create_session(db_path, title="owner")).id


def _load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _REPO / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ----- schema -----


async def test_init_db_creates_block_tables(db_path: Path) -> None:
    await init_db(db_path)  # idempotent
    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in await cursor.fetchall()}
    assert {"blocks", "block_versions", "block_grants"} <= tables


# ----- round trip and versions -----


async def test_create_and_get_round_trip(db_path: Path, session_id: str) -> None:
    html = "<!doctype html><p>héllo ✓</p>"
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title=" Hi ", html=html)

    assert blocks.is_block_id(block.id)
    assert block.version == 1
    assert block.title == "Hi"
    assert block.starred is False
    assert await sqlite_dal.get_block(db_path, block.id) == block
    assert await sqlite_dal.get_block_html(db_path, block.id) == html


async def test_html_is_stored_zlib_compressed(db_path: Path, session_id: str) -> None:
    html = "<p>" + "a" * 5000 + "</p>"
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html=html)
    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute(
            "SELECT html_z FROM block_versions WHERE block_id = ?", (block.id,)
        )
        row = await cursor.fetchone()
    assert row is not None
    assert len(row[0]) < len(html)
    assert blocks.decompress(row[0]) == html


async def test_add_version_counts_up_and_keeps_old_versions(db_path: Path, session_id: str) -> None:
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html="v1")
    v2 = await sqlite_dal.add_block_version(db_path, block.id, html="v2")
    v3 = await sqlite_dal.add_block_version(db_path, block.id, html="v3", title="renamed")

    assert v2 is not None
    assert v2.version == 2
    assert v2.title == "t"
    assert v3 is not None
    assert v3.version == 3
    assert v3.title == "renamed"
    assert await sqlite_dal.get_block_html(db_path, block.id) == "v3"
    assert await sqlite_dal.get_block_html(db_path, block.id, 1) == "v1"
    assert await sqlite_dal.get_block_html(db_path, block.id, 2) == "v2"
    assert await sqlite_dal.get_block_html(db_path, block.id, 4) is None
    versions = await sqlite_dal.list_block_versions(db_path, block.id)
    assert [v.version for v in versions] == [1, 2, 3]


async def test_add_version_to_missing_block_returns_none(db_path: Path) -> None:
    assert await sqlite_dal.add_block_version(db_path, "0123456789ab", html="x") is None
    assert await sqlite_dal.get_block(db_path, "0123456789ab") is None
    assert await sqlite_dal.get_block_html(db_path, "0123456789ab") is None


async def test_list_blocks_newest_first(db_path: Path, session_id: str) -> None:
    a = await sqlite_dal.create_block(db_path, session_id=session_id, title="a", html="a")
    b = await sqlite_dal.create_block(db_path, session_id=session_id, title="b", html="b")
    assert [x.id for x in await sqlite_dal.list_blocks(db_path)] == [b.id, a.id]
    await sqlite_dal.add_block_version(db_path, a.id, html="a2")
    listed = await sqlite_dal.list_blocks(db_path)
    assert [x.id for x in listed] == [a.id, b.id]
    assert listed[0].version == 2


async def test_set_starred(db_path: Path, session_id: str) -> None:
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html="x")
    starred = await sqlite_dal.set_block_starred(db_path, block.id, True)
    assert starred is not None
    assert starred.starred is True
    unstarred = await sqlite_dal.set_block_starred(db_path, block.id, False)
    assert unstarred is not None
    assert unstarred.starred is False
    assert await sqlite_dal.set_block_starred(db_path, "0123456789ab", True) is None


async def test_deleting_session_orphans_block_and_drops_grants(
    db_path: Path, session_id: str
) -> None:
    other = (await create_session(db_path)).id
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html="x")
    await sqlite_dal.grant_block(db_path, other, block.id)
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("DELETE FROM sessions WHERE id IN (?, ?)", (session_id, other))
        await conn.commit()
    orphan = await sqlite_dal.get_block(db_path, block.id)
    assert orphan is not None
    assert orphan.session_id is None
    assert await sqlite_dal.granted_block_ids(db_path, other) == set()


# ----- limits -----


def test_title_limit() -> None:
    assert blocks.check_title("x" * 120) == "x" * 120
    with pytest.raises(BlockLimitError):
        blocks.check_title("x" * 121)
    with pytest.raises(BlockLimitError):
        blocks.check_title("   ")


def test_html_limit_counts_utf8_bytes() -> None:
    blocks.check_html("a" * blocks.MAX_HTML_BYTES)
    with pytest.raises(BlockLimitError):
        blocks.check_html("a" * (blocks.MAX_HTML_BYTES + 1))
    # Two bytes each in UTF-8: half as many characters fit.
    with pytest.raises(BlockLimitError):
        blocks.check_html("é" * (blocks.MAX_HTML_BYTES // 2 + 1))


def test_block_id_format() -> None:
    assert blocks.is_block_id(blocks.new_block_id())
    assert blocks.is_block_id("0123456789ab")
    for bad in ("0123456789AB", "0123456789a", "0123456789abc", "../etc/passw", ""):
        assert not blocks.is_block_id(bad)
        with pytest.raises(BlockLimitError):
            blocks.check_block_id(bad)


async def test_create_rejects_over_limit_without_writing(db_path: Path, session_id: str) -> None:
    with pytest.raises(BlockLimitError):
        await sqlite_dal.create_block(db_path, session_id=session_id, title="x" * 121, html="ok")
    with pytest.raises(BlockLimitError):
        await sqlite_dal.create_block(
            db_path, session_id=session_id, title="ok", html="a" * (blocks.MAX_HTML_BYTES + 1)
        )
    assert await sqlite_dal.list_blocks(db_path) == []


# ----- visibility and grants -----


def _row(session_id: str | None) -> BlockRow:
    return BlockRow(
        id="0123456789ab",
        title="t",
        session_id=session_id,
        starred=False,
        version=1,
        created_at="",
        updated_at="",
    )


def test_is_visible_rule() -> None:
    assert blocks.is_visible(_row("s1"), "s1", granted=False)
    assert not blocks.is_visible(_row("s1"), "s2", granted=False)
    assert blocks.is_visible(_row("s1"), "s2", granted=True)
    assert not blocks.is_visible(_row(None), "s2", granted=False)
    assert blocks.is_visible(_row(None), "s2", granted=True)


async def test_grant_and_revoke(db_path: Path, session_id: str) -> None:
    other = (await create_session(db_path)).id
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html="x")

    assert await sqlite_dal.block_visible_to(db_path, session_id, block)
    assert not await sqlite_dal.block_visible_to(db_path, other, block)

    await sqlite_dal.grant_block(db_path, other, block.id)
    await sqlite_dal.grant_block(db_path, other, block.id)  # idempotent
    assert await sqlite_dal.block_visible_to(db_path, other, block)
    assert await sqlite_dal.granted_block_ids(db_path, other) == {block.id}

    await sqlite_dal.revoke_block_grant(db_path, other, block.id)
    await sqlite_dal.revoke_block_grant(db_path, other, block.id)  # idempotent
    assert not await sqlite_dal.block_visible_to(db_path, other, block)


async def test_grant_to_missing_session_raises(db_path: Path, session_id: str) -> None:
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html="x")
    with pytest.raises(sqlite3.IntegrityError):
        await sqlite_dal.grant_block(db_path, "no-such-session", block.id)


# ----- backups -----


async def test_write_backup_writes_gzip_and_meta(
    db_path: Path, session_id: str, tmp_path: Path
) -> None:
    backup_dir = tmp_path / "backups"
    block = await sqlite_dal.create_block(
        db_path, session_id=session_id, title="T", html="<p>1</p>"
    )

    assert blocks.write_backup(backup_dir, block, 1, "<p>1</p>")

    gz_path, meta_path = blocks.backup_paths(backup_dir, block.id, 1)
    assert gz_path == backup_dir / block.id / "v1.html.gz"
    assert gzip.decompress(gz_path.read_bytes()).decode() == "<p>1</p>"
    meta = json.loads(meta_path.read_text())
    assert meta["id"] == block.id
    assert meta["title"] == "T"
    assert meta["session_id"] == session_id
    assert not list((backup_dir / block.id).glob("*.tmp"))


def test_write_backup_failure_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("x")
    with caplog.at_level(logging.ERROR, logger="app.blocks"):
        assert blocks.write_backup(not_a_dir, _row("s"), 1, "x") is False
    assert any("backup failed" in r.getMessage() for r in caplog.records)


# ----- restore script -----


async def test_restore_round_trip(db_path: Path, session_id: str, tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="Kept", html="v1")
    blocks.write_backup(backup_dir, block, 1, "v1")
    v2 = await sqlite_dal.add_block_version(db_path, block.id, html="v2", title="Renamed")
    assert v2 is not None
    blocks.write_backup(backup_dir, v2, 2, "v2")
    # A stray directory and a block without meta.json.
    (backup_dir / "not-a-block").mkdir()
    bare = backup_dir / "aaaaaaaaaaaa"
    bare.mkdir()
    (bare / "v1.html.gz").write_bytes(gzip.compress(b"bare"))

    restore = _load_script("restore_blocks")
    fresh = tmp_path / "fresh.db"
    # The script calls asyncio.run, so it runs off the test's event loop.
    summary = await asyncio.to_thread(restore.restore, fresh, backup_dir)

    assert (summary.blocks, summary.versions, summary.skipped) == (2, 3, 1)
    restored = await sqlite_dal.get_block(fresh, block.id)
    assert restored is not None
    assert restored.title == "Renamed"
    assert restored.version == 2
    # The owning session does not exist in the fresh database.
    assert restored.session_id is None
    assert await sqlite_dal.get_block_html(fresh, block.id, 1) == "v1"
    assert await sqlite_dal.get_block_html(fresh, block.id, 2) == "v2"
    bare_row = await sqlite_dal.get_block(fresh, "aaaaaaaaaaaa")
    assert bare_row is not None
    assert bare_row.title == "aaaaaaaaaaaa"

    again = await asyncio.to_thread(restore.restore, fresh, backup_dir)
    assert (again.blocks, again.versions) == (0, 0)


async def test_restore_keeps_session_when_it_exists(
    db_path: Path, session_id: str, tmp_path: Path
) -> None:
    backup_dir = tmp_path / "backups"
    block = await sqlite_dal.create_block(db_path, session_id=session_id, title="t", html="x")
    blocks.write_backup(backup_dir, block, 1, "x")
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute("DELETE FROM blocks")
        await conn.commit()

    restore = _load_script("restore_blocks")
    argv = ["--db", str(db_path), "--backup-dir", str(backup_dir)]
    assert await asyncio.to_thread(restore.main, argv) == 0
    restored = await sqlite_dal.get_block(db_path, block.id)
    assert restored is not None
    assert restored.session_id == session_id
