"""HTML block storage: blocks, their versions, cross-chat grants, and disk backups.

See ``specs/html-blocks/spec.md``. HTML is stored zlib-compressed. Every version
is also written to ``{backup_dir}/{id}/v{n}.html.gz`` next to a ``meta.json``.
"""

import gzip
import json
import logging
import os
import re
import secrets
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

import aiosqlite

logger = logging.getLogger(__name__)

MAX_HTML_BYTES = 512 * 1024
MAX_TITLE_CHARS = 120
# Blocks other than this chat's that list_html_blocks shows, besides starred ones.
RECENT_BLOCKS_LIMIT = 10

_ID_RE = re.compile(r"[0-9a-f]{12}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    session_id      TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    starred         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS block_versions (
    block_id        TEXT NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    html_z          BLOB NOT NULL,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (block_id, version)
);

CREATE TABLE IF NOT EXISTS block_grants (
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    block_id        TEXT NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (session_id, block_id)
);

CREATE INDEX IF NOT EXISTS idx_blocks_updated ON blocks(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_blocks_session ON blocks(session_id);
"""


class BlockLimitError(ValueError):
    """A title, HTML body or id breaks the block limits."""


@dataclass(frozen=True)
class BlockRow:
    id: str
    title: str
    session_id: str | None
    starred: bool
    version: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class BlockVersionRow:
    block_id: str
    version: int
    created_at: str


class BackupMeta(TypedDict):
    id: str
    title: str
    session_id: str | None
    created_at: str
    updated_at: str


def _now() -> str:
    return datetime.now(UTC).isoformat()


@asynccontextmanager
async def _connect(path: Path) -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA foreign_keys=ON")
        yield conn


# ---------------------------------------------------------------------------
# Ids, limits, compression
# ---------------------------------------------------------------------------


def new_block_id() -> str:
    return secrets.token_hex(6)


def is_block_id(value: str) -> bool:
    return _ID_RE.fullmatch(value) is not None


def check_block_id(value: str) -> str:
    if not is_block_id(value):
        raise BlockLimitError(f"block_id must be 12 lowercase hex characters, got {value!r}")
    return value


def check_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise BlockLimitError("title must not be empty")
    if len(title) > MAX_TITLE_CHARS:
        raise BlockLimitError(f"title is {len(title)} characters; the limit is {MAX_TITLE_CHARS}")
    return title


def check_html(html: str) -> str:
    size = len(html.encode("utf-8"))
    if size > MAX_HTML_BYTES:
        raise BlockLimitError(f"html is {size} bytes as UTF-8; the limit is {MAX_HTML_BYTES}")
    return html


def compress(html: str) -> bytes:
    return zlib.compress(html.encode("utf-8"))


def decompress(html_z: bytes) -> str:
    return zlib.decompress(html_z).decode("utf-8")


def version_url(block_id: str, version: int) -> str:
    return f"/b/{block_id}/v/{version}"


# ---------------------------------------------------------------------------
# Visibility
# ---------------------------------------------------------------------------


def is_visible(block: BlockRow, session_id: str, granted: bool) -> bool:
    """A chat sees its own blocks, and other blocks only through a grant."""
    return block.session_id == session_id or granted


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

# Every BlockRow query selects these columns, with the latest version number.
_BLOCK_COLUMNS = (
    "b.id, b.title, b.session_id, b.starred, "
    "(SELECT MAX(version) FROM block_versions WHERE block_id = b.id), "
    "b.created_at, b.updated_at"
)


def _block_row(r: aiosqlite.Row) -> BlockRow:
    return BlockRow(
        id=r[0],
        title=r[1],
        session_id=r[2],
        starred=bool(r[3]),
        version=r[4] or 0,
        created_at=r[5],
        updated_at=r[6],
    )


async def _insert_version(conn: aiosqlite.Connection, block_id: str, html: str, now: str) -> int:
    # One statement picks the next number, so concurrent updates cannot collide.
    cursor = await conn.execute(
        "INSERT INTO block_versions (block_id, version, html_z, created_at) "
        "SELECT ?, COALESCE(MAX(version), 0) + 1, ?, ? FROM block_versions WHERE block_id = ? "
        "RETURNING version",
        (block_id, compress(html), now, block_id),
    )
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("INSERT did not return a version")
    return int(row[0])


async def create_block(
    path: Path,
    *,
    session_id: str | None,
    title: str,
    html: str,
    block_id: str | None = None,
) -> BlockRow:
    """Store a new block with its version 1."""
    title = check_title(title)
    check_html(html)
    block_id = check_block_id(block_id) if block_id is not None else new_block_id()
    now = _now()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT INTO blocks (id, title, session_id, starred, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (block_id, title, session_id, now, now),
        )
        version = await _insert_version(conn, block_id, html, now)
        await conn.commit()
    return BlockRow(
        id=block_id,
        title=title,
        session_id=session_id,
        starred=False,
        version=version,
        created_at=now,
        updated_at=now,
    )


async def add_version(
    path: Path, block_id: str, *, html: str, title: str | None = None
) -> BlockRow | None:
    """Append a version. Returns None when the block does not exist."""
    check_html(html)
    new_title = check_title(title) if title is not None else None
    now = _now()
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "UPDATE blocks SET title = COALESCE(?, title), updated_at = ? WHERE id = ?",
            (new_title, now, block_id),
        )
        if cursor.rowcount == 0:
            return None
        await _insert_version(conn, block_id, html, now)
        await conn.commit()
    return await get_block(path, block_id)


async def get_block(path: Path, block_id: str) -> BlockRow | None:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_BLOCK_COLUMNS} FROM blocks b WHERE b.id = ?", (block_id,)
        )
        row = await cursor.fetchone()
    return None if row is None else _block_row(row)


async def list_blocks(path: Path) -> list[BlockRow]:
    """All blocks, most recently updated first. Never loads HTML."""
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_BLOCK_COLUMNS} FROM blocks b ORDER BY b.updated_at DESC, b.id"
        )
        rows = await cursor.fetchall()
    return [_block_row(r) for r in rows]


async def list_versions(path: Path, block_id: str) -> list[BlockVersionRow]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT block_id, version, created_at FROM block_versions "
            "WHERE block_id = ? ORDER BY version ASC",
            (block_id,),
        )
        rows = await cursor.fetchall()
    return [BlockVersionRow(block_id=r[0], version=r[1], created_at=r[2]) for r in rows]


async def get_html(path: Path, block_id: str, version: int | None = None) -> str | None:
    """The HTML of one version, or of the latest when ``version`` is None."""
    async with _connect(path) as conn:
        if version is None:
            cursor = await conn.execute(
                "SELECT html_z FROM block_versions WHERE block_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (block_id,),
            )
        else:
            cursor = await conn.execute(
                "SELECT html_z FROM block_versions WHERE block_id = ? AND version = ?",
                (block_id, version),
            )
        row = await cursor.fetchone()
    return None if row is None else decompress(row[0])


async def set_starred(path: Path, block_id: str, starred: bool) -> BlockRow | None:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "UPDATE blocks SET starred = ? WHERE id = ?", (int(starred), block_id)
        )
        await conn.commit()
        if cursor.rowcount == 0:
            return None
    return await get_block(path, block_id)


# ---------------------------------------------------------------------------
# Grants
# ---------------------------------------------------------------------------


async def grant(path: Path, session_id: str, block_id: str) -> None:
    """Let a chat see a block. Idempotent. Raises if either row is missing."""
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO block_grants (session_id, block_id, created_at) "
            "VALUES (?, ?, ?)",
            (session_id, block_id, _now()),
        )
        await conn.commit()


async def revoke(path: Path, session_id: str, block_id: str) -> None:
    async with _connect(path) as conn:
        await conn.execute(
            "DELETE FROM block_grants WHERE session_id = ? AND block_id = ?",
            (session_id, block_id),
        )
        await conn.commit()


async def granted_block_ids(path: Path, session_id: str) -> set[str]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT block_id FROM block_grants WHERE session_id = ?", (session_id,)
        )
        rows = await cursor.fetchall()
    return {r[0] for r in rows}


async def has_grant(path: Path, session_id: str, block_id: str) -> bool:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT 1 FROM block_grants WHERE session_id = ? AND block_id = ?",
            (session_id, block_id),
        )
        row = await cursor.fetchone()
    return row is not None


async def block_visible_to(path: Path, session_id: str, block: BlockRow) -> bool:
    granted = block.session_id != session_id and await has_grant(path, session_id, block.id)
    return is_visible(block, session_id, granted)


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------


def backup_paths(backup_dir: Path, block_id: str, version: int) -> tuple[Path, Path]:
    """The version's gzip file and the block's meta.json."""
    block_dir = backup_dir / block_id
    return block_dir / f"v{version}.html.gz", block_dir / "meta.json"


def _write_atomic(target: Path, data: bytes) -> None:
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def write_backup(backup_dir: Path, block: BlockRow, version: int, html: str) -> bool:
    """Write one version and the block's meta.json. Logs and returns False on failure."""
    gz_path, meta_path = backup_paths(backup_dir, block.id, version)
    meta = BackupMeta(
        id=block.id,
        title=block.title,
        session_id=block.session_id,
        created_at=block.created_at,
        updated_at=block.updated_at,
    )
    try:
        gz_path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(gz_path, gzip.compress(html.encode("utf-8")))
        _write_atomic(meta_path, json.dumps(meta, indent=2).encode("utf-8"))
    except OSError:
        logger.exception("block backup failed for %s v%d in %s", block.id, version, backup_dir)
        return False
    return True
