"""All SQLite storage: every table, its schema and its queries."""

import asyncio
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

from app import blocks, checkins
from app.blocks import BlockRow, BlockVersionRow
from app.checkins import CheckinKind
from app.questions import Marking, PaceState, QuestionDraft, QuestionRow, Verdict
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

_BLOCKS_SCHEMA = """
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


_CHECKINS_SCHEMA = """
CREATE TABLE IF NOT EXISTS ally_checkins (
    kind             TEXT NOT NULL,
    scope            TEXT NOT NULL,
    day              TEXT NOT NULL,
    acknowledged_at  TEXT NOT NULL,
    PRIMARY KEY (kind, scope, day)
);
CREATE TABLE IF NOT EXISTS ally_checkin_mutes (
    kind      TEXT NOT NULL,
    scope     TEXT NOT NULL,
    day       TEXT NOT NULL,
    muted_at  TEXT NOT NULL,
    PRIMARY KEY (kind, scope, day)
);
"""


_QUESTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS marked_questions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    after_ord       INTEGER NOT NULL,
    question        TEXT NOT NULL,
    options_json    TEXT,
    answer          TEXT NOT NULL,
    explanation     TEXT NOT NULL,
    user_answer     TEXT,
    verdict         TEXT CHECK (verdict IN ('correct','partly','wrong')),
    feedback        TEXT,
    created_at      TEXT NOT NULL,
    answered_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_marked_questions_session ON marked_questions(session_id, id);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def _open(path: Path) -> aiosqlite.Connection:
    return await aiosqlite.connect(path)


# Closes of connections whose caller was cancelled while they opened. Held until done.
_closing: set[asyncio.Task[None]] = set()


def _close_when_open(opening: "asyncio.Future[aiosqlite.Connection]") -> None:
    if opening.cancelled() or opening.exception() is not None:
        return
    task = asyncio.ensure_future(opening.result().close())
    _closing.add(task)
    task.add_done_callback(_closing.discard)


@asynccontextmanager
async def _connect(path: Path) -> AsyncIterator[aiosqlite.Connection]:
    opening = asyncio.ensure_future(_open(path))
    try:
        conn = await asyncio.shield(opening)
    except asyncio.CancelledError:
        # aiosqlite opens the connection in its thread even after a cancel. Close it then.
        opening.add_done_callback(_close_when_open)
        raise
    try:
        await conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        await conn.close()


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
        await conn.executescript(_BLOCKS_SCHEMA)
        await conn.executescript(_CHECKINS_SCHEMA)
        await conn.executescript(_QUESTIONS_SCHEMA)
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
        logger.error("message %s: content_json has no string 'text' key: %r", message.ord, prefix)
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


# ---------------------------------------------------------------------------
# Blocks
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


async def _insert_block_version(
    conn: aiosqlite.Connection, block_id: str, html: str, now: str
) -> int:
    # One statement picks the next number, so concurrent updates cannot collide.
    cursor = await conn.execute(
        "INSERT INTO block_versions (block_id, version, html_z, created_at) "
        "SELECT ?, COALESCE(MAX(version), 0) + 1, ?, ? FROM block_versions WHERE block_id = ? "
        "RETURNING version",
        (block_id, blocks.compress(html), now, block_id),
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
    title = blocks.check_title(title)
    blocks.check_html(html)
    block_id = blocks.check_block_id(block_id) if block_id is not None else blocks.new_block_id()
    now = _now()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT INTO blocks (id, title, session_id, starred, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (block_id, title, session_id, now, now),
        )
        version = await _insert_block_version(conn, block_id, html, now)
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


async def add_block_version(
    path: Path, block_id: str, *, html: str, title: str | None = None
) -> BlockRow | None:
    """Append a version. Returns None when the block does not exist."""
    blocks.check_html(html)
    new_title = blocks.check_title(title) if title is not None else None
    now = _now()
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "UPDATE blocks SET title = COALESCE(?, title), updated_at = ? WHERE id = ?",
            (new_title, now, block_id),
        )
        if cursor.rowcount == 0:
            return None
        await _insert_block_version(conn, block_id, html, now)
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


async def list_block_versions(path: Path, block_id: str) -> list[BlockVersionRow]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT block_id, version, created_at FROM block_versions "
            "WHERE block_id = ? ORDER BY version ASC",
            (block_id,),
        )
        rows = await cursor.fetchall()
    return [BlockVersionRow(block_id=r[0], version=r[1], created_at=r[2]) for r in rows]


async def get_block_html(path: Path, block_id: str, version: int | None = None) -> str | None:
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
    return None if row is None else blocks.decompress(row[0])


async def set_block_starred(path: Path, block_id: str, starred: bool) -> BlockRow | None:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "UPDATE blocks SET starred = ? WHERE id = ?", (int(starred), block_id)
        )
        await conn.commit()
        if cursor.rowcount == 0:
            return None
    return await get_block(path, block_id)


# ---------------------------------------------------------------------------
# Block grants
# ---------------------------------------------------------------------------


async def grant_block(path: Path, session_id: str, block_id: str) -> None:
    """Let a chat see a block. Idempotent. Raises if either row is missing."""
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO block_grants (session_id, block_id, created_at) "
            "VALUES (?, ?, ?)",
            (session_id, block_id, _now()),
        )
        await conn.commit()


async def revoke_block_grant(path: Path, session_id: str, block_id: str) -> None:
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


async def has_block_grant(path: Path, session_id: str, block_id: str) -> bool:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT 1 FROM block_grants WHERE session_id = ? AND block_id = ?",
            (session_id, block_id),
        )
        row = await cursor.fetchone()
    return row is not None


async def block_visible_to(path: Path, session_id: str, block: BlockRow) -> bool:
    granted = block.session_id != session_id and await has_block_grant(path, session_id, block.id)
    return blocks.is_visible(block, session_id, granted)


# ---------------------------------------------------------------------------
# Ally check-ins
# ---------------------------------------------------------------------------


async def acknowledge_checkin(
    path: Path, kind: CheckinKind, session_id: str, now: datetime | None = None
) -> None:
    stamp = (now or datetime.now(UTC)).isoformat()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO ally_checkins (kind, scope, day, acknowledged_at) "
            "VALUES (?, ?, ?, ?)",
            (kind.value, checkins.scope_of(kind, session_id), checkins.day_key(now), stamp),
        )
        await conn.commit()


async def acknowledged_checkins(path: Path, session_id: str, day: str) -> set[CheckinKind]:
    """The kinds acknowledged on ``day`` for this chat or for all chats."""
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT kind FROM ally_checkins WHERE day = ? AND scope IN ('', ?)",
            (day, session_id),
        )
        rows = await cursor.fetchall()
    return {CheckinKind(r[0]) for r in rows if r[0] in CheckinKind}


async def mute_checkin(
    path: Path, kind: CheckinKind, session_id: str, now: datetime | None = None
) -> None:
    """Hide the check-in for ``checkins.MUTE_FOR``. Only the first mute of a check-in counts."""
    stamp = (now or datetime.now(UTC)).isoformat()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO ally_checkin_mutes (kind, scope, day, muted_at) "
            "VALUES (?, ?, ?, ?)",
            (kind.value, checkins.scope_of(kind, session_id), checkins.day_key(now), stamp),
        )
        await conn.commit()


async def muted_checkins(path: Path, session_id: str, day: str) -> dict[CheckinKind, datetime]:
    """When each check-in of ``day`` was muted, for this chat or for all chats."""
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT kind, muted_at FROM ally_checkin_mutes WHERE day = ? AND scope IN ('', ?)",
            (day, session_id),
        )
        rows = await cursor.fetchall()
    return {CheckinKind(r[0]): datetime.fromisoformat(r[1]) for r in rows if r[0] in CheckinKind}


# ---------------------------------------------------------------------------
# Marked questions
# ---------------------------------------------------------------------------

_QUESTION_COLUMNS = (
    "id, session_id, after_ord, question, options_json, answer, explanation, "
    "user_answer, verdict, feedback, created_at, answered_at"
)


def _question_row(r: aiosqlite.Row) -> QuestionRow:
    return QuestionRow(
        id=r[0],
        session_id=r[1],
        after_ord=r[2],
        question=r[3],
        options=None if r[4] is None else json.loads(r[4]),
        answer=r[5],
        explanation=r[6],
        user_answer=r[7],
        verdict=None if r[8] is None else Verdict(r[8]),
        feedback=r[9],
        created_at=r[10],
        answered_at=r[11],
    )


async def insert_question(
    path: Path, draft: QuestionDraft, *, session_id: str, after_ord: int
) -> QuestionRow:
    options_json = json.dumps(draft.options) if draft.options is not None else None
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "INSERT INTO marked_questions (session_id, after_ord, question, options_json, "
            "answer, explanation, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                after_ord,
                draft.question,
                options_json,
                draft.answer,
                draft.explanation,
                _now(),
            ),
        )
        rowid = cursor.lastrowid
        await conn.commit()
    if rowid is None:
        raise RuntimeError("INSERT did not return a rowid")
    row = await get_question(path, rowid)
    assert row is not None
    return row


async def get_question(path: Path, question_id: int) -> QuestionRow | None:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_QUESTION_COLUMNS} FROM marked_questions WHERE id = ?", (question_id,)
        )
        r = await cursor.fetchone()
    return None if r is None else _question_row(r)


async def list_questions(path: Path, session_id: str) -> list[QuestionRow]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_QUESTION_COLUMNS} FROM marked_questions "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        )
        rows = await cursor.fetchall()
    return [_question_row(r) for r in rows]


async def record_question_answer(
    path: Path, question_id: int, user_answer: str, marking: Marking
) -> QuestionRow | None:
    """Store the answer once. None when the question was already answered."""
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "UPDATE marked_questions SET user_answer = ?, verdict = ?, feedback = ?, "
            "answered_at = ? WHERE id = ? AND user_answer IS NULL",
            (user_answer, marking.verdict, marking.feedback, _now(), question_id),
        )
        changed = cursor.rowcount
        await conn.commit()
    if changed != 1:
        return None
    return await get_question(path, question_id)


async def question_pace_state(path: Path, session_id: str) -> PaceState:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM marked_questions "
            "WHERE session_id = ? AND user_answer IS NULL), "
            "(SELECT MAX(after_ord) FROM marked_questions WHERE session_id = ?)",
            (session_id, session_id),
        )
        head = await cursor.fetchone()
        assert head is not None
        has_unanswered, last_after_ord = bool(head[0]), head[1]
        if last_after_ord is None:
            return PaceState(has_unanswered=has_unanswered, replies_since_last=None)
        cursor = await conn.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ? AND role = 'assistant' "
            "AND kind = 'text' AND ord > ?",
            (session_id, last_after_ord),
        )
        count = await cursor.fetchone()
    assert count is not None
    return PaceState(has_unanswered=has_unanswered, replies_since_last=int(count[0]))
