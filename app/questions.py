"""Marked questions: storage, pacing, writing and marking.

See ``specs/marked-questions/spec.md``. Model calls come in as callables.
This module sits below ``db``, which imports its schema, so it cannot import a backend.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import aiosqlite

from app.events import TopicClass

logger = logging.getLogger(__name__)

SCHEMA = """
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

GATE_CLASSES = frozenset({TopicClass.PROGRAMMING_ADJACENT, TopicClass.SCIENTIFIC})
# Assistant text messages needed after the last question before the next one.
MIN_REPLIES_BETWEEN = 3

QUESTION_PROMPT = (
    "Pause the conversation. Write one specific question about what we just covered that can "
    "be marked: a verifiable answer, small ceremony. Multiple choice can work. Only ask what "
    "you are sure you know the answer to. If you are not sure, return "
    '{"question": null}.\n'
    "Reply with strict JSON only:\n"
    '{"question": str, "options": [str, ...] | null, "answer": str, "explanation": str}.\n'
    "For multiple choice, `answer` is exactly one of `options`. "
    "`explanation` is one or two sentences."
)

_MARK_INSTRUCTION = (
    "Mark the user's answer to the question against the reference answer. "
    "Judge the meaning, not the wording or spelling. "
    "Reply with strict JSON only:\n"
    '{"verdict": "correct" | "partly" | "wrong", "feedback": str}.\n'
    "`feedback` is one short sentence to the user."
)

# One model call: a prompt in, the reply text out.
ModelCall = Callable[[str], Awaitable[str]]


class Verdict(StrEnum):
    CORRECT = "correct"
    PARTLY = "partly"
    WRONG = "wrong"


@dataclass(frozen=True)
class QuestionDraft:
    question: str
    options: list[str] | None
    answer: str
    explanation: str


@dataclass(frozen=True)
class QuestionRow:
    id: int
    session_id: str
    after_ord: int
    question: str
    options: list[str] | None
    answer: str
    explanation: str
    user_answer: str | None
    verdict: Verdict | None
    feedback: str | None
    created_at: str
    answered_at: str | None

    @property
    def answered(self) -> bool:
        return self.user_answer is not None


@dataclass(frozen=True)
class Marking:
    verdict: Verdict | None
    feedback: str | None


@dataclass(frozen=True)
class PaceState:
    has_unanswered: bool
    # Assistant text messages after the last question. None when the chat has none.
    replies_since_last: int | None


def _now() -> str:
    return datetime.now(UTC).isoformat()


@asynccontextmanager
async def _connect(path: Path) -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA foreign_keys=ON")
        yield conn


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def gate(classification: TopicClass) -> bool:
    """Only technical chats get questions."""
    return classification in GATE_CLASSES


def pace_allows(pace: PaceState) -> bool:
    """One open question at a time, and a few replies between questions."""
    if pace.has_unanswered:
        return False
    return pace.replies_since_last is None or pace.replies_since_last >= MIN_REPLIES_BETWEEN


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

_COLUMNS = (
    "id, session_id, after_ord, question, options_json, answer, explanation, "
    "user_answer, verdict, feedback, created_at, answered_at"
)


def _row(r: aiosqlite.Row) -> QuestionRow:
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
    path: Path, *, session_id: str, after_ord: int, draft: QuestionDraft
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
            f"SELECT {_COLUMNS} FROM marked_questions WHERE id = ?", (question_id,)
        )
        r = await cursor.fetchone()
    return None if r is None else _row(r)


async def list_questions(path: Path, session_id: str) -> list[QuestionRow]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            f"SELECT {_COLUMNS} FROM marked_questions WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        )
        rows = await cursor.fetchall()
    return [_row(r) for r in rows]


