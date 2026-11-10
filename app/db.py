import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import aiosqlite

from app.blocks import SCHEMA as BLOCKS_SCHEMA
from app.checkins import SCHEMA as CHECKINS_SCHEMA
from app.questions import SCHEMA as QUESTIONS_SCHEMA
from app.snippet import find_match, make_snippet

logger = logging.getLogger(__name__)

# Cap what a malformed payload can put in the logs.
_LOG_PREFIX_LEN = 200

Role = Literal["user", "assistant"]
Kind = Literal["text", "tool_call", "tool_result", "error"]


@dataclass(frozen=True)
class SessionRow:
    id: str
    title: str | None
    sdk_session_id: str | None
    created_at: str
    updated_at: str
    # The model this chat uses. None means the backend's configured default.
    model: str | None = None


@dataclass(frozen=True)
class MessageRow:
    ord: int
    session_id: str
    role: Role
    kind: Kind
    content_json: str
    created_at: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id              TEXT PRIMARY KEY,
    title           TEXT,
    sdk_session_id  TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    model           TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    ord             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user','assistant')),
    kind            TEXT NOT NULL CHECK (kind IN ('text','tool_call','tool_result','error')),
    content_json    TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, ord);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


@asynccontextmanager
async def _connect(path: Path) -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA foreign_keys=ON")
        yield conn


_SESSION_COLUMNS = "id, title, sdk_session_id, created_at, updated_at, model"


def _session_row(r: aiosqlite.Row) -> SessionRow:
    return SessionRow(
        id=r[0], title=r[1], sdk_session_id=r[2], created_at=r[3], updated_at=r[4], model=r[5]
    )


async def _add_missing_columns(conn: aiosqlite.Connection) -> None:
    """Bring a database made by an older version up to the current tables."""
    cursor = await conn.execute("PRAGMA table_info(sessions)")
    columns = {row[1] for row in await cursor.fetchall()}
    if "model" not in columns:
        await conn.execute("ALTER TABLE sessions ADD COLUMN model TEXT")


async def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.executescript(_SCHEMA)
        await _add_missing_columns(conn)
        await conn.executescript(BLOCKS_SCHEMA)
        await conn.executescript(CHECKINS_SCHEMA)
        await conn.executescript(QUESTIONS_SCHEMA)
        await conn.commit()


async def create_session(path: Path, *, title: str | None = None) -> SessionRow:
    session_id = uuid.uuid4().hex
    now = _now()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT INTO sessions (id, title, sdk_session_id, created_at, updated_at) "
            "VALUES (?, ?, NULL, ?, ?)",
            (session_id, title, now, now),
        )
        await conn.commit()
    return SessionRow(
        id=session_id,
        title=title,
        sdk_session_id=None,
        created_at=now,
        updated_at=now,
    )


async def get_session(path: Path, session_id: str) -> SessionRow | None:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_SESSION_COLUMNS} FROM sessions WHERE id = ?",
            (session_id,),
        )
        row = await cursor.fetchone()
    return None if row is None else _session_row(row)


async def list_sessions(path: Path) -> list[SessionRow]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_SESSION_COLUMNS} FROM sessions ORDER BY updated_at DESC"
        )
        rows = await cursor.fetchall()
    return [_session_row(r) for r in rows]


async def update_session_sdk_id(path: Path, session_id: str, sdk_session_id: str) -> None:
    async with _connect(path) as conn:
        await conn.execute(
            "UPDATE sessions SET sdk_session_id = ?, updated_at = ? WHERE id = ?",
            (sdk_session_id, _now(), session_id),
        )
        await conn.commit()


async def update_session_model(path: Path, session_id: str, model: str | None) -> None:
    """Set the chat's model. None returns it to the backend's default."""
    async with _connect(path) as conn:
        await conn.execute("UPDATE sessions SET model = ? WHERE id = ?", (model, session_id))
        await conn.commit()


async def update_session_title(path: Path, session_id: str, title: str) -> None:
    async with _connect(path) as conn:
        await conn.execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title, _now(), session_id),
        )
        await conn.commit()


