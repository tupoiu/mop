import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from app import questions, sqlite_dal
from app.agent import stream_turn
from app.ally import AllyAnalysis
from app.backends.base import AssistantText, Completed, Delta, WebAccess
from app.backends.claude_code import build_options
from app.config import Settings
from app.events import ErrorEvent, TextEvent, TopicClass
from app.sqlite_dal import SessionRow


@pytest.fixture(autouse=True)
def _stub_analyze(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default: make the side-model deterministic and instant for every turn.

    Individual tests may re-monkeypatch ``app.ally.analyze`` to override.
    """

    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="Test topic", classification=TopicClass.OTHER)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)


def _settings(model: str | None = None) -> Settings:
    return Settings(
        conversations_db_path=Path("/dev/null"),
        anthropic_model=model,
    )


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await sqlite_dal.init_db(path)
    return path


def _assistant(*blocks: Any) -> AssistantMessage:
    return AssistantMessage(
        content=list(blocks),
        model="claude",
        parent_tool_use_id=None,
        error=None,
        usage=None,
        message_id=None,
        stop_reason=None,
        session_id=None,
        uuid=None,
    )


def _user_with_tool_result(tool_use_id: str, content: Any, is_error: bool = False) -> UserMessage:
    return UserMessage(
        content=[ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=is_error)],
        uuid=None,
        parent_tool_use_id=None,
        tool_use_result=None,
    )


def _result(
    session_id: str,
    is_error: bool = False,
    usage: dict[str, Any] | None = None,
) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=100,
        duration_api_ms=80,
        is_error=is_error,
        num_turns=1,
        session_id=session_id,
        stop_reason="end_turn",
        total_cost_usd=0.001,
        usage=usage or {"input_tokens": 10, "output_tokens": 5},
        result=None,
        structured_output=None,
        model_usage=None,
        permission_denials=None,
        deferred_tool_use=None,
        errors=None,
        api_error_status=None,
        uuid=None,
    )


def _patch_query(
    monkeypatch: pytest.MonkeyPatch,
    messages: list[Any],
    capture: list[Any] | None = None,
) -> None:
    async def fake_query(*, prompt: str, options: Any = None) -> AsyncIterator[Any]:
        if capture is not None:
            capture.append(SimpleNamespace(prompt=prompt, options=options))
        for m in messages:
            yield m

    monkeypatch.setattr("app.backends.claude_code.query", fake_query)


# ----- options -----


def test_build_options_includes_mcp_server_and_allowed_tools() -> None:
    from app.tools import discover_tools

    registry = discover_tools()
    options = build_options(_settings(), sdk_session_id=None)
    assert options.mcp_servers == {"local": registry.mcp_server}
    assert options.allowed_tools == [*registry.allowed_tools, "WebSearch"]


def test_build_options_web_access_selects_web_tools() -> None:
    from app.tools import discover_tools

    local = list(discover_tools().allowed_tools)
    both = build_options(_settings(), None, WebAccess(search=True, fetch=True))
    fetch_only = build_options(_settings(), None, WebAccess(search=False, fetch=True))
    offline = build_options(_settings(), None, WebAccess(search=False, fetch=False))
    assert both.allowed_tools == [*local, "WebSearch", "WebFetch"]
    assert fetch_only.allowed_tools == [*local, "WebFetch"]
    assert offline.allowed_tools == local


def test_build_options_omits_resume_when_session_id_is_none() -> None:
    options = build_options(_settings(), sdk_session_id=None)
    assert options.resume is None


def test_build_options_passes_resume_when_session_id_is_set() -> None:
    options = build_options(_settings(), sdk_session_id="sdk-abc")
    assert options.resume == "sdk-abc"


def test_build_options_omits_model_when_none() -> None:
    options = build_options(_settings(model=None), sdk_session_id=None)
    assert options.model is None


def test_build_options_passes_model_when_set() -> None:
    options = build_options(_settings(model="claude-sonnet-4-6"), sdk_session_id=None)
    assert options.model == "claude-sonnet-4-6"


# ----- streaming -----


async def test_happy_path_yields_expected_events_and_persists_rows(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session: SessionRow = await sqlite_dal.create_session(db_path, title="t")

    messages = [
        _assistant(
            TextBlock(text="thinking..."),
            ToolUseBlock(id="t1", name="echo", input={"text": "x"}),
        ),
        _user_with_tool_result("t1", [{"type": "text", "text": "x"}], is_error=False),
        _assistant(TextBlock(text="all done")),
        _result(session_id="sdk-123"),
    ]
    _patch_query(monkeypatch, messages)

    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    kinds = [type(e).__name__ for e in events]
    assert kinds == [
        "AllyMetricsEvent",
        "TextEvent",
        "ToolCallEvent",
        "ToolResultEvent",
        "TextEvent",
        "AllySummaryEvent",
        "DoneEvent",
    ]
    assert events[1].text == "thinking..."  # type: ignore[attr-defined]
    assert events[2].name == "echo"  # type: ignore[attr-defined]
    assert events[3].is_error is False  # type: ignore[attr-defined]
    assert events[3].output == "x"  # type: ignore[attr-defined]
    assert events[4].text == "all done"  # type: ignore[attr-defined]
    assert events[6].session_id == "sdk-123"  # type: ignore[attr-defined]

    rows = await sqlite_dal.list_messages(db_path, session.id)
    assert [r.kind for r in rows] == ["text", "tool_call", "tool_result", "text"]
    assert json.loads(rows[0].content_json) == {"text": "thinking..."}
    assert json.loads(rows[1].content_json) == {
        "id": "t1",
        "name": "echo",
        "input": {"text": "x"},
    }
    assert json.loads(rows[2].content_json) == {
        "tool_use_id": "t1",
        "output": "x",
        "is_error": False,
    }


async def test_first_turn_captures_sdk_session_id(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    assert session.sdk_session_id is None

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-NEW")],
    )
    [_ async for _ in stream_turn(_settings(), db_path, session, "hi")]

    refreshed = await sqlite_dal.get_session(db_path, session.id)
    assert refreshed is not None
    assert refreshed.sdk_session_id == "sdk-NEW"


async def test_resume_uses_existing_sdk_session_id(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    await sqlite_dal.update_session_sdk_id(db_path, session.id, "sdk-EXISTING")
    refreshed = await sqlite_dal.get_session(db_path, session.id)
    assert refreshed is not None

    capture: list[Any] = []
    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-EXISTING")],
        capture=capture,
    )
    [_ async for _ in stream_turn(_settings(), db_path, refreshed, "hi")]

    assert capture[0].options.resume == "sdk-EXISTING"


async def test_error_mid_stream_yields_error_event_and_no_done(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    async def fake_query(*, prompt: str, options: Any = None) -> AsyncIterator[Any]:
        yield _assistant(TextBlock(text="hello"))
        raise RuntimeError("kaboom")

    monkeypatch.setattr("app.backends.claude_code.query", fake_query)

    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    kinds = [type(e).__name__ for e in events]
    assert kinds == ["AllyMetricsEvent", "TextEvent", "ErrorEvent"]
    assert "kaboom" in events[2].message  # type: ignore[attr-defined]

    rows = await sqlite_dal.list_messages(db_path, session.id)
    assert [r.kind for r in rows] == ["text", "error"]
    assert json.loads(rows[1].content_json) == {"message": "kaboom"}


async def test_done_event_carries_usage_and_session_id(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    _patch_query(
        monkeypatch,
        [_result(session_id="sdk-Z", usage={"input_tokens": 99, "output_tokens": 11})],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    kinds = [type(e).__name__ for e in events]
    assert kinds == ["AllyMetricsEvent", "AllySummaryEvent", "DoneEvent"]
    done = events[-1]
    assert done.session_id == "sdk-Z"  # type: ignore[attr-defined]
    assert done.usage == {"input_tokens": 99, "output_tokens": 11}  # type: ignore[attr-defined]
    assert done.is_error is False  # type: ignore[attr-defined]


async def test_completed_turn_logs_one_info_line(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    usage = {"input_tokens": 7, "output_tokens": 3}
    _patch_query(monkeypatch, [_result(session_id="sdk-L", is_error=True, usage=usage)])

    with caplog.at_level(logging.INFO, logger="app.agent"):
        _ = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    records = [r for r in caplog.records if r.name == "app.agent"]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    message = records[0].getMessage()
    assert session.id in message
    assert "sdk-L" in message
    assert "is_error=True" in message
    assert str(usage) in message


async def test_backend_stream_is_closed_when_consumer_stops_early(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    closed: list[bool] = []

    class _Backend:
        async def stream(self, settings: Any, **kwargs: Any) -> AsyncIterator[Delta]:
            try:
                yield Delta(text="first")
                yield Delta(text="never read")
            finally:
                closed.append(True)

    monkeypatch.setattr("app.backends.get_backend", lambda settings: _Backend())

    async with aclosing(stream_turn(_settings(), db_path, session, "hi")) as events:
        async for event in events:
            if isinstance(event, TextEvent):
                break

    # Nothing awaited since the close, so a GC-time finalizer cannot have run it.
    assert closed == [True]


async def _stored(db_path: Path, session_id: str) -> list[tuple[str, dict[str, Any]]]:
    rows = await sqlite_dal.list_messages(db_path, session_id)
    return [(row.kind, json.loads(row.content_json)) for row in rows]


async def test_stopped_turn_keeps_the_text_that_streamed(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop closes the stream mid-block. The text already on screen must survive a reload."""
    session = await sqlite_dal.create_session(db_path, title="t")

    class _Backend:
        async def stream(self, settings: Any, **kwargs: Any) -> AsyncIterator[Any]:
            yield Delta(text="Done part. ")
            yield AssistantText(text="Done part. ")
            yield Delta(text="Half a ")
            yield Delta(text="sentence")
            yield Delta(text=" never read")

    monkeypatch.setattr("app.backends.get_backend", lambda settings: _Backend())

    seen = 0
    async with aclosing(stream_turn(_settings(), db_path, session, "hi")) as events:
        async for event in events:
            seen += isinstance(event, TextEvent)
            if seen == 3:
                break

    assert await _stored(db_path, session.id) == [
        ("text", {"text": "Done part. "}),
        ("text", {"text": "Half a sentence", "partial": True}),
    ]


async def test_error_mid_block_stores_the_partial_text_before_the_error(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    class _Backend:
        async def stream(self, settings: Any, **kwargs: Any) -> AsyncIterator[Any]:
            yield Delta(text="So far so")
            raise RuntimeError("provider went away")

    monkeypatch.setattr("app.backends.get_backend", lambda settings: _Backend())

    events = [e async for e in stream_turn(_settings(), db_path, session, "hi")]

    assert isinstance(events[-1], ErrorEvent)
    assert await _stored(db_path, session.id) == [
        ("text", {"text": "So far so", "partial": True}),
        ("error", {"message": "provider went away"}),
    ]


async def test_completed_turn_stores_no_partial_row(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    class _Backend:
        async def stream(self, settings: Any, **kwargs: Any) -> AsyncIterator[Any]:
            yield Delta(text="All of it.")
            yield AssistantText(text="All of it.")
            yield Completed(session_id="sdk")

    monkeypatch.setattr("app.backends.get_backend", lambda settings: _Backend())

    [_ async for _ in stream_turn(_settings(), db_path, session, "hi")]

    assert await _stored(db_path, session.id) == [("text", {"text": "All of it."})]


async def test_subsequent_turn_touches_session_without_overwriting_sdk_id(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    await sqlite_dal.update_session_sdk_id(db_path, session.id, "sdk-FIXED")
    refreshed = await sqlite_dal.get_session(db_path, session.id)
    assert refreshed is not None

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-FIXED")],
    )
    [_ async for _ in stream_turn(_settings(), db_path, refreshed, "hi")]

    again = await sqlite_dal.get_session(db_path, session.id)
    assert again is not None
    assert again.sdk_session_id == "sdk-FIXED"
    assert again.updated_at >= refreshed.updated_at


# ----- ally events -----


async def _persist_user_text(db_path: Path, session_id: str, text: str) -> None:
    await sqlite_dal.append_message(
        db_path,
        session_id=session_id,
        role="user",
        kind="text",
        content_json=json.dumps({"text": text}),
    )


async def test_first_event_is_metrics_reflecting_sent_user_message(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    # Caller (main.py) persists the user message before stream_turn runs.
    await _persist_user_text(db_path, session.id, "one two three")

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-1")],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "one two three")]

    first = events[0]
    assert type(first).__name__ == "AllyMetricsEvent"
    assert first.message_count == 1  # type: ignore[attr-defined]
    assert first.user_words == 3  # type: ignore[attr-defined]
    assert first.agent_words == 0  # type: ignore[attr-defined]
    assert isinstance(first.uk_time, str)  # type: ignore[attr-defined]
    assert first.uk_time  # type: ignore[attr-defined]


async def test_summary_event_precedes_done_and_carries_analysis_and_refreshed_metrics(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    await _persist_user_text(db_path, session.id, "hello there")

    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="ethical hdmi cables", classification=TopicClass.PHILOSOPHICAL)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="four word reply here")), _result(session_id="sdk-2")],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hello there")]

    kinds = [type(e).__name__ for e in events]
    assert kinds[-2:] == ["AllySummaryEvent", "DoneEvent"]
    summary = events[-2]
    assert summary.topic == "ethical hdmi cables"  # type: ignore[attr-defined]
    assert summary.classification is TopicClass.PHILOSOPHICAL  # type: ignore[attr-defined]
    # Refreshed metrics include the assistant reply persisted during the turn.
    assert summary.message_count == 2  # type: ignore[attr-defined]
    assert summary.user_words == 2  # type: ignore[attr-defined]
    assert summary.agent_words == 4  # type: ignore[attr-defined]


async def test_text_events_precede_summary_event_non_blocking(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="streamed text")), _result(session_id="sdk-3")],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    kinds = [type(e).__name__ for e in events]
    text_idx = kinds.index("TextEvent")
    summary_idx = kinds.index("AllySummaryEvent")
    assert text_idx < summary_idx


