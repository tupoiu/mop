"""Marked question routes: hidden answers, marking, one answer per question."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import sqlite_dal
from app.questions import QuestionDraft
from app.sqlite_dal import create_session

_MC = QuestionDraft(
    question="Which is a coroutine function?",
    options=["def f()", "async def f()"],
    answer="async def f()",
    explanation="Only async def makes a coroutine function.",
)
_FREE = QuestionDraft(
    question="What does await give the loop?",
    options=None,
    answer="A chance to run other tasks.",
    explanation="Awaiting suspends the coroutine.",
)


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture
async def client(
    db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    """Start the app via its ASGI lifespan, yield a client bound to it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(db_file))
    monkeypatch.setenv("MARKED_QUESTIONS", "on")

    from app.main import app

    receive_q: asyncio.Queue[dict] = asyncio.Queue()  # type: ignore[type-arg]
    send_q: asyncio.Queue[dict] = asyncio.Queue()  # type: ignore[type-arg]

    async def _receive() -> dict:  # type: ignore[type-arg]
        return await receive_q.get()

    async def _send(msg: dict) -> None:  # type: ignore[type-arg]
        await send_q.put(msg)

    task = asyncio.ensure_future(
        app({"type": "lifespan", "asgi": {"version": "3.0"}}, _receive, _send)
    )
    await receive_q.put({"type": "lifespan.startup"})
    assert (await send_q.get())["type"] == "lifespan.startup.complete"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as c:
        yield c

    await receive_q.put({"type": "lifespan.shutdown"})
    assert (await send_q.get())["type"] == "lifespan.shutdown.complete"
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def _question(db_file: Path, draft: QuestionDraft) -> tuple[str, int]:
    session = await create_session(db_file)
    row = await sqlite_dal.insert_question(db_file, session_id=session.id, after_ord=3, draft=draft)
    return session.id, row.id


def _patch_complete(monkeypatch: pytest.MonkeyPatch, reply: str | Exception) -> list[Any]:
    calls: list[Any] = []

    async def fake_complete(self: Any, settings: Any, *, prompt: str, model: str) -> str:
        calls.append((prompt, model))
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("app.backends.ClaudeCodeBackend.complete", fake_complete)
    return calls


async def test_model_route_reports_the_setting(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/model")).json()
    assert body["marked_questions"] is True


async def test_list_hides_answer_and_explanation_until_answered(
    client: httpx.AsyncClient, db_file: Path
) -> None:
    session_id, qid = await _question(db_file, _MC)

    resp = await client.get(f"/api/sessions/{session_id}/questions")

    assert resp.status_code == 200
    [q] = resp.json()["questions"]
    assert q["id"] == qid
    assert q["after_ord"] == 3
    assert q["question"] == _MC.question
    assert q["options"] == _MC.options
    assert q["answer"] is None
    assert q["explanation"] is None
    assert q["verdict"] is None


async def test_free_text_answer_never_reaches_the_browser_early(
    client: httpx.AsyncClient, db_file: Path
) -> None:
    session_id, _ = await _question(db_file, _FREE)
    resp = await client.get(f"/api/sessions/{session_id}/questions")
    assert _FREE.answer not in resp.text
    assert _FREE.explanation not in resp.text


async def test_list_404_for_unknown_session(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/sessions/nope/questions")
    assert resp.status_code == 404


async def test_wrong_choice_is_marked_and_reveals_the_answer(
    client: httpx.AsyncClient, db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_complete(monkeypatch, "never")
    session_id, qid = await _question(db_file, _MC)

    resp = await client.post(f"/api/questions/{qid}/answer", json={"answer": "def f()"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "wrong"
    assert body["user_answer"] == "def f()"
    assert body["answer"] == _MC.answer
    assert body["explanation"] == _MC.explanation
    assert body["answered_at"] is not None
    assert calls == []
    # Once answered, the list shows the answer too.
    [listed] = (await client.get(f"/api/sessions/{session_id}/questions")).json()["questions"]
    assert listed == body


async def test_second_answer_is_409(client: httpx.AsyncClient, db_file: Path) -> None:
    _, qid = await _question(db_file, _MC)

    first = await client.post(f"/api/questions/{qid}/answer", json={"answer": "async def f()"})
    second = await client.post(f"/api/questions/{qid}/answer", json={"answer": "def f()"})

    assert first.json()["verdict"] == "correct"
    assert second.status_code == 409


async def test_unknown_question_is_404(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/questions/12345/answer", json={"answer": "x"})
    assert resp.status_code == 404


async def test_blank_answer_is_422(client: httpx.AsyncClient, db_file: Path) -> None:
    _, qid = await _question(db_file, _MC)
    resp = await client.post(f"/api/questions/{qid}/answer", json={"answer": "   "})
    assert resp.status_code == 422
    assert (await sqlite_dal.get_question(db_file, qid)).answered is False  # type: ignore[union-attr]


async def test_free_text_is_marked_by_the_side_model(
    client: httpx.AsyncClient, db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_complete(monkeypatch, '{"verdict": "partly", "feedback": "Half right."}')
    _, qid = await _question(db_file, _FREE)

    resp = await client.post(f"/api/questions/{qid}/answer", json={"answer": "it pauses"})

    body = resp.json()
    assert (body["verdict"], body["feedback"]) == ("partly", "Half right.")
    assert body["answer"] == _FREE.answer
    [(prompt, model)] = calls
    assert model == "claude-haiku-4-5-20251001"
    assert "it pauses" in prompt


async def test_free_text_marking_failure_returns_the_stored_answer(
    client: httpx.AsyncClient, db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_complete(monkeypatch, RuntimeError("side model down"))
    _, qid = await _question(db_file, _FREE)

    resp = await client.post(f"/api/questions/{qid}/answer", json={"answer": "it pauses"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] is None
    assert body["feedback"] is None
    assert body["answer"] == _FREE.answer
    assert body["explanation"] == _FREE.explanation
    assert body["user_answer"] == "it pauses"
