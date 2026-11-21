"""Tool use on the openrouter backend: the call loop and history replay."""

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import blocks, sqlite_dal
from app.agent import stream_turn
from app.ally import AllyAnalysis
from app.backends.base import AssistantText, BackendEvent, Completed, Delta, ToolCall, ToolResult
from app.backends.openrouter import (
    MAX_TOOL_ROUNDS,
    TOOL_LIMIT_MESSAGE,
    OpenRouterBackend,
    build_messages,
)
from app.events import TopicClass
from app.sqlite_dal import MessageRow, create_session, init_db
from app.tools import ToolContext
from app.tools._openai import FunctionToolset
from tests.test_backends import _mock_transport, _msg, _settings, _sse

ECHO = "mcp__local__echo"


# ----- a scripted provider -----


def _text(text: str, id_: str = "gen-1") -> dict[str, Any]:
    return {"id": id_, "choices": [{"delta": {"content": text}}]}


def _frag(
    index: int,
    *,
    id_: str | None = None,
    name: str | None = None,
    args: str | None = None,
    gen: str = "gen-1",
) -> dict[str, Any]:
    fragment: dict[str, Any] = {"index": index, "function": {}}
    if id_ is not None:
        fragment["id"] = id_
        fragment["type"] = "function"
    if name is not None:
        fragment["function"]["name"] = name
    if args is not None:
        fragment["function"]["arguments"] = args
    return {"id": gen, "choices": [{"delta": {"tool_calls": [fragment]}}]}


