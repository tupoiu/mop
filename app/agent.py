import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable
from functools import partial
from pathlib import Path
from typing import Any, TypedDict

from app import ally, backends, questions, sqlite_dal
from app.backends.base import (
    DEFAULT_WEB,
    AssistantText,
    Completed,
    Delta,
    ToolCall,
    ToolResult,
    WebAccess,
)
from app.config import Settings
from app.events import (
    DoneEvent,
    ErrorEvent,
    SSEEvent,
    TextEvent,
    ToolCallEvent,
    ToolResultEvent,
)
from app.sqlite_dal import MessageRow, SessionRow
from app.tools._context import ToolContext

logger = logging.getLogger(__name__)

# Upper bound on how long the streaming turn waits for the side-model analysis
# at completion. Referenced via the module global at call time so it can be
# monkeypatched in tests.
ANALYSIS_TIMEOUT_SECONDS = 8.0


class _ToolCallPayload(TypedDict):
    id: str
    name: str
    input: dict[str, Any]


class _ToolResultPayload(TypedDict):
    tool_use_id: str
    output: str
    is_error: bool


async def _start_question(
    settings: Settings,
    db_path: Path,
    session_id: str,
    completed: Completed,
    analysis: ally.AllyAnalysis,
    messages: list[MessageRow],
) -> bool:
    """Start writing a marked question when gate, breakpoint and pace pass. Never raises."""
    if completed.is_error or not messages:
        return False
    if not (questions.gate(analysis.classification) and analysis.breakpoint):
        return False
    try:
        pace = await sqlite_dal.question_pace_state(db_path, session_id)
        if not questions.may_ask(session_id, pace):
            return False
        backend = backends.get_backend(settings)

        async def ask(prompt: str) -> str:
            return await backend.ask_fork(
                settings, prompt=prompt, history=messages, resume_id=completed.session_id
            )

        store = partial(
            sqlite_dal.insert_question, db_path, session_id=session_id, after_ord=messages[-1].ord
        )
        questions.start_writing(ask, store, session_id=session_id)
    except Exception:
        logger.warning("marked question not started session=%s", session_id, exc_info=True)
        return False
    return True


