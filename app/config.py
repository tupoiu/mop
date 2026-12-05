import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

logger = logging.getLogger(__name__)

BackendName = Literal["claude_code", "openrouter"]
DEFAULT_BACKEND: BackendName = "claude_code"
BACKEND_NAMES: tuple[BackendName, ...] = get_args(BackendName)

_DEFAULT_SUMMARY_MODELS: dict[BackendName, str] = {
    "claude_code": "claude-haiku-5-5",
    "openrouter": "anthropic/claude-haiku-5.5",
}


@dataclass(frozen=True)
class Settings:
    conversations_db_path: Path
    anthropic_model: str | None
    ally_late_window: str = "21:30-05:00"
    ally_summary_model: str = "claude-haiku-5-5"
    agent_backend: BackendName = DEFAULT_BACKEND
    # Kept out of the repr, so logging a Settings object cannot leak it.
    openrouter_api_key: str = field(default="", repr=False)
    openrouter_model: str = "anthropic/claude-sonnet-4.5"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    blocks_backup_dir: Path = Path("block-backups")
    ally_checkins: bool = True
    # Model ids offered by the per-chat model picker. Any other id can be typed.
    model_choices: tuple[str, ...] = ()
    # A text file sent as the system prompt of every chat turn. None sends no system prompt.
    system_prompt_file: Path | None = None
    marked_questions: bool = False
    # The model for the voice agent and the fast text agents of a voice call.
    voice_fast_model: str = "claude-haiku-5-5"
    # Whether a reporter curates the report store during a voice call.
    voice_reporter: bool = True
    # The model of the voice call's reporter.
    voice_reporter_model: str = "claude-haiku-5-5"
    # The server's log, as JSON lines, one file a day.
    log_dir: Path = Path("logs")
    # Each voice call writes its full record here, one JSONL file per call.
    voice_log_dir: Path = Path("voice-logs")
    # Speech recognition: an OpenAI-compatible transcription endpoint.
    voice_stt_url: str = "https://openrouter.ai/api/v1/audio/transcriptions"
    voice_stt_model: str = "mistralai/voxtral-mini-transcribe"
    voice_stt_api_key: str = field(default="", repr=False)
    # Seconds of silence that end an utterance.
    voice_end_silence: float = 1.0
    # The most saved utterance audio, in MB. The oldest goes first. 0 saves none.
    voice_audio_max_mb: int = 500
    # Speech output: an OpenAI-compatible speech endpoint, pinned to one provider.
    voice_tts_url: str = "https://openrouter.ai/api/v1/audio/speech"
    voice_tts_model: str = "hexgrad/kokoro-82m"
    voice_tts_voice: str = "bf_emma"
    voice_tts_provider: str = "together"
    voice_tts_speed: float = 0.93
    voice_tts_api_key: str = field(default="", repr=False)


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _env_or_default(name: str, default: str) -> str:
    """Read a non-secret env var, logging when the default is used."""
    value = _env(name)
    if value:
        return value
    logger.info("%s is unset; using default %r", name, default)
    return default


def _env_switch(name: str, default: bool) -> bool:
    """Read an ``on``/``off`` env var. Anything else is a startup error."""
    value = _env_or_default(name, "on" if default else "off")
    if value not in ("on", "off"):
        raise RuntimeError(f"{name} must be 'on' or 'off', got {value!r}")
    return value == "on"


def load_settings() -> Settings:
    backend = _env_or_default("AGENT_BACKEND", DEFAULT_BACKEND)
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

    db_path = Path(_env_or_default("CONVERSATIONS_DB_PATH", "conversations.db"))
    model: str | None = _env("ANTHROPIC_MODEL") or None
    if model is None:
        logger.info("ANTHROPIC_MODEL is unset; the Claude Code CLI picks the model")
    ally_late_window = _env_or_default("ALLY_LATE_WINDOW", "21:30-05:00")
    ally_summary_model = _env_or_default("ALLY_SUMMARY_MODEL", _DEFAULT_SUMMARY_MODELS[backend])

    return Settings(
        conversations_db_path=db_path,
        anthropic_model=model,
        ally_late_window=ally_late_window,
        ally_summary_model=ally_summary_model,
        agent_backend=backend,
        openrouter_api_key=openrouter_api_key,
        openrouter_model=_env_or_default("OPENROUTER_MODEL", "anthropic/claude-sonnet-4.5"),
        openrouter_base_url=_env_or_default("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        blocks_backup_dir=Path(_env_or_default("BLOCKS_BACKUP_DIR", "block-backups")),
        ally_checkins=_env_switch("ALLY_CHECKINS", default=True),
        model_choices=tuple(m.strip() for m in _env("MODEL_CHOICES").split(",") if m.strip()),
        system_prompt_file=Path(prompt_file)
        if (prompt_file := _env("SYSTEM_PROMPT_FILE"))
        else None,
        marked_questions=_env_switch("MARKED_QUESTIONS", default=False),
        voice_fast_model=_env_or_default("VOICE_FAST_MODEL", _DEFAULT_SUMMARY_MODELS[backend]),
        voice_reporter=_env_switch("VOICE_REPORTER", default=True),
        log_dir=Path(_env_or_default("LOG_DIR", "logs")),
        voice_log_dir=Path(_env_or_default("VOICE_LOG_DIR", "voice-logs")),
        voice_stt_url=_env_or_default(
            "VOICE_STT_URL",
            f"{_env_or_default('OPENROUTER_BASE_URL', 'https://openrouter.ai/api/v1')}"
            "/audio/transcriptions",
        ),
        voice_stt_model=_env_or_default("VOICE_STT_MODEL", "mistralai/voxtral-mini-transcribe"),
        voice_stt_api_key=_env("VOICE_STT_API_KEY") or openrouter_api_key,
        voice_end_silence=float(_env_or_default("VOICE_END_SILENCE", "1.0")),
        voice_audio_max_mb=int(_env_or_default("VOICE_AUDIO_MAX_MB", "500")),
        voice_tts_url=_env_or_default(
            "VOICE_TTS_URL",
            f"{_env_or_default('OPENROUTER_BASE_URL', 'https://openrouter.ai/api/v1')}"
            "/audio/speech",
        ),
        voice_tts_model=_env_or_default("VOICE_TTS_MODEL", "hexgrad/kokoro-82m"),
        voice_tts_voice=_env_or_default("VOICE_TTS_VOICE", "bf_emma"),
        voice_tts_provider=_env_or_default("VOICE_TTS_PROVIDER", "together"),
        voice_tts_speed=float(_env_or_default("VOICE_TTS_SPEED", "0.93")),
        voice_tts_api_key=_env("VOICE_TTS_API_KEY") or openrouter_api_key,
        voice_reporter_model=_env_or_default(
            "VOICE_REPORTER_MODEL", _DEFAULT_SUMMARY_MODELS[backend]
        ),
    )
