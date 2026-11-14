"""Marked questions: rules, storage, writing and marking (specs/marked-questions/spec.md)."""

import asyncio
import json
import logging
from functools import partial
from pathlib import Path

import pytest

from app import questions, sqlite_dal
from app.events import TopicClass
from app.questions import Marking, PaceState, QuestionDraft, Verdict

_MC = QuestionDraft(
    question="Which call yields control to the event loop?",
    options=["time.sleep(0)", "await asyncio.sleep(0)"],
    answer="await asyncio.sleep(0)",
    explanation="Only an await gives the loop a turn.",
)
_FREE = QuestionDraft(
    question="What does fork_session do?",
    options=None,
    answer="It resumes into a new session id.",
    explanation="The original session is left as it was.",
)


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await sqlite_dal.init_db(path)
    return path


async def _add(db_path: Path, session_id: str, role: str, text: str) -> int:
    row = await sqlite_dal.append_message(
        db_path,
        session_id=session_id,
        role=role,  # type: ignore[arg-type]
        kind="text",
        content_json=json.dumps({"text": text}),
    )
    return row.ord


# ----- rules -----


@pytest.mark.parametrize(
    ("cls", "expected"),
    [
        (TopicClass.PROGRAMMING_ADJACENT, True),
        (TopicClass.SCIENTIFIC, True),
        (TopicClass.PHILOSOPHICAL, False),
        (TopicClass.OTHER, False),
    ],
)
def test_gate_passes_only_technical_chats(cls: TopicClass, expected: bool) -> None:
    assert questions.gate(cls) is expected


@pytest.mark.parametrize(
    ("pace", "expected"),
    [
        (PaceState(has_unanswered=False, replies_since_last=None), True),
        (PaceState(has_unanswered=True, replies_since_last=None), False),
        (PaceState(has_unanswered=True, replies_since_last=10), False),
        (PaceState(has_unanswered=False, replies_since_last=0), False),
        (PaceState(has_unanswered=False, replies_since_last=2), False),
        (PaceState(has_unanswered=False, replies_since_last=3), True),
    ],
)
def test_pace_allows(pace: PaceState, expected: bool) -> None:
    assert questions.pace_allows(pace) is expected


# ----- storage -----


async def test_insert_list_and_get_round_trip(db_path: Path) -> None:
    session = await sqlite_dal.create_session(db_path)
    mc = await sqlite_dal.insert_question(db_path, session_id=session.id, after_ord=4, draft=_MC)
    free = await sqlite_dal.insert_question(
        db_path, session_id=session.id, after_ord=9, draft=_FREE
    )

    assert mc.options == _MC.options
    assert free.options is None
    assert not mc.answered
    listed = await sqlite_dal.list_questions(db_path, session.id)
    assert [q.id for q in listed] == [mc.id, free.id]
    assert await sqlite_dal.get_question(db_path, mc.id) == mc
    assert await sqlite_dal.get_question(db_path, 999) is None


async def test_record_answer_once(db_path: Path) -> None:
    session = await sqlite_dal.create_session(db_path)
    q = await sqlite_dal.insert_question(db_path, session_id=session.id, after_ord=1, draft=_FREE)

    marking = Marking(verdict=Verdict.PARTLY, feedback="Nearly.")
    stored = await sqlite_dal.record_question_answer(db_path, q.id, "a new id", marking)
    assert stored is not None
    assert stored.answered
    assert (stored.user_answer, stored.verdict) == ("a new id", "partly")
    assert stored.feedback == "Nearly."
    assert stored.answered_at is not None

    again = await sqlite_dal.record_question_answer(
        db_path, q.id, "other", Marking(Verdict.CORRECT, None)
    )
    assert again is None
    current = await sqlite_dal.get_question(db_path, q.id)
    assert current is not None
    assert current.user_answer == "a new id"


async def test_questions_go_with_their_chat(db_path: Path) -> None:
    session = await sqlite_dal.create_session(db_path)
    await sqlite_dal.insert_question(db_path, session_id=session.id, after_ord=1, draft=_MC)
    async with sqlite_dal._connect(db_path) as conn:
        await conn.execute("DELETE FROM sessions WHERE id = ?", (session.id,))
        await conn.commit()
    assert await sqlite_dal.list_questions(db_path, session.id) == []


async def test_pace_state_counts_assistant_text_after_the_last_question(db_path: Path) -> None:
    session = await sqlite_dal.create_session(db_path)
    assert await sqlite_dal.question_pace_state(db_path, session.id) == PaceState(False, None)

    await _add(db_path, session.id, "user", "q")
    after = await _add(db_path, session.id, "assistant", "a")
    q = await sqlite_dal.insert_question(db_path, session_id=session.id, after_ord=after, draft=_MC)
    assert await sqlite_dal.question_pace_state(db_path, session.id) == PaceState(True, 0)

    await sqlite_dal.record_question_answer(db_path, q.id, "x", Marking(Verdict.WRONG, None))
    await _add(db_path, session.id, "user", "more")
    await _add(db_path, session.id, "assistant", "one")
    await _add(db_path, session.id, "assistant", "two")
    assert await sqlite_dal.question_pace_state(db_path, session.id) == PaceState(False, 2)


# ----- parsing the model's question -----


def test_parse_multiple_choice() -> None:
    text = "Here you go:\n" + json.dumps(
        {
            "question": " Q? ",
            "options": ["a", " b "],
            "answer": "b",
            "explanation": "Because.",
        }
    )
    assert questions.parse_question(text) == QuestionDraft(
        question="Q?", options=["a", "b"], answer="b", explanation="Because."
    )


