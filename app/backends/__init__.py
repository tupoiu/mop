"""Model backends. ``AGENT_BACKEND`` selects one globally at startup."""

from app.backends.base import (
    AssistantText,
    Backend,
    BackendEvent,
    Completed,
    Delta,
    ToolCall,
    ToolResult,
)
from app.backends.claude_code import ClaudeCodeBackend
from app.backends.openrouter import OpenRouterBackend
from app.config import Settings

BACKEND_NAMES = ("claude_code", "openrouter")

_BACKENDS: dict[str, Backend] = {
    "claude_code": ClaudeCodeBackend(),
    "openrouter": OpenRouterBackend(),
}


def get_backend(settings: Settings) -> Backend:
    """Resolve the configured backend. Raises on an unknown name."""
    try:
        return _BACKENDS[settings.agent_backend]
    except KeyError:
        raise ValueError(
            f"unknown AGENT_BACKEND {settings.agent_backend!r}; "
            f"expected one of {', '.join(BACKEND_NAMES)}"
        ) from None


__all__ = [
    "BACKEND_NAMES",
    "AssistantText",
    "Backend",
    "BackendEvent",
    "ClaudeCodeBackend",
    "Completed",
    "Delta",
    "OpenRouterBackend",
    "ToolCall",
    "ToolResult",
    "get_backend",
]
