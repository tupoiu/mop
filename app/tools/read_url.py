"""Fetch a public URL for the model. Offered only while Web Fetch is on.

The model reads untrusted pages, so a page can tell it to fetch another URL.
Private and loopback addresses are refused: mop's own API listens there.
"""

import asyncio
import ipaddress
from typing import Any

import httpx
from claude_agent_sdk import SdkMcpTool
from pydantic import BaseModel

from app.tools._context import ToolContext
from app.tools._pydantic_tool import TextContent, ToolResult, pydantic_tool

_MAX_BODY_BYTES = 200_000
_TIMEOUT_SECONDS = 10.0


class ReadUrlArgs(BaseModel):
    url: str


async def _resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    return [str(info[4][0]) for info in infos]


async def refuse_private_hosts(request: httpx.Request) -> None:
    """httpx request hook. It runs for every hop, so a redirect cannot dodge it."""
    host = request.url.host
    for raw in await _resolve(host):
        # An IPv6 address may carry a zone: "fe80::1%eth0".
        address = ipaddress.ip_address(raw.split("%", 1)[0])
        if not address.is_global:
            raise ValueError(f"read_url refuses {host}: it is not a public address")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=_TIMEOUT_SECONDS,
        follow_redirects=True,
        event_hooks={"request": [refuse_private_hosts]},
    )


@pydantic_tool("read_url", "Fetch a public URL and return its body as text.", ReadUrlArgs)
async def read_url(args: ReadUrlArgs) -> ToolResult:
    async with _client() as client:
        response = await client.get(args.url)
        response.raise_for_status()
        body = response.text[:_MAX_BODY_BYTES]
    return ToolResult(content=[TextContent(text=body)])


def build_tools(ctx: ToolContext) -> list[SdkMcpTool[Any]]:
    return [read_url] if ctx.web_fetch else []
