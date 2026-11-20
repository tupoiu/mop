"""Claude Code CLI backend, via the Claude agent SDK.

Keeps conversation state provider-side: turns resume by ``sdk_session_id``,
so the stored transcript is not replayed.
"""

from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    query,
)

from app import tools
from app.backends.base import (
    DEFAULT_WEB,
    AssistantText,
    BackendEvent,
    Completed,
    Delta,
    ToolCall,
    ToolResult,
    WebAccess,
)
from app.config import Settings
from app.sqlite_dal import MessageRow
from app.system_prompt import read_system_prompt
from app.tools._context import ToolContext


def build_options(
    settings: Settings,
    sdk_session_id: str | None,
    web: WebAccess = DEFAULT_WEB,
    tool_context: ToolContext | None = None,
) -> ClaudeAgentOptions:
    registry = tools.build_registry(tool_context)
    web_tools = [name for name, on in (("WebSearch", web.search), ("WebFetch", web.fetch)) if on]
    return ClaudeAgentOptions(
        mcp_servers={"local": registry.mcp_server},
        allowed_tools=[*registry.allowed_tools, *web_tools],
        resume=sdk_session_id,
        model=settings.anthropic_model,
        include_partial_messages=True,
        system_prompt=read_system_prompt(settings.system_prompt_file),
    )


def _format_tool_result(content: str | list[dict[str, Any]] | None) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text", "")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


# Shown when ANTHROPIC_MODEL is unset and the SDK picks the model itself.
CLI_DEFAULT_MODEL = "CLI default"


class ClaudeCodeBackend:
    name = "claude_code"
    web_search = True

    def get_model(self, settings: Settings) -> str:
        return settings.anthropic_model or CLI_DEFAULT_MODEL

    def with_model(self, settings: Settings, model: str) -> Settings:
        return replace(settings, anthropic_model=model)

    async def stream(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
        web: WebAccess = DEFAULT_WEB,
        tool_context: ToolContext | None = None,
    ) -> AsyncGenerator[BackendEvent, None]:
        options = build_options(settings, resume_id, web, tool_context)
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, StreamEvent):
                raw = message.event
                if (
                    raw.get("type") == "content_block_delta"
                    and raw.get("delta", {}).get("type") == "text_delta"
                ):
                    yield Delta(text=raw["delta"]["text"])
            elif isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        yield AssistantText(text=block.text)
                    elif isinstance(block, ToolUseBlock):
                        yield ToolCall(id=block.id, name=block.name, input=block.input)
            elif isinstance(message, UserMessage):
                content = message.content
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, ToolResultBlock):
                            yield ToolResult(
                                tool_use_id=block.tool_use_id,
                                output=_format_tool_result(block.content),
                                is_error=bool(block.is_error),
                            )
            elif isinstance(message, ResultMessage):
                yield Completed(
                    session_id=message.session_id,
                    usage=message.usage or {},
                    is_error=message.is_error,
                )
                return

    async def complete(
        self, settings: Settings, *, prompt: str, model: str, system: str | None = None
    ) -> str:
        if system is None:
            return await _reply_text(prompt, ClaudeAgentOptions(model=model))
        # ``tools=[]`` turns off every built-in tool: the caller's system prompt is the whole job.
        options = ClaudeAgentOptions(model=model, system_prompt=system, tools=[], max_turns=1)
        return await _reply_text(prompt, options)

    async def ask_fork(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
    ) -> str:
        # The CLI holds the transcript, so ``history`` is not replayed.
        if resume_id is None:
            raise ValueError("ask_fork needs a session to fork")
        return await _reply_text(prompt, build_fork_options(settings, resume_id))


def build_fork_options(settings: Settings, resume_id: str) -> ClaudeAgentOptions:
    """A one-turn fork of the session. ``tools=[]`` turns off every built-in tool."""
    return ClaudeAgentOptions(
        resume=resume_id,
        fork_session=True,
        tools=[],
        max_turns=1,
        model=settings.anthropic_model,
        system_prompt=read_system_prompt(settings.system_prompt_file),
    )


async def _reply_text(prompt: str, options: ClaudeAgentOptions) -> str:
    chunks: list[str] = []
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage):
            chunks.extend(b.text for b in message.content if isinstance(b, TextBlock))
    return "".join(chunks)