def test_parse_free_text() -> None:
    text = json.dumps({"question": "Q?", "options": None, "answer": "x", "explanation": "e"})
    draft = questions.parse_question(text)
    assert draft is not None
    assert draft.options is None


@pytest.mark.parametrize(
    "text",
    [
        '{"question": null}',
        "not json at all",
        "{broken",
        "[1, 2]",
        json.dumps({"question": "Q?", "answer": "x"}),
        json.dumps({"question": "", "answer": "x", "explanation": "e"}),
        json.dumps({"question": "Q?", "options": ["a", "b"], "answer": "c", "explanation": "e"}),
        json.dumps({"question": "Q?", "options": ["a"], "answer": "a", "explanation": "e"}),
        json.dumps({"question": "Q?", "options": ["a", ""], "answer": "a", "explanation": "e"}),
        json.dumps({"question": "Q?", "options": "a, b", "answer": "a", "explanation": "e"}),
    ],
)
def test_parse_rejects(text: str) -> None:
    assert questions.parse_question(text) is None


# ----- writing -----


def _store(db_path: Path, session_id: str, after_ord: int) -> questions.StoreDraft:
    return partial(sqlite_dal.insert_question, db_path, session_id=session_id, after_ord=after_ord)


async def test_write_question_stores_the_draft(db_path: Path) -> None:
    session = await sqlite_dal.create_session(db_path)
    prompts: list[str] = []

    async def ask(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps(
            {
                "question": _MC.question,
                "options": _MC.options,
                "answer": _MC.answer,
                "explanation": _MC.explanation,
            }
        )

    row = await questions.write_question(ask, _store(db_path, session.id, 7), session_id=session.id)

    assert prompts == [questions.QUESTION_PROMPT]
    assert row is not None
    assert (row.after_ord, row.question, row.answer) == (7, _MC.question, _MC.answer)


@pytest.mark.parametrize("reply", ['{"question": null}', "no json here"])
async def test_write_question_stores_nothing_for_no_question(
    db_path: Path, reply: str, caplog: pytest.LogCaptureFixture
) -> None:
    session = await sqlite_dal.create_session(db_path)

    async def ask(prompt: str) -> str:
        return reply

    with caplog.at_level(logging.INFO, logger="app.questions"):
        row = await questions.write_question(
            ask, _store(db_path, session.id, 1), session_id=session.id
        )

    assert row is None
    assert await sqlite_dal.list_questions(db_path, session.id) == []
    assert len(caplog.records) == 1


async def test_write_question_survives_a_failed_call(
    db_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = await sqlite_dal.create_session(db_path)

    async def ask(prompt: str) -> str:
        raise RuntimeError("provider down")

    with caplog.at_level(logging.INFO, logger="app.questions"):
        row = await questions.write_question(
            ask, _store(db_path, session.id, 1), session_id=session.id
        )

    assert row is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "provider down" in caplog.records[0].getMessage()


async def test_start_writing_runs_in_the_background_and_blocks_a_second_start(
    db_path: Path,
) -> None:
    session = await sqlite_dal.create_session(db_path)
    release = asyncio.Event()

    async def ask(prompt: str) -> str:
        await release.wait()
        return '{"question": null}'

    fresh = PaceState(has_unanswered=False, replies_since_last=None)
    assert questions.may_ask(session.id, fresh)
    questions.start_writing(ask, _store(db_path, session.id, 1), session_id=session.id)
    assert not questions.may_ask(session.id, fresh)

    release.set()
    await asyncio.gather(*questions._tasks)
    assert questions.may_ask(session.id, fresh)


# ----- marking -----


async def _stored(db_path: Path, draft: QuestionDraft) -> questions.QuestionRow:
    session = await sqlite_dal.create_session(db_path)
    return await sqlite_dal.insert_question(
        db_path, session_id=session.id, after_ord=1, draft=draft
    )


async def _no_model(prompt: str) -> str:
    raise AssertionError("multiple choice must not call a model")


async def test_mark_choice_by_exact_comparison(db_path: Path) -> None:
    q = await _stored(db_path, _MC)
    right = await questions.mark(_no_model, q, "  await asyncio.sleep(0) ")
    wrong = await questions.mark(_no_model, q, "await asyncio.sleep(0)!")
    assert right == Marking(verdict=Verdict.CORRECT, feedback=None)
    assert wrong == Marking(verdict=Verdict.WRONG, feedback=None)


async def test_mark_free_text_with_the_side_model(db_path: Path) -> None:
    q = await _stored(db_path, _FREE)
    prompts: list[str] = []

    async def complete(prompt: str) -> str:
        prompts.append(prompt)
        return 'Sure. {"verdict": "partly", "feedback": "Right idea, missing the new id."}'

    marking = await questions.mark(complete, q, "it copies the session")

    assert marking == Marking(verdict=Verdict.PARTLY, feedback="Right idea, missing the new id.")
    assert _FREE.question in prompts[0]
    assert _FREE.answer in prompts[0]
    assert "it copies the session" in prompts[0]


@pytest.mark.parametrize("reply", ["no json", '{"verdict": "maybe"}', '{"feedback": "x"}'])
async def test_mark_free_text_unreadable_reply_is_unmarked(db_path: Path, reply: str) -> None:
    q = await _stored(db_path, _FREE)

    async def complete(prompt: str) -> str:
        return reply

    assert await questions.mark(complete, q, "x") == questions.UNMARKED


async def test_mark_free_text_failure_is_unmarked(db_path: Path) -> None:
    q = await _stored(db_path, _FREE)

    async def complete(prompt: str) -> str:
        raise RuntimeError("side model down")

    assert await questions.mark(complete, q, "x") == questions.UNMARKED
