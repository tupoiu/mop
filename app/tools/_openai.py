"""The local tools as OpenAI-style function definitions, run in-process.

Backends without MCP (``openrouter``) use this. Function names are the same
qualified names the ``claude_code`` backend uses, so stored rows look the same.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple, TypedDict

from claude_agent_sdk import SdkMcpTool

from app.tools import qualified_name, turn_tools
from app.tools._context import ToolContext

logger = logging.getLogger(__name__)


class FunctionSpec(TypedDict):
    name: str
    description: str
    parameters: dict[str, Any]


class FunctionTool(TypedDict):
    type: Literal["function"]
    function: FunctionSpec


class CallResult(NamedTuple):
    output: str
    is_error: bool


def parse_arguments(arguments: str) -> dict[str, Any] | None:
    """Parse a call's JSON arguments. Empty means no arguments. None when invalid."""
    if not arguments.strip():
        return {}
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _json_schema(tool: SdkMcpTool[Any]) -> dict[str, Any] | None:
    """The tool's input schema if it is already JSON Schema, as ``pydantic_tool`` makes it."""
    schema = tool.input_schema
    if isinstance(schema, dict) and isinstance(schema.get("type"), str) and "properties" in schema:
        return schema
    return None


def _result_text(result: dict[str, Any]) -> str:
    parts = [
        item["text"]
        for item in result.get("content") or []
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
    ]
    return "\n".join(parts)


@dataclass(frozen=True)
class FunctionToolset:
    """One turn's tools: their definitions and a way to call them by name."""

    tools: dict[str, SdkMcpTool[Any]]
    definitions: list[FunctionTool]

    async def call(self, name: str, arguments: str) -> CallResult:
        """Run one call. Never raises: every failure is an error result the model can read."""
        tool = self.tools.get(name)
        if tool is None:
            return CallResult(f"Error: unknown tool {name!r}.", True)
        args = parse_arguments(arguments)
        if args is None:
            return CallResult(
                f"Error: the arguments are not a JSON object: {arguments[:200]!r}", True
            )
        try:
            result = await tool.handler(args)
        except Exception as exc:
            logger.warning("tool %s raised", name, exc_info=True)
            return CallResult(f"Error: {type(exc).__name__}: {exc}", True)
        return CallResult(_result_text(result), bool(result.get("is_error", False)))


def function_toolset(ctx: ToolContext | None) -> FunctionToolset:
    """The per-turn tool set, the same one ``build_registry`` gives ``claude_code``."""
    tools: dict[str, SdkMcpTool[Any]] = {}
    definitions: list[FunctionTool] = []
    for tool in turn_tools(ctx):
        schema = _json_schema(tool)
        if schema is None:
            # Function calling needs JSON Schema. Use pydantic_tool to get it.
            logger.error("tool %s has no JSON Schema input; not offered", tool.name)
            continue
        name = qualified_name(tool.name)
        tools[name] = tool
        definitions.append(
            FunctionTool(
                type="function",
                function=FunctionSpec(name=name, description=tool.description, parameters=schema),
            )
        )
    return FunctionToolset(tools=tools, definitions=definitions)
