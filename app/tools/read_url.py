"""Fetch a public URL for the model. Offered only while Web Fetch is on.

The model reads untrusted pages, so a page can tell it to fetch another URL.
Private and loopback addresses are refused: mop's own API listens there.
"""

import asyncio
import ipaddress
import re
from html.parser import HTMLParser
from typing import Any

import httpx
from claude_agent_sdk import SdkMcpTool
from pydantic import BaseModel

from app.tools._context import ToolContext
from app.tools._pydantic_tool import TextContent, ToolResult, pydantic_tool

_MAX_BODY_BYTES = 200_000
_TIMEOUT_SECONDS = 10.0
# Some sites (Wikipedia) refuse a request that does not name its client.
_USER_AGENT = "mop-read-url/0.1"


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
        headers={"User-Agent": _USER_AGENT},
        event_hooks={"request": [refuse_private_hosts]},
    )


class _TextOnly(HTMLParser):
    """Collect a page's visible text. Scripts and styles are left out."""

    _SKIP = frozenset({"script", "style", "noscript", "svg", "head"})

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def page_text(body: str) -> str:
    """The visible text of an HTML page, with white space collapsed."""
    parser = _TextOnly()
    parser.feed(body)
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


async def fetch_text(url: str) -> str:
    """A public URL as text. An HTML page gives its visible text, not its markup.

    Raises on a private address or an HTTP error.
    """
    async with _client() as client:
        response = await client.get(url)
        response.raise_for_status()
        body = response.text
    if "html" in response.headers.get("content-type", ""):
        body = page_text(body)
    return body[:_MAX_BODY_BYTES]


@pydantic_tool(
    "read_url", "Fetch a public URL. A web page is returned as its visible text.", ReadUrlArgs
)
async def read_url(args: ReadUrlArgs) -> ToolResult:
    return ToolResult(content=[TextContent(text=await fetch_text(args.url))])


def build_tools(ctx: ToolContext) -> list[SdkMcpTool[Any]]:
    return [read_url] if ctx.web_fetch else []
