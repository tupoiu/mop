"""Normalised vocabulary every model backend speaks.

A backend owns provider specifics only. Persistence, ally events and session
bookkeeping stay in ``app.agent``, which consumes these events.
"""

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.config import Settings
from app.sqlite_dal import MessageRow
from app.tools._context import ToolContext


@dataclass(frozen=True)
class Delta:
    """A streamed text fragment. Not persisted on its own."""

    text: str


@dataclass(frozen=True)
class AssistantText:
    """A complete assistant text block, to be persisted."""

    text: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    tool_use_id: str
    output: str
    is_error: bool


@dataclass(frozen=True)
class Completed:
    """End of turn."""

    session_id: str
    usage: dict[str, Any] = field(default_factory=dict)
    is_error: bool = False


@dataclass(frozen=True)
class WebAccess:
    """Which built-in web tools a turn may use."""

    search: bool = True
    fetch: bool = False


DEFAULT_WEB = WebAccess()

BackendEvent = Delta | AssistantText | ToolCall | ToolResult | Completed


@runtime_checkable
class Backend(Protocol):
    """A model provider the app can run a turn against."""

    name: str
    # Whether the Web Search switch does anything on this backend.
    web_search: bool

    def stream(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
        web: WebAccess = DEFAULT_WEB,
        tool_context: ToolContext | None = None,
    ) -> AsyncGenerator[BackendEvent, None]:
        """Stream one assistant turn.

        ``resume_id`` is the provider-side session id for backends that keep
        conversation state; stateless backends replay ``history`` instead.
        ``history`` includes the just-sent user message.
        ``tool_context`` binds per-chat tools; None offers the static tools only.
        """
        ...

    async def complete(
        self, settings: Settings, *, prompt: str, model: str, system: str | None = None
    ) -> str:
        """Single non-streaming completion, with no tools. Used by the side-models."""
        ...

    async def ask_fork(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
    ) -> str:
        """One reply from the chat's model on a fork of the chat. No tools.

        The chat's own session and stored history are left untouched.
        """
        ...

    def get_model(self, settings: Settings) -> str:
        """The model id this backend uses for a chat turn, for display."""
        ...

    def with_model(self, settings: Settings, model: str) -> Settings:
        """A copy of the settings whose chat model is ``model``."""
        ...
