"""read_voice_call: what was said on this chat's live voice call. Offered only during a call."""

from typing import Any

from claude_agent_sdk import SdkMcpTool
from pydantic import BaseModel

from app.tools._context import ToolContext
from app.tools._pydantic_tool import TextContent, ToolResult, pydantic_tool


class ReadVoiceCallArgs(BaseModel):
    pass


def build_tools(ctx: ToolContext) -> list[SdkMcpTool[Any]]:
    read_log = ctx.voice_call_log
    if read_log is None:
        return []

    @pydantic_tool(
        "read_voice_call",
        "Read this chat's live voice call so far: what the user said, what Roylance "
        "(the voice assistant) said aloud, where it was cut off, and the reports it got "
        "from the other agents. Use it to see what the user has already heard.",
        ReadVoiceCallArgs,
    )
    async def read_voice_call(args: ReadVoiceCallArgs) -> ToolResult:
        return ToolResult(content=[TextContent(text=read_log())])

    return [read_voice_call]