async def test_summary_warning_true_when_in_window_and_scientific(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="protein folding", classification=TopicClass.SCIENTIFIC)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)
    monkeypatch.setattr("app.ally.is_in_window", lambda window, now=None: True)

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-4")],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    summary = events[-2]
    assert type(summary).__name__ == "AllySummaryEvent"
    assert summary.warning is True  # type: ignore[attr-defined]


async def test_summary_warning_false_when_outside_window(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="protein folding", classification=TopicClass.SCIENTIFIC)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)
    monkeypatch.setattr("app.ally.is_in_window", lambda window, now=None: False)

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-5")],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    summary = events[-2]
    assert type(summary).__name__ == "AllySummaryEvent"
    assert summary.warning is False  # type: ignore[attr-defined]


async def test_analysis_timeout_falls_back_to_placeholder(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    async def slow_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        await asyncio.sleep(10)
        return AllyAnalysis(topic="never", classification=TopicClass.SCIENTIFIC)

    monkeypatch.setattr("app.ally.analyze", slow_analyze)
    monkeypatch.setattr("app.agent.ANALYSIS_TIMEOUT_SECONDS", 0.01)

    _patch_query(
        monkeypatch,
        [_assistant(TextBlock(text="ok")), _result(session_id="sdk-6")],
    )
    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    kinds = [type(e).__name__ for e in events]
    assert kinds[-2:] == ["AllySummaryEvent", "DoneEvent"]
    summary = events[-2]
    from app.ally import TOPIC_PLACEHOLDER

    assert summary.topic == TOPIC_PLACEHOLDER  # type: ignore[attr-defined]
    assert summary.classification is TopicClass.OTHER  # type: ignore[attr-defined]
    # No orphaned side-model task should survive the turn.
    pending = [t for t in asyncio.all_tasks() if not t.done()]
    assert all(t is asyncio.current_task() for t in pending)


# ----- marked questions (specs/marked-questions/spec.md) -----

_QUESTION_JSON = json.dumps(
    {"question": "Q?", "options": ["a", "b"], "answer": "a", "explanation": "Because."}
)


def _question_settings(on: bool) -> Settings:
    return Settings(
        conversations_db_path=Path("/dev/null"),
        anthropic_model=None,
        marked_questions=on,
    )


def _patch_analysis(
    monkeypatch: pytest.MonkeyPatch, classification: TopicClass, breakpoint: bool
) -> None:
    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="t", classification=classification, breakpoint=breakpoint)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)


