"""Insert two demo chats with HTML blocks into the conversation database.

Chat 1 builds a boids simulation and updates it once (two versions). Chat 2
builds an interval timer (starred) and asks to read chat 1's block, which
returns an access request. No model is called. Fixed ids make it idempotent.

Usage: uv run python scripts/seed_demo_blocks.py [--db PATH] [--backup-dir PATH]
"""

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from app import blocks
from app.sqlite_dal import init_db
from app.tools.html_blocks import (
    NOT_VISIBLE_MESSAGE,
    BlockCreated,
    BlockRef,
    BlockRequest,
    BlockRequestRef,
)

logger = logging.getLogger("seed_demo_blocks")

_HTML_DIR = Path(__file__).resolve().parent / "demo_blocks"

CHAT_BOIDS = "0de70b10c5000000000000000000c001"
CHAT_TIMER = "0de70b10c5000000000000000000c002"
BOIDS_ID = "de70b10c0001"
TIMER_ID = "de70b10c0002"

CREATE = "mcp__local__create_html_block"
UPDATE = "mcp__local__update_html_block"
READ = "mcp__local__read_html_block"


@dataclass(frozen=True)
class Row:
    role: Literal["user", "assistant"]
    kind: Literal["text", "tool_call", "tool_result"]
    content: dict[str, Any]


@dataclass(frozen=True)
class Version:
    html: str
    title: str


@dataclass(frozen=True)
class DemoBlock:
    id: str
    versions: tuple[Version, ...]
    starred: bool


@dataclass(frozen=True)
class DemoChat:
    id: str
    title: str
    rows: tuple[Row, ...]
    block: DemoBlock


def _html(name: str) -> str:
    return (_HTML_DIR / name).read_text(encoding="utf-8")


def _user(text: str) -> Row:
    return Row("user", "text", {"text": text})


def _assistant(text: str) -> Row:
    return Row("assistant", "text", {"text": text})


def _call(tool_use_id: str, name: str, tool_input: dict[str, Any]) -> Row:
    # The shape app.agent persists for a tool_call row.
    return Row("assistant", "tool_call", {"id": tool_use_id, "name": name, "input": tool_input})


def _result(tool_use_id: str, output: object) -> Row:
    # The shape app.agent persists for a tool_result row.
    return Row(
        "user",
        "tool_result",
        {"tool_use_id": tool_use_id, "output": json.dumps(output), "is_error": False},
    )


def _created(block_id: str, version: int, title: str) -> BlockCreated:
    url = blocks.version_url(block_id, version)
    return BlockCreated(mop_block=BlockRef(id=block_id, version=version, title=title, url=url))


def demo_chats() -> tuple[DemoChat, DemoChat]:
    boids_v1 = Version(_html("boids_v1.html"), "Boids")
    boids_v2 = Version(_html("boids_v2.html"), "Boids with a hawk")
    timer = Version(_html("interval_timer.html"), "Interval timer")

    boids_chat = DemoChat(
        id=CHAT_BOIDS,
        title="Boids flocking simulation",
        block=DemoBlock(BOIDS_ID, (boids_v1, boids_v2), starred=False),
        rows=(
            _user(
                "Can you make me a little boids simulation I can play with? "
                "Sliders for the three flocking rules would be great."
            ),
            _assistant(
                "Here is a flock on a canvas. Each bird follows three local rules: "
                "keep some distance, match its neighbours' heading, and drift toward their centre."
            ),
            _call(
                "toolu_demo_boids_create",
                CREATE,
                {"title": boids_v1.title, "html": boids_v1.html},
            ),
            _result("toolu_demo_boids_create", _created(BOIDS_ID, 1, boids_v1.title)),
            _assistant(
                "Try pushing **cohesion** up and **separation** down: the flock collapses "
                "into tight balls. Alignment near zero turns it into a swarm of gnats. "
                "Neighbour lookups use a grid, so 400 birds stay smooth."
            ),
            _user(
                "Love it. Can the birds flee from my cursor like it's a hawk? "
                "Also add trails and a pause button."
            ),
            _call(
                "toolu_demo_boids_update",
                UPDATE,
                {"block_id": BOIDS_ID, "html": boids_v2.html, "title": boids_v2.title},
            ),
            _result("toolu_demo_boids_update", _created(BOIDS_ID, 2, boids_v2.title)),
            _assistant(
                "Version 2: the pointer is now a hawk. Birds within its radius steer away, "
                "harder the closer they are. Trails fade the previous frames instead of "
                "clearing them, and Pause freezes the simulation but keeps drawing."
            ),
        ),
    )

    timer_chat = DemoChat(
        id=CHAT_TIMER,
        title="Pomodoro interval timer",
        block=DemoBlock(TIMER_ID, (timer,), starred=True),
        rows=(
            _user(
                "I need a pomodoro timer for this afternoon. Configurable work and rest, "
                "a few presets, and a sound when a phase ends."
            ),
            _call("toolu_demo_timer_create", CREATE, {"title": timer.title, "html": timer.html}),
            _result("toolu_demo_timer_create", _created(TIMER_ID, 1, timer.title)),
            _assistant(
                "Here's an interval timer with a progress ring. Work is orange, rest is green. "
                "Tones are synthesised in the page, so it needs no network. "
                "Presets: 25/5 pomodoro, 50/10 deep work and a 30s/15s drill."
            ),
            _user(
                "Nice, starred. Can you also pull up the boids thing from my other chat? "
                "I want the birds in the same orange as this timer."
            ),
            _call("toolu_demo_timer_read", READ, {"block_id": BOIDS_ID}),
            _result(
                "toolu_demo_timer_read",
                BlockRequest(
                    mop_block_request=BlockRequestRef(id=BOIDS_ID, title=boids_v2.title),
                    message=NOT_VISIBLE_MESSAGE,
                ),
            ),
            _assistant(
                "That block belongs to another chat, so I can't read it yet. "
                "Press **Allow** above and I'll recolour it."
            ),
        ),
    )
    return boids_chat, timer_chat


