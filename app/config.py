import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str
    conversations_db_path: Path
    anthropic_model: str | None
    ally_late_window: str = "21:30-05:00"
    ally_summary_model: str = "claude-haiku-4-5-20251001"


def load_settings() -> Settings:
    api_key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is required but is unset or empty")

    db_path_value = (os.environ.get("CONVERSATIONS_DB_PATH") or "conversations.db").strip()
    db_path = Path(db_path_value or "conversations.db")

    model_value = (os.environ.get("ANTHROPIC_MODEL") or "").strip()
    model: str | None = model_value or None

    ally_late_window = (os.environ.get("ALLY_LATE_WINDOW") or "").strip() or "21:30-05:00"
    ally_summary_model = (
        (os.environ.get("ALLY_SUMMARY_MODEL") or "").strip() or "claude-haiku-4-5-20251001"
    )

    return Settings(
        anthropic_api_key=api_key,
        conversations_db_path=db_path,
        anthropic_model=model,
        ally_late_window=ally_late_window,
        ally_summary_model=ally_summary_model,
    )
