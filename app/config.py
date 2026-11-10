import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

BackendName = Literal["claude_code", "openrouter"]
DEFAULT_BACKEND: BackendName = "claude_code"
BACKEND_NAMES: tuple[BackendName, ...] = get_args(BackendName)

_DEFAULT_SUMMARY_MODELS: dict[BackendName, str] = {
    "claude_code": "claude-haiku-4-5-20251001",
    "openrouter": "anthropic/claude-haiku-4.5",
}


@dataclass(frozen=True)
class Settings:
    conversations_db_path: Path
    anthropic_model: str | None
    ally_late_window: str = "21:30-05:00"
    ally_summary_model: str = "claude-haiku-4-5-20251001"
    agent_backend: BackendName = DEFAULT_BACKEND
    openrouter_api_key: str = ""
    openrouter_model: str = "anthropic/claude-sonnet-4.5"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def load_settings() -> Settings:
    backend = _env("AGENT_BACKEND") or DEFAULT_BACKEND
    if backend not in BACKEND_NAMES:
        raise RuntimeError(
            f"AGENT_BACKEND must be one of {', '.join(BACKEND_NAMES)}, got {backend!r}"
        )

    api_key = _env("ANTHROPIC_API_KEY")
    openrouter_api_key = _env("OPENROUTER_API_KEY")
    # Each backend validates only the credential it actually uses.
    if backend == "claude_code" and not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is required but is unset or empty")
    if backend == "openrouter" and not openrouter_api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is required when AGENT_BACKEND=openrouter but is unset or empty"
        )

    db_path = Path(_env("CONVERSATIONS_DB_PATH") or "conversations.db")
    model: str | None = _env("ANTHROPIC_MODEL") or None
    ally_late_window = _env("ALLY_LATE_WINDOW") or "21:30-05:00"
    ally_summary_model = _env("ALLY_SUMMARY_MODEL") or _DEFAULT_SUMMARY_MODELS[backend]

    return Settings(
        conversations_db_path=db_path,
        anthropic_model=model,
        ally_late_window=ally_late_window,
        ally_summary_model=ally_summary_model,
        agent_backend=backend,
        openrouter_api_key=openrouter_api_key,
        openrouter_model=_env("OPENROUTER_MODEL") or "anthropic/claude-sonnet-4.5",
        openrouter_base_url=_env("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1",
    )
