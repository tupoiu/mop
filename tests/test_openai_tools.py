"""The local tools as OpenAI-style function definitions (app/tools/_openai.py)."""

import json
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import SdkMcpTool, tool

from app.db import create_session, init_db
from app.tools import ToolContext
from app.tools._openai import FunctionToolset, function_toolset, parse_arguments
from app.tools.echo import EchoArgs

BLOCK_FUNCTIONS = [
    "mcp__local__create_html_block",
    "mcp__local__update_html_block",
    "mcp__local__list_html_blocks",
    "mcp__local__read_html_block",
]


@pytest.fixture
async def ctx(tmp_path: Path) -> ToolContext:
    db_path = tmp_path / "test.db"
    await init_db(db_path)
    session = await create_session(db_path, title="t")
    return ToolContext(db_path=db_path, session_id=session.id, blocks_backup_dir=tmp_path / "bk")


def _names(toolset: FunctionToolset) -> list[str]:
    return [d["function"]["name"] for d in toolset.definitions]


def test_static_tools_only_without_a_context() -> None:
    assert sorted(_names(function_toolset(None))) == ["mcp__local__echo", "mcp__local__read_url"]


def test_context_adds_the_block_tools(ctx: ToolContext) -> None:
    names = _names(function_toolset(ctx))
    assert sorted(names) == sorted(["mcp__local__echo", "mcp__local__read_url", *BLOCK_FUNCTIONS])


def test_definition_shape() -> None:
    echo = next(d for d in function_toolset(None).definitions if "echo" in d["function"]["name"])
    assert echo == {
        "type": "function",
        "function": {
            "name": "mcp__local__echo",
            "description": "Return the input string unchanged.",
            "parameters": EchoArgs.model_json_schema(),
        },
    }


def test_tool_without_json_schema_is_not_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    @tool("loose", "Loose schema.", {"text": str})
    async def loose(args: dict[str, Any]) -> dict[str, Any]:
        return {"content": []}

    monkeypatch.setattr("app.tools._openai.turn_tools", lambda ctx: [loose])
    assert function_toolset(None).definitions == []


@pytest.mark.parametrize(
    ("raw", "parsed"),
    [("", {}), ("  ", {}), ('{"a": 1}', {"a": 1}), ("[1]", None), ("{oops", None)],
)
def test_parse_arguments(raw: str, parsed: dict[str, Any] | None) -> None:
    assert parse_arguments(raw) == parsed


async def test_call_runs_the_tool() -> None:
    result = await function_toolset(None).call("mcp__local__echo", '{"text": "hi"}')
    assert result == ("hi", False)


async def test_call_bad_json_is_an_error() -> None:
    output, is_error = await function_toolset(None).call("mcp__local__echo", '{"text": ')
    assert is_error
    assert "not a JSON object" in output


async def test_call_unknown_tool_is_an_error() -> None:
    output, is_error = await function_toolset(None).call("echo", '{"text": "hi"}')
    assert is_error
    assert "unknown tool 'echo'" in output


async def test_call_validation_error_is_an_error() -> None:
    output, is_error = await function_toolset(None).call("mcp__local__echo", '{"text": 1}')
    assert is_error
    assert "ValidationError" in output


async def test_call_handler_exception_is_an_error() -> None:
    @tool("boom", "Raises.", {"type": "object", "properties": {}})
    async def boom(args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("kaput")

    toolset = FunctionToolset(tools={"mcp__local__boom": boom}, definitions=[])
    assert await toolset.call("mcp__local__boom", "{}") == ("Error: RuntimeError: kaput", True)


async def test_call_passes_on_is_error_results(ctx: ToolContext) -> None:
    toolset = function_toolset(ctx)
    output, is_error = await toolset.call("mcp__local__read_html_block", '{"block_id": "nope"}')
    assert is_error
    assert "error" in json.loads(output)


async def test_call_joins_text_items_and_skips_others() -> None:
    @tool("multi", "Two texts.", {"type": "object", "properties": {}})
    async def multi(args: dict[str, Any]) -> dict[str, Any]:
        return {
            "content": [
                {"type": "text", "text": "a"},
                {"type": "image", "data": "x", "mimeType": "image/png"},
                {"type": "text", "text": "b"},
            ]
        }

    tools: dict[str, SdkMcpTool[Any]] = {"m": multi}
    assert await FunctionToolset(tools=tools, definitions=[]).call("m", "") == ("a\nb", False)


async def test_empty_arguments_mean_no_arguments(ctx: ToolContext) -> None:
    output, is_error = await function_toolset(ctx).call("mcp__local__list_html_blocks", "")
    assert not is_error
    assert json.loads(output) == {"blocks": []}
