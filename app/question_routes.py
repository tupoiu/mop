"""HTTP routes for marked questions. See ``specs/marked-questions/spec.md``.

An unanswered question is served without its answer and explanation.
"""

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app import questions, sqlite_dal
from app.backends import get_backend
from app.config import Settings
from app.questions import QuestionRow, Verdict
from app.sqlite_dal import get_session

_ANSWER_MAX_CHARS = 2000


class QuestionOut(TypedDict):
    id: int
    session_id: str
    after_ord: int
    question: str
    options: list[str] | None
    # Null until the question is answered.
    answer: str | None
    explanation: str | None
    user_answer: str | None
    verdict: Verdict | None
    feedback: str | None
    created_at: str
    answered_at: str | None


class QuestionListOut(TypedDict):
    questions: list[QuestionOut]


class _AnswerBody(BaseModel):
    answer: str = Field(max_length=_ANSWER_MAX_CHARS)


def question_out(q: QuestionRow) -> QuestionOut:
    return QuestionOut(
        id=q.id,
        session_id=q.session_id,
        after_ord=q.after_ord,
        question=q.question,
        options=q.options,
        answer=q.answer if q.answered else None,
        explanation=q.explanation if q.answered else None,
        user_answer=q.user_answer,
        verdict=q.verdict,
        feedback=q.feedback,
        created_at=q.created_at,
        answered_at=q.answered_at,
    )


api = APIRouter(prefix="/api")


@api.get("/sessions/{session_id}/questions")
async def _list_questions(request: Request, session_id: str) -> QuestionListOut:
    db = request.app.state.settings.conversations_db_path
    if await get_session(db, session_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    rows = await sqlite_dal.list_questions(db, session_id)
    return QuestionListOut(questions=[question_out(q) for q in rows])


@api.post("/questions/{question_id}/answer")
async def _answer(request: Request, question_id: int, body: _AnswerBody) -> QuestionOut:
    settings: Settings = request.app.state.settings
    db = settings.conversations_db_path
    question = await sqlite_dal.get_question(db, question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="question not found")
    if question.answered:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="already answered")
    user_answer = body.answer.strip()
    if not user_answer:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="empty answer"
        )

    backend = get_backend(settings)

    async def complete(prompt: str) -> str:
        return await backend.complete(settings, prompt=prompt, model=settings.ally_summary_model)

    marking = await questions.mark(complete, question, user_answer)
    stored = await sqlite_dal.record_question_answer(db, question_id, user_answer, marking)
    if stored is None:
        # Another answer won the race while this one was being marked.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="already answered")
    return question_out(stored)