async def record_answer(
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


async def pace_state(path: Path, session_id: str) -> PaceState:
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


# ---------------------------------------------------------------------------
# Writing a question
# ---------------------------------------------------------------------------


def _json_object(text: str) -> dict[str, object] | None:
    """The first ``{...}`` in ``text``, parsed. None when there is none."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end < start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _clean(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def parse_question(text: str) -> QuestionDraft | None:
    """A valid draft from the model's reply, or None."""
    obj = _json_object(text)
    if obj is None:
        return None
    question, answer = _clean(obj.get("question")), _clean(obj.get("answer"))
    explanation = obj.get("explanation")
    if question is None or answer is None or not isinstance(explanation, str):
        return None
    raw_options = obj.get("options")
    options: list[str] | None = None
    if raw_options is not None:
        if not isinstance(raw_options, list):
            return None
        options = [o for o in (_clean(x) for x in raw_options) if o is not None]
        # A choice of one is not a question. The answer must be one of the choices.
        if len(options) < 2 or len(options) != len(raw_options) or answer not in options:
            return None
    return QuestionDraft(
        question=question, options=options, answer=answer, explanation=explanation.strip()
    )


async def write_question(
    ask: ModelCall, path: Path, *, session_id: str, after_ord: int
) -> QuestionRow | None:
    """Ask the forked chat for a question and store it. Never raises."""
    try:
        draft = parse_question(await ask(QUESTION_PROMPT))
        if draft is None:
            logger.info("marked question: none written session=%s", session_id)
            return None
        row = await insert_question(path, session_id=session_id, after_ord=after_ord, draft=draft)
    except Exception as exc:
        logger.warning("marked question: writing failed session=%s: %r", session_id, exc)
        return None
    logger.info("marked question: stored id=%s session=%s", row.id, session_id)
    return row


# Strong references, so a running task is not garbage-collected.
_tasks: set[asyncio.Task[QuestionRow | None]] = set()
_writing: set[str] = set()


async def may_ask(path: Path, session_id: str) -> bool:
    """The pace rule for this chat, counting a question still being written."""
    if session_id in _writing:
        return False
    return pace_allows(await pace_state(path, session_id))


def start_writing(ask: ModelCall, path: Path, *, session_id: str, after_ord: int) -> None:
    """Write a question in the background. The caller does not wait."""
    _writing.add(session_id)
    task = asyncio.create_task(
        write_question(ask, path, session_id=session_id, after_ord=after_ord)
    )
    _tasks.add(task)

    def _done(t: asyncio.Task[QuestionRow | None]) -> None:
        _tasks.discard(t)
        _writing.discard(session_id)
        if not t.cancelled() and t.exception() is not None:
            logger.error("marked question task failed session=%s", session_id)

    task.add_done_callback(_done)


# ---------------------------------------------------------------------------
# Marking
# ---------------------------------------------------------------------------

UNMARKED = Marking(verdict=None, feedback=None)


def mark_choice(question: QuestionRow, user_answer: str) -> Marking:
    """Exact comparison after trimming. No model call."""
    correct = user_answer.strip() == question.answer.strip()
    return Marking(verdict=Verdict.CORRECT if correct else Verdict.WRONG, feedback=None)


def mark_prompt(question: QuestionRow, user_answer: str) -> str:
    return (
        f"Question: {question.question}\n"
        f"Reference answer: {question.answer}\n"
        f"User's answer: {user_answer}\n\n"
        f"{_MARK_INSTRUCTION}"
    )


def parse_marking(text: str) -> Marking:
    obj = _json_object(text)
    if obj is None:
        return UNMARKED
    raw = obj.get("verdict")
    if not isinstance(raw, str) or raw not in list(Verdict):
        return UNMARKED
    return Marking(verdict=Verdict(raw), feedback=_clean(obj.get("feedback")))


async def mark(complete: ModelCall, question: QuestionRow, user_answer: str) -> Marking:
    """Multiple choice by comparison. Free text by the side model. Never raises."""
    if question.options is not None:
        return mark_choice(question, user_answer)
    try:
        marking = parse_marking(await complete(mark_prompt(question, user_answer)))
    except Exception as exc:
        logger.warning("marked question: marking failed id=%s: %r", question.id, exc)
        return UNMARKED
    if marking.verdict is None:
        logger.warning("marked question: unreadable marking id=%s", question.id)
    return marking
