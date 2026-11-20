"""Read-only tools for the fast text agents.

A fast agent must not be able to change anything. Every command here only reads:
the stored chats, this chat's HTML blocks, and public URLs while Web Fetch is on.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app import sqlite_dal
from app.blocks import BlockRow
from app.tools.read_url import fetch_text

logger = logging.getLogger(__name__)

# What one command may return.
RESULT_CHARS = 4_000
_SEARCH_LIMIT = 8

_COMMANDS = (
    ("search WORDS", "find messages in every stored chat that contain the words"),
    ("message NUMBER", "read message #NUMBER of this chat in full"),
    ("blocks", "list the HTML blocks this chat can see"),
    ("block ID", "read the HTML source of one block"),
)
_FETCH = (
    "fetch URL WORDS",
    "read a public web page as text. WORDS are optional: with them, only the passages "
    "that contain any of the words are shown. A page starts with its menus, so give words",
)
# Text shown on each side of a match in a fetched page.
_PASSAGE_CHARS = 300
_PASSAGES = 6


def passages(text: str, words: str) -> str:
    """The parts of the text around the words. Any of the words counts. Case is ignored.

    Passages that hold more of the words come first.
    """
    wanted = [re.escape(word) for word in words.split()]
    if not wanted:
        return ""
    found: list[tuple[int, int, str]] = []
    end = 0
    for match in re.finditer("|".join(wanted), text, re.IGNORECASE):
        if match.start() < end:
            continue
        start = max(match.start() - _PASSAGE_CHARS, 0)
        end = min(match.end() + _PASSAGE_CHARS, len(text))
        passage = text[start:end]
        held = sum(1 for word in wanted if re.search(word, passage, re.IGNORECASE))
        found.append((-held, start, f"...{passage}..."))
    return "\n".join(passage for _, _, passage in sorted(found)[:_PASSAGES])


def _cut(text: str) -> str:
    if len(text) <= RESULT_CHARS:
        return text
    return f"{text[:RESULT_CHARS]}\n[cut: {len(text) - RESULT_CHARS} more characters]"


@dataclass(frozen=True)
class ChatTools:
    """The commands, bound to one chat."""

    db_path: Path
    session_id: str
    web_fetch: bool = False

    def commands(self) -> str:
        """One line for each command, for the agent's system prompt."""
        offered = [*_COMMANDS, _FETCH] if self.web_fetch else list(_COMMANDS)
        return "\n".join(f"- {usage}: {what}" for usage, what in offered)

    async def run(self, command: str) -> str:
        """Run one command. Never raises: a failure is text the agent can read."""
        name, _, argument = command.strip().partition(" ")
        argument = argument.strip().strip("\"'")
        handlers: dict[str, Callable[[str], Awaitable[str]]] = {
            "search": self._search,
            "message": self._message,
            "blocks": self._blocks,
            "block": self._block,
        }
        if self.web_fetch:
            handlers["fetch"] = self._fetch
        handler = handlers.get(name.lower())
        if handler is None:
            return f"error: {name!r} is not a command. Use:\n{self.commands()}"
        try:
            return _cut(await handler(argument))
        except Exception as error:
            logger.info("voice tool %s failed: %s", name, error)
            return f"error: {type(error).__name__}: {error}"

    async def _search(self, words: str) -> str:
        hits = await sqlite_dal.search_messages(self.db_path, words, limit=_SEARCH_LIMIT)
        if not hits:
            return "(no matches)"
        lines = []
        for hit in hits:
            where = (
                "this chat"
                if hit.session_id == self.session_id
                else f'the chat "{hit.session_title or "untitled"}"'
            )
            lines.append(f"#{hit.ord} in {where}, {hit.created_at[:10]}, {hit.role}: {hit.snippet}")
        return "\n".join(lines)

    async def _message(self, number: str) -> str:
        wanted = int(number.lstrip("#"))
        for row in await sqlite_dal.list_messages(self.db_path, self.session_id):
            if row.ord == wanted and row.kind == "text":
                return f"{row.role}, {row.created_at[:10]}: {sqlite_dal.message_text(row)}"
        return f"error: this chat has no text message #{wanted}"

    async def _visible_blocks(self) -> list[BlockRow]:
        return [
            block
            for block in await sqlite_dal.list_blocks(self.db_path)
            if await sqlite_dal.block_visible_to(self.db_path, self.session_id, block)
        ]

    async def _blocks(self, _argument: str) -> str:
        blocks = await self._visible_blocks()
        if not blocks:
            return "(this chat has no blocks)"
        return "\n".join(
            f'{block.id}: "{block.title}", version {block.version}' for block in blocks
        )

    async def _block(self, block_id: str) -> str:
        if block_id not in {block.id for block in await self._visible_blocks()}:
            return f"error: this chat has no block {block_id!r}"
        return await sqlite_dal.get_block_html(self.db_path, block_id) or "(empty)"

    async def _fetch(self, argument: str) -> str:
        url, _, words = argument.partition(" ")
        text = await fetch_text(url)
        words = words.strip()
        if not words:
            return text
        return passages(text, words) or f"(the page does not contain {words!r})"
