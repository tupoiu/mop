import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from claude_agent_sdk import AssistantMessage, TextBlock

from app import backends, sqlite_dal
from app.agent import stream_turn
from app.ally import AllyAnalysis
from app.backends.base import AssistantText, Completed, Delta
from app.backends.openrouter import OpenRouterBackend, build_messages
from app.config import Settings
from app.events import TopicClass
from app.sqlite_dal import MessageRow


def _settings(backend: str = "openrouter", **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "conversations_db_path": Path("/dev/null"),
        "anthropic_model": None,
        "agent_backend": backend,
        "openrouter_api_key": "or-key",
        "openrouter_base_url": "https://openrouter.test/api/v1",
    }
    return Settings(**{**base, **overrides})


def _msg(role: str, text: str, ord_: int = 1, kind: str = "text") -> MessageRow:
    return MessageRow(
        ord=ord_,
        session_id="s",
        role=role,
        kind=kind,
        content_json=json.dumps({"text": text}),
        created_at="now",
    )


@pytest.fixture(autouse=True)
def _stub_analyze(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="Test topic", classification=TopicClass.OTHER)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await sqlite_dal.init_db(path)
    return path


# ----- selection -----


def test_get_backend_resolves_both_names() -> None:
    assert backends.get_backend(_settings("claude_code")).name == "claude_code"
    assert backends.get_backend(_settings("openrouter")).name == "openrouter"


def test_get_backend_rejects_unknown_name() -> None:
    with pytest.raises(ValueError, match="unknown AGENT_BACKEND"):
        backends.get_backend(_settings("gpt5000"))


# ----- history replay -----


def test_build_messages_replays_transcript_without_duplicating_prompt() -> None:
    history = [_msg("user", "first", 1), _msg("assistant", "reply", 2), _msg("user", "hi", 3)]
    assert build_messages(history, "hi") == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "hi"},
    ]


def test_build_messages_appends_prompt_when_history_lacks_it() -> None:
    assert build_messages([_msg("assistant", "reply", 1)], "hi") == [
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "hi"},
    ]


def test_build_messages_drops_tool_and_blank_rows() -> None:
    history = [_msg("assistant", "call", 1, kind="tool_call"), _msg("user", "   ", 2)]
    assert build_messages(history, "hi") == [{"role": "user", "content": "hi"}]


# ----- streaming -----


