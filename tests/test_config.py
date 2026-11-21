import logging
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from app.config import Settings, load_settings


def _clean_env(monkeypatch):
    for var in (
        "ANTHROPIC_API_KEY",
        "CONVERSATIONS_DB_PATH",
        "ANTHROPIC_MODEL",
        "ALLY_LATE_WINDOW",
        "ALLY_SUMMARY_MODEL",
        "AGENT_BACKEND",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL",
        "OPENROUTER_BASE_URL",
        "VOICE_FAST_MODEL",
        "VOICE_REPORTER_MODEL",
        "VOICE_LOG_DIR",
        "LOG_DIR",
    ):
        monkeypatch.delenv(var, raising=False)


def test_load_settings_with_required_vars(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")

    settings = load_settings()

    assert settings.conversations_db_path == Path("conversations.db")
    assert settings.anthropic_model is None
    assert settings.ally_late_window == "21:30-05:00"
    assert settings.ally_summary_model == "claude-haiku-5-5"


def test_load_settings_with_optional_overrides(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", "/data/conv.db")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

    settings = load_settings()

    assert settings.conversations_db_path == Path("/data/conv.db")
    assert settings.anthropic_model == "claude-sonnet-4-6"


def test_load_settings_ally_overrides(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("ALLY_LATE_WINDOW", "22:00-06:00")
    monkeypatch.setenv("ALLY_SUMMARY_MODEL", "claude-custom-model")

    settings = load_settings()

    assert settings.ally_late_window == "22:00-06:00"
    assert settings.ally_summary_model == "claude-custom-model"


def test_load_settings_ally_blank_falls_back_to_default(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("ALLY_LATE_WINDOW", "   ")
    monkeypatch.setenv("ALLY_SUMMARY_MODEL", "")

    settings = load_settings()

    assert settings.ally_late_window == "21:30-05:00"
    assert settings.ally_summary_model == "claude-haiku-5-5"


def test_load_settings_missing_api_key_raises(monkeypatch):
    _clean_env(monkeypatch)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        load_settings()


def test_settings_is_frozen():
    settings = Settings(
        conversations_db_path=Path("x"),
        anthropic_model=None,
    )
    with pytest.raises(FrozenInstanceError):
        settings.anthropic_model = "c"  # type: ignore[misc]


def test_default_backend_is_claude_code(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")

    settings = load_settings()

    assert settings.agent_backend == "claude_code"
    assert settings.ally_summary_model == "claude-haiku-5-5"


def test_openrouter_backend_defaults(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")

    settings = load_settings()

    assert settings.agent_backend == "openrouter"
    assert settings.openrouter_api_key == "or-key"
    assert settings.openrouter_model == "anthropic/claude-sonnet-4.5"
    assert settings.openrouter_base_url == "https://openrouter.ai/api/v1"
    # The side-model follows the selected backend's model naming.
    assert settings.ally_summary_model == "anthropic/claude-haiku-5.5"


def test_openrouter_backend_overrides(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-5")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://proxy.test/v1")

    settings = load_settings()

    assert settings.openrouter_model == "openai/gpt-5"
    assert settings.openrouter_base_url == "https://proxy.test/v1"


def test_openrouter_backend_without_its_key_raises(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")

    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        load_settings()


def test_openrouter_backend_does_not_require_anthropic_key(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")

    assert load_settings().agent_backend == "openrouter"


def test_unknown_backend_raises(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("AGENT_BACKEND", "gpt5000")

    with pytest.raises(RuntimeError, match="AGENT_BACKEND"):
        load_settings()


def test_unset_env_vars_log_their_defaults(monkeypatch, caplog):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-anthropic")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret-openrouter")
    monkeypatch.setenv("ALLY_LATE_WINDOW", "22:00-06:00")

    with caplog.at_level(logging.INFO, logger="app.config"):
        load_settings()

    assert "CONVERSATIONS_DB_PATH is unset" in caplog.text
    assert "ANTHROPIC_MODEL is unset" in caplog.text
    assert "ALLY_LATE_WINDOW" not in caplog.text
    assert "sk-secret" not in caplog.text


def test_settings_repr_hides_the_openrouter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-value")
    from app.config import load_settings

    settings = load_settings()

    assert settings.openrouter_api_key == "sk-or-secret-value"
    assert "sk-or-secret-value" not in repr(settings)


@pytest.mark.parametrize(("raw", "expected"), [(None, False), ("off", False), ("on", True)])
def test_marked_questions_setting(monkeypatch, raw, expected):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.delenv("MARKED_QUESTIONS", raising=False)
    if raw is not None:
        monkeypatch.setenv("MARKED_QUESTIONS", raw)

    assert load_settings().marked_questions is expected


@pytest.mark.parametrize("raw", ["yes", "true", "1", "ON"])
def test_marked_questions_rejects_other_values(monkeypatch, raw):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv("MARKED_QUESTIONS", raw)

    with pytest.raises(RuntimeError, match="MARKED_QUESTIONS"):
        load_settings()


def test_the_voice_reporter_has_its_own_model(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENT_BACKEND", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")

    assert load_settings().voice_reporter_model == "anthropic/claude-haiku-5.5"
    assert load_settings().voice_fast_model == "anthropic/claude-haiku-5.5"

    monkeypatch.setenv("VOICE_REPORTER_MODEL", "some/model")
    assert load_settings().voice_reporter_model == "some/model"


def test_voice_calls_are_logged_to_a_directory(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert load_settings().voice_log_dir == Path("voice-logs")
    monkeypatch.setenv("VOICE_LOG_DIR", "/var/log/mop-voice")
    assert load_settings().voice_log_dir == Path("/var/log/mop-voice")
