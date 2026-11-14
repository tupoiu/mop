"""HTML blocks: limits, ids, compression, visibility and disk backups.

The tables and queries are in ``app.sqlite_dal``.

See ``specs/html-blocks/spec.md``. HTML is stored zlib-compressed. Every version
is also written to ``{backup_dir}/{id}/v{n}.html.gz`` next to a ``meta.json``.
"""

import gzip
import json
import logging
import re
import secrets
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

logger = logging.getLogger(__name__)

MAX_HTML_BYTES = 512 * 1024
MAX_TITLE_CHARS = 120
# Blocks other than this chat's that list_html_blocks shows, besides starred ones.
RECENT_BLOCKS_LIMIT = 10

_ID_RE = re.compile(r"[0-9a-f]{12}")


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
# Backups
# ---------------------------------------------------------------------------


def backup_paths(backup_dir: Path, block_id: str, version: int) -> tuple[Path, Path]:
    """The version's gzip file and the block's meta.json."""
    block_dir = backup_dir / block_id
    return block_dir / f"v{version}.html.gz", block_dir / "meta.json"


def _write_atomic(target: Path, data: bytes) -> None:
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)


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