def _finish(reason: str, usage: dict[str, Any] | None = None, gen: str = "gen-1") -> dict[str, Any]:
    chunk: dict[str, Any] = {"id": gen, "choices": [{"delta": {}, "finish_reason": reason}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


def _echo_call(call_id: str, text: str, gen: str = "gen-1") -> bytes:
    return _sse(
        _frag(0, id_=call_id, name=ECHO, args="", gen=gen),
        _frag(0, args=json.dumps({"text": text}), gen=gen),
        _finish("tool_calls", gen=gen),
    )


def _script(monkeypatch: pytest.MonkeyPatch, *bodies: bytes | httpx.Response) -> list[Any]:
    """Answer each request with the next body. Returns the request JSON bodies."""
    queue = list(bodies)
    sent: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = queue.pop(0)
        return body if isinstance(body, httpx.Response) else httpx.Response(200, content=body)

    _mock_transport(monkeypatch, handler)
    return sent


async def _run(
    backend: OpenRouterBackend | None = None,
    ctx: ToolContext | None = None,
    history: list[MessageRow] | None = None,
    **settings: Any,
) -> list[BackendEvent]:
    backend = backend or OpenRouterBackend()
    return [
        ev
        async for ev in backend.stream(
            _settings(**settings),
            prompt="hi",
            history=history or [],
            resume_id=None,
            tool_context=ctx,
        )
    ]


@pytest.fixture
async def ctx(tmp_path: Path) -> ToolContext:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    session = await create_session(db_path, title="t")
    return ToolContext(db_path=db_path, session_id=session.id, blocks_backup_dir=tmp_path / "bk")


# ----- the loop -----


async def test_single_tool_round(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _script(monkeypatch, _echo_call("call_a", "ping"), _sse(_text("pong", "gen-2")))

    events = await _run()

    assert events == [
        ToolCall(id="call_a", name=ECHO, input={"text": "ping"}),
        ToolResult(tool_use_id="call_a", output="ping", is_error=False),
        Delta(text="pong"),
        AssistantText(text="pong"),
        Completed(session_id="gen-2", usage={}, is_error=False),
    ]
    assert ECHO in [t["function"]["name"] for t in sent[0]["tools"]]
    assert sent[1]["messages"] == [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_a",
                    "type": "function",
                    "function": {"name": ECHO, "arguments": '{"text": "ping"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_a", "content": "ping"},
    ]


async def test_two_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _script(monkeypatch, _echo_call("a", "one"), _echo_call("b", "two"), _sse(_text("done")))

    events = await _run()

    assert [type(e).__name__ for e in events] == [
        "ToolCall",
        "ToolResult",
        "ToolCall",
        "ToolResult",
        "Delta",
        "AssistantText",
        "Completed",
    ]
    assert [m["role"] for m in sent[2]["messages"]] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]


async def test_parallel_calls_with_interleaved_fragments(monkeypatch: pytest.MonkeyPatch) -> None:
    round_one = _sse(
        _frag(0, id_="a", name=ECHO, args=""),
        _frag(1, id_="b", name=ECHO, args='{"te'),
        _frag(0, args='{"text": "x"}'),
        _frag(1, args='xt": "y"}'),
        _finish("tool_calls"),
    )
    sent = _script(monkeypatch, round_one, _sse(_text("ok")))

    events = await _run()

    assert events[:4] == [
        ToolCall(id="a", name=ECHO, input={"text": "x"}),
        ToolCall(id="b", name=ECHO, input={"text": "y"}),
        ToolResult(tool_use_id="a", output="x", is_error=False),
        ToolResult(tool_use_id="b", output="y", is_error=False),
    ]
    assistant = sent[1]["messages"][1]
    assert [c["id"] for c in assistant["tool_calls"]] == ["a", "b"]
    assert [m["tool_call_id"] for m in sent[1]["messages"][2:]] == ["a", "b"]


async def test_arguments_split_across_many_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    pieces = ['{"', "text", '": "', "hel", "lo", '"}']
    round_one = _sse(
        _frag(0, id_="a", name=ECHO),
        *[_frag(0, args=p) for p in pieces],
        _finish("tool_calls"),
    )
    _script(monkeypatch, round_one, _sse(_text("ok")))

    events = await _run()

    assert events[0] == ToolCall(id="a", name=ECHO, input={"text": "hello"})
    assert events[1] == ToolResult(tool_use_id="a", output="hello", is_error=False)


async def test_calls_count_without_a_tool_calls_finish_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    round_one = _sse(_frag(0, id_="a", name=ECHO, args='{"text": "x"}'), _finish("stop"))
    _script(monkeypatch, round_one, _sse(_text("ok")))

    events = await _run()

    assert isinstance(events[0], ToolCall)


async def test_text_and_tool_call_in_one_round(monkeypatch: pytest.MonkeyPatch) -> None:
    round_one = _sse(
        _text("Let me check."),
        _frag(0, id_="a", name=ECHO, args='{"text": "x"}'),
        _finish("tool_calls"),
    )
    sent = _script(monkeypatch, round_one, _sse(_text("Done.")))

    events = await _run()

    assert events == [
        Delta(text="Let me check."),
        AssistantText(text="Let me check."),
        ToolCall(id="a", name=ECHO, input={"text": "x"}),
        ToolResult(tool_use_id="a", output="x", is_error=False),
        Delta(text="Done."),
        AssistantText(text="Done."),
        Completed(session_id="gen-1", usage={}, is_error=False),
    ]
    assert sent[1]["messages"][1]["content"] == "Let me check."


async def test_unparseable_arguments_become_an_error_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    round_one = _sse(_frag(0, id_="a", name=ECHO, args='{"text": '), _finish("tool_calls"))
    sent = _script(monkeypatch, round_one, _sse(_text("sorry")))

    events = await _run()

    assert events[0] == ToolCall(id="a", name=ECHO, input={})
    result = events[1]
    assert isinstance(result, ToolResult)
    assert result.is_error
    assert sent[1]["messages"][1]["tool_calls"][0]["function"]["arguments"] == "{}"


async def test_missing_call_id_is_filled_in(monkeypatch: pytest.MonkeyPatch) -> None:
    round_one = _sse(_frag(0, name=ECHO, args='{"text": "x"}'), _finish("tool_calls"))
    _script(monkeypatch, round_one, _sse(_text("ok")))

    events = await _run()

    assert events[0] == ToolCall(id="call_1_0", name=ECHO, input={"text": "x"})
    assert events[1] == ToolResult(tool_use_id="call_1_0", output="x", is_error=False)


async def test_round_cap_stops_calling_tools(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rounds = [_echo_call(f"c{n}", str(n)) for n in range(MAX_TOOL_ROUNDS + 1)]
    sent = _script(monkeypatch, *rounds)

    with caplog.at_level(logging.WARNING):
        events = await _run()

    assert len(sent) == MAX_TOOL_ROUNDS + 1
    assert sum(isinstance(e, ToolCall) for e in events) == MAX_TOOL_ROUNDS
    assert sum(isinstance(e, ToolResult) for e in events) == MAX_TOOL_ROUNDS
    assert events[-3:] == [
        Delta(text=TOOL_LIMIT_MESSAGE),
        AssistantText(text=TOOL_LIMIT_MESSAGE),
        Completed(session_id="gen-1", usage={}, is_error=False),
    ]
    assert "tool-call limit" in caplog.text


async def test_usage_is_summed_across_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    first = {
        "prompt_tokens": 10,
        "completion_tokens": 2,
        "total_tokens": 12,
        "cost": 0.5,
        "prompt_tokens_details": {"cached_tokens": 1},
    }
    second = {
        "prompt_tokens": 20,
        "completion_tokens": 3,
        "total_tokens": 23,
        "cost": 0.25,
        "prompt_tokens_details": {"cached_tokens": 4},
    }
    round_one = _sse(
        _frag(0, id_="a", name=ECHO, args='{"text": "x"}', gen="gen-1"),
        _finish("tool_calls", usage=first, gen="gen-1"),
    )
    round_two = _sse(_text("ok", "gen-2"), _finish("stop", usage=second, gen="gen-2"))
    _script(monkeypatch, round_one, round_two)

    events = await _run()

    assert events[-1] == Completed(
        session_id="gen-2",
        usage={
            "prompt_tokens": 30,
            "completion_tokens": 5,
            "total_tokens": 35,
            "cost": 0.75,
            "prompt_tokens_details": {"cached_tokens": 5},
        },
        is_error=False,
    )


async def test_tools_key_is_omitted_without_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = FunctionToolset(tools={}, definitions=[])
    monkeypatch.setattr("app.backends.openrouter.function_toolset", lambda ctx: empty)
    sent = _script(monkeypatch, _sse(_text("ok")))

    await _run()

    assert "tools" not in sent[0]


async def test_a_block_created_through_the_loop(
    monkeypatch: pytest.MonkeyPatch, ctx: ToolContext
) -> None:
    args = json.dumps({"title": "Clock", "html": "<h1>Tick</h1>"})
    round_one = _sse(
        _frag(0, id_="call_blk", name="mcp__local__create_html_block", args=args[:10]),
        _frag(0, args=args[10:]),
        _finish("tool_calls"),
    )
    _script(monkeypatch, round_one, _sse(_text("Here it is.")))

    events = await _run(ctx=ctx)

    result = events[1]
    assert isinstance(result, ToolResult)
    assert not result.is_error
    ref = json.loads(result.output)["mop_block"]
    assert ref == {
        "id": ref["id"],
        "version": 1,
        "title": "Clock",
        "url": blocks.version_url(ref["id"], 1),
    }
    stored = await sqlite_dal.get_block(ctx.db_path, ref["id"])
    assert stored is not None
    assert stored.session_id == ctx.session_id
    assert await sqlite_dal.get_block_html(ctx.db_path, ref["id"]) == "<h1>Tick</h1>"


async def test_history_with_tool_rows_is_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _script(monkeypatch, _sse(_text("ok")))
    history = [_msg("user", "go", 1), *_exchange("a", "x", 2), _msg("user", "hi", 4)]

    await _run(history=history)

    assert [m["role"] for m in sent[0]["messages"]] == ["user", "assistant", "tool", "user"]


# ----- models without tool support -----

NO_TOOLS = httpx.Response(
    404, json={"error": {"message": "No endpoints found that support tool use"}}
)


async def test_no_tool_support_retries_once_without_tools(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sent = _script(monkeypatch, NO_TOOLS, _sse(_text("plain")), _sse(_text("again")))
    history = [_msg("user", "go", 1), *_exchange("a", "x", 2), _msg("user", "hi", 4)]
    backend = OpenRouterBackend()

    with caplog.at_level(logging.WARNING):
        first = await _run(backend, history=history, openrouter_model="small/model")
        second = await _run(backend, history=history, openrouter_model="small/model")

    assert first == [
        Delta(text="plain"),
        AssistantText(text="plain"),
        Completed(session_id="gen-1", usage={}, is_error=False),
    ]
    assert second[1] == AssistantText(text="again")
    assert "tools" in sent[0]
    # Without tools the replay is text only.
    for request in sent[1:]:
        assert "tools" not in request
        assert [m["role"] for m in request["messages"]] == ["user", "user"]
    assert caplog.text.count("does not support tools") == 1


async def test_no_tool_memory_is_per_model(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _script(monkeypatch, NO_TOOLS, _sse(_text("a")), _sse(_text("b")))
    backend = OpenRouterBackend()

    await _run(backend, openrouter_model="small/model")
    await _run(backend, openrouter_model="big/model")

    assert "tools" in sent[2]


async def test_other_http_errors_do_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _script(monkeypatch, httpx.Response(404, content=b"model not found"))

    with pytest.raises(RuntimeError, match="OpenRouter returned 404"):
        await _run()
    assert len(sent) == 1


async def test_tool_error_after_the_first_round_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _script(monkeypatch, _echo_call("a", "x"), httpx.Response(400, content=b"bad tool message"))

    with pytest.raises(RuntimeError, match="OpenRouter returned 400"):
        await _run()


# ----- history replay -----


def _row(role: str, kind: str, payload: dict[str, Any], ord_: int) -> MessageRow:
    return MessageRow(
        ord=ord_,
        session_id="s",
        role=role,  # type: ignore[arg-type]
        kind=kind,  # type: ignore[arg-type]
        content_json=json.dumps(payload),
        created_at="now",
    )


def _call_row(call_id: str, input_: dict[str, Any], ord_: int = 1) -> MessageRow:
    return _row("assistant", "tool_call", {"id": call_id, "name": ECHO, "input": input_}, ord_)


def _result_row(call_id: str, output: str, ord_: int = 1) -> MessageRow:
    payload = {"tool_use_id": call_id, "output": output, "is_error": False}
    return _row("user", "tool_result", payload, ord_)


def _exchange(call_id: str, text: str, ord_: int = 1) -> list[MessageRow]:
    return [_call_row(call_id, {"text": text}, ord_), _result_row(call_id, text, ord_ + 1)]


def _assistant_calls(content: str | None, *calls: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": ECHO, "arguments": json.dumps(input_)},
            }
            for call_id, input_ in calls
        ],
    }


def _tool(call_id: str, content: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def test_replay_orders_calls_and_results() -> None:
    history = [
        _msg("user", "go"),
        _msg("assistant", "Checking."),
        *_exchange("a", "x"),
        _msg("assistant", "Done."),
        _msg("user", "hi"),
    ]
    assert build_messages(history, "hi", with_tools=True) == [
        {"role": "user", "content": "go"},
        _assistant_calls("Checking.", ("a", {"text": "x"})),
        _tool("a", "x"),
        {"role": "assistant", "content": "Done."},
        {"role": "user", "content": "hi"},
    ]


def test_replay_groups_parallel_calls_and_splits_rounds() -> None:
    history = [
        _msg("user", "go"),
        _call_row("a", {"text": "1"}),
        _call_row("b", {"text": "2"}),
        _result_row("a", "1"),
        _result_row("b", "2"),
        # The claude_code backend stores a call and its result one after the other.
        *_exchange("c", "3"),
    ]
    assert build_messages(history, "next", with_tools=True) == [
        {"role": "user", "content": "go"},
        _assistant_calls(None, ("a", {"text": "1"}), ("b", {"text": "2"})),
        _tool("a", "1"),
        _tool("b", "2"),
        _assistant_calls(None, ("c", {"text": "3"})),
        _tool("c", "3"),
        {"role": "user", "content": "next"},
    ]


def test_replay_drops_orphans_and_errors() -> None:
    history = [
        _msg("user", "go"),
        _msg("assistant", "Let me look."),
        _call_row("stopped", {"text": "x"}),  # the turn was stopped mid-tool
        _row("assistant", "error", {"message": "boom"}, 1),
        _msg("user", "again"),
        _result_row("lost", "y"),  # its call was cut off
        _call_row("a", {"text": "1"}),
        _call_row("b", {"text": "2"}),
        _result_row("a", "1"),
    ]
    assert build_messages(history, "hi", with_tools=True) == [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "Let me look."},
        {"role": "user", "content": "again"},
        _assistant_calls(None, ("a", {"text": "1"})),
        _tool("a", "1"),
        {"role": "user", "content": "hi"},
    ]


def test_replay_without_tools_drops_tool_rows() -> None:
    history = [_msg("user", "go"), _msg("assistant", "Checking."), *_exchange("a", "x")]
    assert build_messages(history, "hi") == [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "Checking."},
        {"role": "user", "content": "hi"},
    ]


def test_cap_does_not_split_a_call_from_its_result() -> None:
    texts = [_msg("assistant" if n % 2 else "user", f"m{n}") for n in range(59)]
    history = [_msg("user", "go"), *_exchange("a", "x"), *texts]

    messages = build_messages(history, "m58", with_tools=True)

    # 59 texts fit. The two-message exchange would make 61, so it goes whole.
    assert len(messages) == 59
    assert all(m["role"] != "tool" and "tool_calls" not in m for m in messages)

    shorter = build_messages(history[:1] + history[1:3] + texts[1:], "m58", with_tools=True)
    assert len(shorter) == 60
    assert "tool_calls" in shorter[0]
    assert shorter[1]["role"] == "tool"


def test_replay_shortens_long_arguments_and_results() -> None:
    long_html = "x" * 2_500
    input_ = {"title": "T", "html": long_html, "parts": [{"body": "y" * 2_001}, "short"]}
    history = [
        _msg("user", "go"),
        _call_row("a", input_),
        _result_row("a", "z" * 5_000),
    ]

    messages = build_messages(history, "hi", with_tools=True)

    call = messages[1]
    assert "tool_calls" in call
    arguments = json.loads(call["tool_calls"][0]["function"]["arguments"])
    assert arguments == {
        "title": "T",
        "html": "[2500 characters omitted from history]",
        "parts": [{"body": "[2001 characters omitted from history]"}, "short"],
    }
    result = messages[2]
    assert result["content"].startswith("z" * 4_000 + "\n[Shortened in this replay.")
    assert "returned 5,000 characters, and you read all of them" in result["content"]


@pytest.mark.xfail(strict=True, reason="Not fixed yet: the replay keeps only the page's start.")
def test_replay_keeps_the_source_of_a_fact_the_reply_quoted() -> None:
    # Voice study 5b. In turn 2 Chat read the Asian elephant page and quoted a figure
    # from deep inside it. In turn 3 the replay showed only the first 4,000 characters.
    # Chat could not find the figure, and told the user it had come from memory.
    source = (
        "About half of the global zoo elephant population is kept in European zoos, where "
        "they have less than half (18.9 years) the median life span of conspecifics "
        "(41.6 years) in protected populations in range countries."
    )
    page = "Jump to content " + "w" * 37_000 + source + " " + "w" * 51_000
    history = [
        _msg("user", "Is that different for forest elephants and bush elephants?"),
        _call_row("a", {"url": "https://en.wikipedia.org/wiki/Asian_elephant"}),
        _result_row("a", page),
        _msg("assistant", "European zoo elephants: median 18.9 years vs 41.6 years in the wild."),
        _msg("user", "How does that compare with elephants kept in zoos?"),
    ]

    messages = build_messages(
        history, "How does that compare with elephants kept in zoos?", with_tools=True
    )

    [result] = [m for m in messages if m["role"] == "tool"]
    assert "(18.9 years)" in result["content"]
    assert "(41.6 years)" in result["content"]


def test_replay_keeps_arguments_and_results_at_the_limit() -> None:
    history = [_call_row("a", {"html": "x" * 2_000}), _result_row("a", "z" * 4_000)]
    messages = build_messages(history, "hi", with_tools=True)
    assert messages[0] == _assistant_calls(None, ("a", {"html": "x" * 2_000}))
    assert messages[1] == _tool("a", "z" * 4_000)


def test_text_only_history_is_unchanged_by_tool_replay() -> None:
    history = [_msg("user" if n % 2 else "assistant", f"m{n}", n) for n in range(70)]
    history.append(_msg("assistant", "   ", 70))
    old = build_messages(history, "hi")
    assert build_messages(history, "hi", with_tools=True) == old
    assert len(old) == 61
    assert old[0] == {"role": "assistant", "content": "m10"}


# ----- through stream_turn -----


async def test_stream_turn_persists_tool_rows_like_claude_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def fake_analyze(settings: Any, messages: Any) -> AllyAnalysis:
        return AllyAnalysis(topic="Echo", classification=TopicClass.OTHER)

    monkeypatch.setattr("app.ally.analyze", fake_analyze)
    db_path = tmp_path / "turn.db"
    await init_db(db_path)
    session = await create_session(db_path, title="t")
    await sqlite_dal.append_message(
        db_path,
        session_id=session.id,
        role="user",
        kind="text",
        content_json=json.dumps({"text": "hi"}),
    )
    _script(monkeypatch, _echo_call("a", "ping"), _sse(_text("pong")))

    events = [ev async for ev in stream_turn(_settings(), db_path, session, "hi")]

    assert [type(e).__name__ for e in events] == [
        "AllyMetricsEvent",
        "ToolCallEvent",
        "ToolResultEvent",
        "TextEvent",
        "AllySummaryEvent",
        "DoneEvent",
    ]
    rows = await sqlite_dal.list_messages(db_path, session.id)
    assert [(r.role, r.kind) for r in rows] == [
        ("user", "text"),
        ("assistant", "tool_call"),
        ("user", "tool_result"),
        ("assistant", "text"),
    ]
    assert json.loads(rows[1].content_json) == {"id": "a", "name": ECHO, "input": {"text": "ping"}}
    assert json.loads(rows[2].content_json) == {
        "tool_use_id": "a",
        "output": "ping",
        "is_error": False,
    }
