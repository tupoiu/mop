"""Rebuild the ``blocks`` and ``block_versions`` tables from the backup directory.

Reads ``{backup_dir}/{id}/v{n}.html.gz`` and ``{id}/meta.json``. Rows that already
exist are kept, so running it twice is safe. Stars and grants are not backed up.

Usage: uv run python scripts/restore_blocks.py [--db PATH] [--backup-dir PATH]
"""

import argparse
import asyncio
import gzip
import json
import logging
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app import blocks
from app.sqlite_dal import init_db

logger = logging.getLogger("restore_blocks")

_VERSION_FILE = re.compile(r"v([1-9][0-9]*)\.html\.gz")


@dataclass(frozen=True)
class RestoreSummary:
    blocks: int
    versions: int
    skipped: int


def _mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


def _read_meta(block_dir: Path) -> blocks.BackupMeta | None:
    meta_path = block_dir / "meta.json"
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("%s: no readable meta.json; the title falls back to the id", block_dir)
        return None
    return blocks.BackupMeta(
        id=block_dir.name,
        title=str(raw.get("title") or block_dir.name),
        session_id=raw.get("session_id"),
        created_at=str(raw.get("created_at") or ""),
        updated_at=str(raw.get("updated_at") or ""),
    )


def _version_files(block_dir: Path) -> list[tuple[int, Path]]:
    found: list[tuple[int, Path]] = []
    for path in block_dir.iterdir():
        match = _VERSION_FILE.fullmatch(path.name)
        if match:
            found.append((int(match.group(1)), path))
    return sorted(found)


def restore(db_path: Path, backup_dir: Path) -> RestoreSummary:
    """Insert every backed-up block and version that the database lacks."""
    asyncio.run(init_db(db_path))
    restored_blocks = restored_versions = skipped = 0
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for block_dir in sorted(p for p in backup_dir.iterdir() if p.is_dir()):
            if not blocks.is_block_id(block_dir.name):
                logger.warning("%s: not a block id, skipped", block_dir)
                skipped += 1
                continue
            versions = _version_files(block_dir)
            if not versions:
                logger.warning("%s: no version files, skipped", block_dir)
                skipped += 1
                continue
            meta = _read_meta(block_dir)
            first_ts = _mtime_iso(versions[0][1])
            last_ts = _mtime_iso(versions[-1][1])
            session_id = meta["session_id"] if meta else None
            if (
                session_id is not None
                and conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
                is None
            ):
                session_id = None
            cursor = conn.execute(
                "INSERT OR IGNORE INTO blocks "
                "(id, title, session_id, starred, created_at, updated_at) "
                "VALUES (?, ?, ?, 0, ?, ?)",
                (
                    block_dir.name,
                    meta["title"] if meta else block_dir.name,
                    session_id,
                    (meta["created_at"] if meta else "") or first_ts,
                    (meta["updated_at"] if meta else "") or last_ts,
                ),
            )
            restored_blocks += cursor.rowcount
            for version, path in versions:
                html = gzip.decompress(path.read_bytes()).decode("utf-8")
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO block_versions "
                    "(block_id, version, html_z, created_at) VALUES (?, ?, ?, ?)",
                    (block_dir.name, version, blocks.compress(html), _mtime_iso(path)),
                )
                restored_versions += cursor.rowcount
        conn.commit()
    finally:
        conn.close()
    return RestoreSummary(blocks=restored_blocks, versions=restored_versions, skipped=skipped)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(os.environ.get("CONVERSATIONS_DB_PATH") or "conversations.db"),
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=Path(os.environ.get("BLOCKS_BACKUP_DIR") or "block-backups"),
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if not args.backup_dir.is_dir():
        logger.error("backup directory %s does not exist", args.backup_dir)
        return 1
    summary = restore(args.db, args.backup_dir)
    logger.info(
        "restored %d block(s) and %d version(s) into %s; skipped %d director(ies)",
        summary.blocks,
        summary.versions,
        args.db,
        summary.skipped,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
