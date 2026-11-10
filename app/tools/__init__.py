import importlib
import logging
import pkgutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from types import ModuleType
from typing import Any

from claude_agent_sdk import SdkMcpTool, create_sdk_mcp_server
from claude_agent_sdk.types import McpSdkServerConfig

from app.tools._context import ToolContext

logger = logging.getLogger(__name__)

# A module-level ``build_tools(ctx)`` that returns tools bound to one chat turn.
ToolBuilder = Callable[[ToolContext], list[SdkMcpTool[Any]]]


def extract_tools(module_label: str, module: ModuleType) -> list[SdkMcpTool[Any]]:
    tools_attr = getattr(module, "TOOLS", None)
    if tools_attr is None:
        return []
    if not isinstance(tools_attr, list):
        logger.error(
            "tool module %s has malformed TOOLS attribute (not a list): %r",
            module_label,
            tools_attr,
        )
        return []
    valid: list[SdkMcpTool[Any]] = []
    for entry in tools_attr:
        if isinstance(entry, SdkMcpTool):
            valid.append(entry)
        else:
            logger.error(
                "tool module %s TOOLS contains non-SdkMcpTool entry: %r",
                module_label,
                entry,
            )
    return valid


def walk_package(package: ModuleType) -> list[SdkMcpTool[Any]]:
    discovered: list[SdkMcpTool[Any]] = []
    for module_info in pkgutil.iter_modules(package.__path__, prefix=package.__name__ + "."):
        try:
            module = importlib.import_module(module_info.name)
        except Exception:
            logger.exception("failed to import tool module %s", module_info.name)
            continue
        discovered.extend(extract_tools(module_info.name, module))
    return discovered


def walk_builders(package: ModuleType) -> list[ToolBuilder]:
    """Collect every module's ``build_tools``. Broken modules are logged and skipped."""
    builders: list[ToolBuilder] = []
    for module_info in pkgutil.iter_modules(package.__path__, prefix=package.__name__ + "."):
        try:
            module = importlib.import_module(module_info.name)
        except Exception:
            logger.exception("failed to import tool module %s", module_info.name)
            continue
        builder = getattr(module, "build_tools", None)
        if builder is None:
            continue
        if callable(builder):
            builders.append(builder)
        else:
            logger.error("tool module %s has a non-callable build_tools", module_info.name)
    return builders


@dataclass(frozen=True)
class ToolRegistry:
    """The discovered local tools: the MCP server and its qualified tool names."""

    mcp_server: McpSdkServerConfig
    allowed_tools: tuple[str, ...]


def qualified_name(tool_name: str) -> str:
    """The name the model sees for a local tool."""
    return f"mcp__local__{tool_name}"


def _registry(tools: list[SdkMcpTool[Any]]) -> ToolRegistry:
    mcp_server = create_sdk_mcp_server(name="local", version="0.1.0", tools=tools)
    allowed_tools = tuple(qualified_name(tool.name) for tool in tools)
    return ToolRegistry(mcp_server=mcp_server, allowed_tools=allowed_tools)


@cache
def _static_tools() -> tuple[SdkMcpTool[Any], ...]:
    return tuple(walk_package(sys.modules[__name__]))


@cache
def _builders() -> tuple[ToolBuilder, ...]:
    return tuple(walk_builders(sys.modules[__name__]))


@cache
def discover_tools() -> ToolRegistry:
    """Return the tool registry, discovering tools on the first call.

    Cached, so discovery runs once per process. A tool module that fails to
    import is logged and skipped, not raised, so discovery never crashes startup.
    """
    return _registry(list(_static_tools()))


def turn_tools(ctx: ToolContext | None) -> list[SdkMcpTool[Any]]:
    """The static tools plus every module's ``build_tools(ctx)``, for one turn.

    Without a context, only the static tools. A builder that raises is logged and skipped.
    """
    tools = list(_static_tools())
    if ctx is None:
        return tools
    for builder in _builders():
        try:
            tools.extend(builder(ctx))
        except Exception:
            logger.exception("tool builder %r failed", builder)
    return tools


def build_registry(ctx: ToolContext | None) -> ToolRegistry:
    """The MCP registry of ``turn_tools(ctx)``. Without a context, the cached static one."""
    if ctx is None:
        return discover_tools()
    return _registry(turn_tools(ctx))