async def stream_turn(
    settings: Settings,
    db_path: Path,
    session: SessionRow,
    user_content: str,
    web: WebAccess = DEFAULT_WEB,
    voice_call_log: Callable[[], str] | None = None,
) -> AsyncGenerator[SSEEvent, None]:
    backend = backends.get_backend(settings)
    if session.model:
        # Everything below, the marked question included, uses the chat's own model.
        settings = backend.with_model(settings, session.model)
    sdk_session_id_persisted = session.sdk_session_id is not None

    streamed_any_text = False
    # Text streamed to the browser that no stored row covers yet.
    unsaved: list[str] = []

    async def save_partial() -> None:
        """Store text that streamed but whose block never completed (Stop, disconnect, error)."""
        text = "".join(unsaved)
        unsaved.clear()
        if text.strip():
            await sqlite_dal.append_message(
                db_path,
                session_id=session.id,
                role="assistant",
                kind="text",
                content_json=json.dumps({"text": text, "partial": True}),
            )

    # Emit metrics first so the panel reflects the just-sent user message
    # (already persisted by the caller) before the assistant reply completes.
    messages = await sqlite_dal.list_messages(db_path, session.id)
    yield ally.metrics_event(messages)

    # Launch the side-model analysis concurrently so streamed text is never
    # delayed; it is awaited only at turn completion.
    window = ally.parse_late_window(settings.ally_late_window)
    analysis_task: asyncio.Task[ally.AllyAnalysis] = asyncio.create_task(
        ally.analyze(settings, messages)
    )

    backend_events = backend.stream(
        settings,
        prompt=user_content,
        history=messages,
        resume_id=session.sdk_session_id,
        web=web,
        tool_context=ToolContext(
            db_path=db_path,
            session_id=session.id,
            blocks_backup_dir=settings.blocks_backup_dir,
            web_fetch=web.fetch,
            voice_call_log=voice_call_log,
        ),
    )
    try:
        async for event in backend_events:
            if isinstance(event, Delta):
                streamed_any_text = True
                unsaved.append(event.text)
                yield TextEvent(text=event.text, message_ord=0)
            elif isinstance(event, AssistantText):
                unsaved.clear()
                row = await sqlite_dal.append_message(
                    db_path,
                    session_id=session.id,
                    role="assistant",
                    kind="text",
                    content_json=json.dumps({"text": event.text}),
                )
                # Only emit if text wasn't already streamed via deltas.
                if not streamed_any_text:
                    yield TextEvent(text=event.text, message_ord=row.ord)
            elif isinstance(event, ToolCall):
                payload: _ToolCallPayload = {
                    "id": event.id,
                    "name": event.name,
                    "input": event.input,
                }
                row = await sqlite_dal.append_message(
                    db_path,
                    session_id=session.id,
                    role="assistant",
                    kind="tool_call",
                    content_json=json.dumps(payload),
                )
                yield ToolCallEvent(
                    id=event.id,
                    name=event.name,
                    input=event.input,
                    message_ord=row.ord,
                )
            elif isinstance(event, ToolResult):
                tr_payload: _ToolResultPayload = {
                    "tool_use_id": event.tool_use_id,
                    "output": event.output,
                    "is_error": event.is_error,
                }
                row = await sqlite_dal.append_message(
                    db_path,
                    session_id=session.id,
                    role="user",
                    kind="tool_result",
                    content_json=json.dumps(tr_payload),
                )
                yield ToolResultEvent(
                    tool_use_id=event.tool_use_id,
                    output=event.output,
                    is_error=event.is_error,
                    message_ord=row.ord,
                )
            elif isinstance(event, Completed):
                logger.info(
                    "turn complete session=%s backend_session=%s is_error=%s usage=%s",
                    session.id,
                    event.session_id,
                    event.is_error,
                    event.usage,
                )
                if not sdk_session_id_persisted:
                    await sqlite_dal.update_session_sdk_id(db_path, session.id, event.session_id)
                    sdk_session_id_persisted = True
                else:
                    await sqlite_dal.touch_session(db_path, session.id)
                try:
                    analysis = await asyncio.wait_for(analysis_task, ANALYSIS_TIMEOUT_SECONDS)
                except Exception:
                    # Timeout or any failure → graceful placeholder; the panel
                    # and DoneEvent still emit (Reqs 2.3, 3.3, 8.3).
                    analysis_task.cancel()
                    analysis = ally.PLACEHOLDER_ANALYSIS
                if session.title is None and analysis.topic != ally.TOPIC_PLACEHOLDER:
                    await sqlite_dal.update_session_title(db_path, session.id, analysis.topic)

                # Recompute over the updated history (now includes the reply).
                updated = await sqlite_dal.list_messages(db_path, session.id)
                question_pending = settings.marked_questions and await _start_question(
                    settings, db_path, session.id, event, analysis, updated
                )
                yield ally.summary_event(updated, analysis, window)
                yield DoneEvent(
                    session_id=event.session_id,
                    usage=event.usage,
                    is_error=event.is_error,
                    question_pending=question_pending,
                )
                return
    except Exception as exc:
        logger.exception("agent stream failed for session %s", session.id)
        # The partial reply comes before the error row, as it did on screen.
        await save_partial()
        await sqlite_dal.append_message(
            db_path,
            session_id=session.id,
            role="assistant",
            kind="error",
            content_json=json.dumps({"message": str(exc)}),
        )
        yield ErrorEvent(message=str(exc))
        return
    finally:
        # Guarantee no orphaned side-model task on any exit path
        # (error, early return, or generator close) — Req 8.3.
        if not analysis_task.done():
            analysis_task.cancel()
            try:
                await analysis_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("ally analysis task failed during cleanup", exc_info=True)
        # Close the backend stream now, not at GC.
        await backend_events.aclose()
        # Shielded: a disconnect may cancel this task, and the write must still land.
        await asyncio.shield(save_partial())