def _sse(*payloads: dict[str, Any]) -> bytes:
    lines = [f"data: {json.dumps(p)}\n\n" for p in payloads]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def _mock_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    original = httpx.AsyncClient.__init__

    def patched(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = httpx.MockTransport(_handler)
        original(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched)
    return seen


async def test_stream_yields_deltas_then_assistant_text_and_completed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _sse(
        {"id": "gen-1", "choices": [{"delta": {"content": "Hel"}}]},
        {"id": "gen-1", "choices": [{"delta": {"content": "lo"}}]},
        {"id": "gen-1", "choices": [{"delta": {}}], "usage": {"total_tokens": 7}},
    )
    seen = _mock_transport(monkeypatch, lambda r: httpx.Response(200, content=body))

    events = [
        ev
        async for ev in OpenRouterBackend().stream(
            _settings(), prompt="hi", history=[], resume_id=None
        )
    ]

    assert events == [
        Delta(text="Hel"),
        Delta(text="lo"),
        AssistantText(text="Hello"),
        Completed(session_id="gen-1", usage={"total_tokens": 7}, is_error=False),
    ]
    request = seen[0]
    assert str(request.url) == "https://openrouter.test/api/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer or-key"
    assert json.loads(request.content)["stream"] is True


async def test_stream_skips_unparseable_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    body = (
        b": keepalive\n\n"
        b"data: not json\n\n"
        b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
        b"data: [DONE]\n\n"
    )
    _mock_transport(monkeypatch, lambda r: httpx.Response(200, content=body))

    events = [
        ev
        async for ev in OpenRouterBackend().stream(
            _settings(), prompt="hi", history=[], resume_id=None
        )
    ]
    assert events[0] == Delta(text="x")


async def test_stream_raises_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_transport(monkeypatch, lambda r: httpx.Response(401, content=b"no key"))

    with pytest.raises(RuntimeError, match="OpenRouter returned 401"):
        async for _ in OpenRouterBackend().stream(
            _settings(), prompt="hi", history=[], resume_id=None
        ):
            pass


async def test_complete_returns_message_content(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"choices": [{"message": {"content": "topic"}}]}
    _mock_transport(monkeypatch, lambda r: httpx.Response(200, json=payload))

    text = await OpenRouterBackend().complete(_settings(), prompt="p", model="m")
    assert text == "topic"


# ----- integration through stream_turn -----


async def test_stream_turn_over_openrouter_emits_same_event_contract(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await sqlite_dal.create_session(db_path, title="t")

    async def fake_stream(
        self: Any,
        settings: Any,
        *,
        prompt: str,
        history: Any,
        resume_id: str | None,
        web: Any = None,
        tool_context: Any = None,
    ) -> AsyncIterator[Any]:
        yield Delta(text="Hel")
        yield Delta(text="lo")
        yield AssistantText(text="Hello")
        yield Completed(session_id="gen-9", usage={"total_tokens": 3})

    monkeypatch.setattr(OpenRouterBackend, "stream", fake_stream)

    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    assert [type(e).__name__ for e in events] == [
        "AllyMetricsEvent",
        "TextEvent",
        "TextEvent",
        "AllySummaryEvent",
        "DoneEvent",
    ]
    assert events[-1].session_id == "gen-9"  # type: ignore[attr-defined]

    rows = await sqlite_dal.list_messages(db_path, session.id)
    assert [r.kind for r in rows] == ["text"]
    assert json.loads(rows[0].content_json) == {"text": "Hello"}


def test_get_model_reports_configured_model() -> None:
    assert backends.OpenRouterBackend().get_model(_settings(openrouter_model="x/y")) == "x/y"
    claude = backends.ClaudeCodeBackend()
    assert claude.get_model(_settings("claude_code", anthropic_model="claude-opus-5")) == (
        "claude-opus-5"
    )
    assert claude.get_model(_settings("claude_code")) == "CLI default"


# ----- ask_fork -----


async def test_openrouter_ask_fork_replays_history_plus_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"choices": [{"message": {"content": '{"question": null}'}}]}
    seen = _mock_transport(monkeypatch, lambda r: httpx.Response(200, json=payload))
    history = [_msg("user", "hi", 1), _msg("assistant", "hello", 2)]

    text = await OpenRouterBackend().ask_fork(
        _settings(openrouter_model="x/chat"), prompt="Pause.", history=history, resume_id="gen-1"
    )

    assert text == '{"question": null}'
    body = json.loads(seen[0].content)
    assert body["model"] == "x/chat"
    assert "stream" not in body
    assert body["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "Pause."},
    ]


async def test_claude_code_ask_fork_forks_the_session_without_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from claude_agent_sdk import AssistantMessage, TextBlock

    seen: list[tuple[str, Any]] = []

    async def fake_query(*, prompt: str, options: Any = None) -> AsyncIterator[Any]:
        seen.append((prompt, options))
        yield AssistantMessage(content=[TextBlock(text="{}")], model="claude")

    monkeypatch.setattr("app.backends.claude_code.query", fake_query)

    text = await backends.ClaudeCodeBackend().ask_fork(
        _settings("claude_code", anthropic_model="claude-x"),
        prompt="Pause.",
        history=[_msg("user", "not replayed", 1)],
        resume_id="sdk-1",
    )

    assert text == "{}"
    prompt, options = seen[0]
    assert prompt == "Pause."
    assert options.resume == "sdk-1"
    assert options.fork_session is True
    assert options.tools == []
    assert options.max_turns == 1
    assert options.mcp_servers == {}
    assert options.allowed_tools == []
    assert options.model == "claude-x"


async def test_claude_code_ask_fork_needs_a_session() -> None:
    with pytest.raises(ValueError, match="fork"):
        await backends.ClaudeCodeBackend().ask_fork(
            _settings("claude_code"), prompt="p", history=[], resume_id=None
        )


# ----- complete() with a system prompt -----


async def test_openrouter_complete_sends_the_system_prompt_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    _mock_transport(monkeypatch, reply)

    await OpenRouterBackend().complete(_settings(), prompt="p", model="m", system="be brief")
    assert sent[0]["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "p"},
    ]


async def test_claude_code_complete_with_a_system_prompt_has_no_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    async def fake_query(*, prompt: str, options: Any = None) -> AsyncIterator[Any]:
        seen.append(options)
        yield AssistantMessage(content=[TextBlock(text="ok")], model="m")

    monkeypatch.setattr("app.backends.claude_code.query", fake_query)

    backend = backends.ClaudeCodeBackend()
    settings = _settings("claude_code")
    assert await backend.complete(settings, prompt="p", model="m") == "ok"
    assert await backend.complete(settings, prompt="p", model="m", system="be brief") == "ok"
    plain, with_system = seen
    assert plain.system_prompt is None
    assert (with_system.system_prompt, with_system.tools, with_system.max_turns) == (
        "be brief",
        [],
        1,
    )