def _patch_ask_fork(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def fake_ask_fork(self: Any, settings: Any, **kwargs: Any) -> str:
        calls.append(kwargs)
        return _QUESTION_JSON

    monkeypatch.setattr("app.backends.ClaudeCodeBackend.ask_fork", fake_ask_fork)
    return calls


async def _turn(db_path: Path, session: SessionRow, settings: Settings) -> Any:
    await _persist_user_text(db_path, session.id, "hi")
    events = [ev async for ev in stream_turn(settings, db_path, session, "hi")]
    await asyncio.gather(*questions._tasks)
    return events[-1]


async def test_turn_starts_a_question_when_on_and_gate_breakpoint_pace_pass(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    _patch_analysis(monkeypatch, TopicClass.SCIENTIFIC, breakpoint=True)
    calls = _patch_ask_fork(monkeypatch)
    _patch_query(monkeypatch, [_assistant(TextBlock(text="ok")), _result(session_id="sdk-Q")])

    done = await _turn(db_path, session, _question_settings(on=True))

    assert done.question_pending is True
    assert len(calls) == 1
    assert calls[0]["prompt"] == questions.QUESTION_PROMPT
    assert calls[0]["resume_id"] == "sdk-Q"
    rows = await sqlite_dal.list_messages(db_path, session.id)
    assert [r.ord for r in calls[0]["history"]] == [r.ord for r in rows]
    [stored] = await sqlite_dal.list_questions(db_path, session.id)
    assert stored.after_ord == rows[-1].ord
    assert stored.question == "Q?"


async def test_turn_makes_no_extra_call_when_off(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    _patch_analysis(monkeypatch, TopicClass.SCIENTIFIC, breakpoint=True)
    calls = _patch_ask_fork(monkeypatch)
    _patch_query(monkeypatch, [_assistant(TextBlock(text="ok")), _result(session_id="sdk-Q")])

    done = await _turn(db_path, session, _question_settings(on=False))

    assert done.question_pending is False
    assert calls == []
    assert await sqlite_dal.list_questions(db_path, session.id) == []


@pytest.mark.parametrize(
    ("classification", "breakpoint"),
    [(TopicClass.OTHER, True), (TopicClass.PHILOSOPHICAL, True), (TopicClass.SCIENTIFIC, False)],
)
async def test_turn_skips_the_question_without_gate_and_breakpoint(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, classification: TopicClass, breakpoint: bool
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    _patch_analysis(monkeypatch, classification, breakpoint)
    calls = _patch_ask_fork(monkeypatch)
    _patch_query(monkeypatch, [_assistant(TextBlock(text="ok")), _result(session_id="sdk-Q")])

    done = await _turn(db_path, session, _question_settings(on=True))

    assert done.question_pending is False
    assert calls == []


async def test_turn_skips_the_question_when_one_is_unanswered(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    _patch_analysis(monkeypatch, TopicClass.PROGRAMMING_ADJACENT, breakpoint=True)
    calls = _patch_ask_fork(monkeypatch)
    _patch_query(monkeypatch, [_assistant(TextBlock(text="ok")), _result(session_id="sdk-Q")])
    settings = _question_settings(on=True)

    first = await _turn(db_path, session, settings)
    second = await _turn(db_path, session, settings)

    assert (first.question_pending, second.question_pending) == (True, False)
    assert len(calls) == 1


async def test_a_failing_pace_check_does_not_break_the_turn(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")
    _patch_analysis(monkeypatch, TopicClass.SCIENTIFIC, breakpoint=True)
    calls = _patch_ask_fork(monkeypatch)
    _patch_query(monkeypatch, [_assistant(TextBlock(text="ok")), _result(session_id="sdk-Q")])

    async def broken(path: Any, session_id: Any) -> bool:
        raise RuntimeError("db gone")

    monkeypatch.setattr("app.sqlite_dal.question_pace_state", broken)

    done = await _turn(db_path, session, _question_settings(on=True))

    assert type(done).__name__ == "DoneEvent"
    assert done.question_pending is False
    assert calls == []