def _iso(ts: datetime) -> str:
    return ts.isoformat()


def _insert_chat(
    conn: sqlite3.Connection, chat: DemoChat, start: datetime
) -> list[blocks.BlockRow]:
    """Insert one chat's session, messages, block and versions. Returns the version rows."""
    times = [start + timedelta(seconds=40 * i) for i in range(len(chat.rows) + 1)]
    conn.execute(
        "INSERT INTO sessions (id, title, sdk_session_id, created_at, updated_at) "
        "VALUES (?, ?, NULL, ?, ?)",
        (chat.id, chat.title, _iso(times[0]), _iso(times[-1])),
    )
    snapshots: list[blocks.BlockRow] = []
    version = 0
    block_created = ""
    for row, ts in zip(chat.rows, times, strict=False):
        conn.execute(
            "INSERT INTO messages (session_id, role, kind, content_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (chat.id, row.role, row.kind, json.dumps(row.content), _iso(ts)),
        )
        if row.kind != "tool_call" or row.content["name"] not in (CREATE, UPDATE):
            continue
        spec = chat.block.versions[version]
        version += 1
        if version == 1:
            block_created = _iso(ts)
            conn.execute(
                "INSERT OR IGNORE INTO blocks "
                "(id, title, session_id, starred, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (chat.block.id, spec.title, chat.id, int(chat.block.starred), _iso(ts), _iso(ts)),
            )
        conn.execute(
            "UPDATE blocks SET title = ?, updated_at = ? WHERE id = ?",
            (spec.title, _iso(ts), chat.block.id),
        )
        conn.execute(
            "INSERT OR IGNORE INTO block_versions (block_id, version, html_z, created_at) "
            "VALUES (?, ?, ?, ?)",
            (chat.block.id, version, blocks.compress(spec.html), _iso(ts)),
        )
        snapshots.append(
            blocks.BlockRow(
                id=chat.block.id,
                title=spec.title,
                session_id=chat.id,
                starred=chat.block.starred,
                version=version,
                created_at=block_created,
                updated_at=_iso(ts),
            )
        )
    return snapshots


def seed(db_path: Path, backup_dir: Path) -> list[str]:
    """Insert the demo chats that are missing. Returns the ids of the chats inserted."""
    asyncio.run(init_db(db_path))
    chats = demo_chats()
    start = datetime.now(UTC) - timedelta(hours=2)
    inserted: list[str] = []
    backups: list[tuple[blocks.BlockRow, str]] = []
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for offset, chat in enumerate(chats):
            if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (chat.id,)).fetchone():
                logger.info("chat %s already present, skipped", chat.id)
                continue
            snapshots = _insert_chat(conn, chat, start + timedelta(minutes=30 * offset))
            backups.extend((snap, chat.block.versions[snap.version - 1].html) for snap in snapshots)
            inserted.append(chat.id)
        conn.commit()
    finally:
        conn.close()
    for snap, html in backups:
        blocks.write_backup(backup_dir, snap, snap.version, html)
    return inserted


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
    inserted = seed(args.db, args.backup_dir)
    logger.info("inserted %d demo chat(s) into %s", len(inserted), args.db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
