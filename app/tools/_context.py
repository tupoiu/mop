from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ToolContext:
    """What a per-turn tool needs to know about the calling chat."""

    db_path: Path
    session_id: str
    blocks_backup_dir: Path
    # The turn's Web Fetch switch. Tools that fetch URLs are offered only when it is on.
    web_fetch: bool = False
    # During a voice call: what was said on it so far. read_voice_call is offered only then.
    voice_call_log: Callable[[], str] | None = None