async def delete_session(path: Path, session_id: str) -> bool:
    """Delete a chat and its messages. Returns False when there was no such chat."""
    async with _connect(path) as conn:
        cursor = await conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        await conn.commit()
    return cursor.rowcount > 0


async def touch_session(path: Path, session_id: str) -> None:
    async with _connect(path) as conn:
        await conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (_now(), session_id),
        )
        await conn.commit()


async def append_message(
    path: Path,
    *,
    session_id: str,
    role: Role,
    kind: Kind,
    content_json: str,
) -> MessageRow:
    now = _now()
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "INSERT INTO messages (session_id, role, kind, content_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, role, kind, content_json, now),
        )
        rowid = cursor.lastrowid
        await conn.commit()
    if rowid is None:
        raise RuntimeError("INSERT did not return a rowid")
    return MessageRow(
        ord=rowid,
        session_id=session_id,
        role=role,
        kind=kind,
        content_json=content_json,
        created_at=now,
    )


async def list_messages(path: Path, session_id: str) -> list[MessageRow]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT ord, session_id, role, kind, content_json, created_at "
            "FROM messages WHERE session_id = ? ORDER BY ord ASC",
            (session_id,),
        )
        rows = await cursor.fetchall()
    return [
        MessageRow(
            ord=r[0],
            session_id=r[1],
            role=r[2],
            kind=r[3],
            content_json=r[4],
            created_at=r[5],
        )
        for r in rows
    ]


def message_text(message: MessageRow) -> str:
    """Extract the ``text`` field from a row's ``content_json`` payload.

    Returns an empty string when the payload is malformed or lacks a text field.
    """
    prefix = message.content_json[:_LOG_PREFIX_LEN]
    try:
        payload = json.loads(message.content_json)
    except (json.JSONDecodeError, TypeError):
        logger.error("message %s: content_json is not valid JSON: %r", message.ord, prefix)
        return ""
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str):
        logger.error(
            "message %s: content_json has no string 'text' key: %r", message.ord, prefix
        )
        return ""
    return text


@dataclass(frozen=True)
class SearchHit:
    session_id: str
    session_title: str | None
    ord: int
    role: str
    created_at: str
    snippet: str
    match_start: int
    match_end: int


def _like_pattern(query: str) -> str:
    r"""Wrap ``query`` in ``%`` so LIKE matches it anywhere, literally.

    ``\``, ``%`` and ``_`` are escaped with ``\`` (see ESCAPE in the SQL).
    """
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# CASE skips json_extract on malformed rows. It would raise on them.
_SEARCH_SQL = """
SELECT m.session_id, s.title, m.ord, m.role, m.created_at,
       CASE WHEN json_valid(m.content_json)
            THEN json_extract(m.content_json, '$.text') END AS text
FROM messages m
JOIN sessions s ON s.id = m.session_id
WHERE m.kind = 'text' AND text LIKE ? ESCAPE '\\'
ORDER BY m.ord DESC
LIMIT ?
"""


async def search_messages(path: Path, query: str, limit: int = 50) -> list[SearchHit]:
    """Case-insensitive substring search over text rows, newest first.

    Case folding is ASCII-only, as SQLite's LIKE is. One hit per message.
    """
    if not query:
        return []
    async with _connect(path) as conn:
        cursor = await conn.execute(_SEARCH_SQL, (_like_pattern(query), limit))
        rows = await cursor.fetchall()
    hits: list[SearchHit] = []
    for session_id, title, ord_, role, created_at, text in rows:
        if not isinstance(text, str):
            continue
        # LIKE and find_match fold case the same way, so a miss is not expected.
        span = find_match(text, query) or (0, 0)
        snippet = make_snippet(text, *span)
        hits.append(
            SearchHit(
                session_id=session_id,
                session_title=title,
                ord=ord_,
                role=role,
                created_at=created_at,
                snippet=snippet.text,
                match_start=snippet.match_start,
                match_end=snippet.match_end,
            )
        )
    return hits
