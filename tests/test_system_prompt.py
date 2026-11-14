"""The optional system prompt file, and where each backend puts it."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.backends.claude_code import build_fork_options, build_options
from app.backends.openrouter import OpenRouterBackend, build_messages
from app.config import Settings, load_settings
from app.system_prompt import read_system_prompt
from tests.test_openrouter_tools import _finish, _script, _sse

PROMPT = "You are the assistant in mop."


def _settings(tmp_path: Path, prompt_file: Path | None) -> Settings:
    return Settings(
        conversations_db_path=tmp_path / "t.db",
        anthropic_model=None,
        openrouter_api_key="k",
        system_prompt_file=prompt_file,
    )


@pytest.fixture
def prompt_file(tmp_path: Path) -> Path:
    path = tmp_path / "system-prompt.md"
    path.write_text(f"\n{PROMPT}\n\n")
    return path


# ----- the file -----


def test_no_file_set_means_no_system_prompt() -> None:
    assert read_system_prompt(None) is None


def test_file_is_read_stripped_and_reread_on_every_call(prompt_file: Path) -> None:
    assert read_system_prompt(prompt_file) == PROMPT
    prompt_file.write_text("Changed while the server runs.")
    assert read_system_prompt(prompt_file) == "Changed while the server runs."


def test_empty_file_means_no_system_prompt(prompt_file: Path) -> None:
    prompt_file.write_text("  \n")
    assert read_system_prompt(prompt_file) is None


def test_missing_file_is_logged_and_does_not_fail_the_turn(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert read_system_prompt(tmp_path / "gone.md") is None
    assert "cannot be read" in caplog.text


def test_setting_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    monkeypatch.delenv("SYSTEM_PROMPT_FILE", raising=False)
    assert load_settings().system_prompt_file is None

    monkeypatch.setenv("SYSTEM_PROMPT_FILE", "prompts/mine.md")
    assert load_settings().system_prompt_file == Path("prompts/mine.md")


# ----- openrouter -----


def test_build_messages_leads_with_the_system_prompt() -> None:
    assert build_messages([], "hi") == [{"role": "user", "content": "hi"}]
    assert build_messages([], "hi", system=PROMPT) == [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": "hi"},
    ]


async def test_openrouter_turn_and_fork_send_it_but_the_side_model_does_not(
    tmp_path: Path, prompt_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, prompt_file)
    backend = OpenRouterBackend()
    reply = httpx_json({"choices": [{"message": {"content": "ok"}}]})
    sent = _script(monkeypatch, _sse(_finish("stop")), reply, reply)

    [_ async for _ in backend.stream(settings, prompt="hi", history=[], resume_id=None)]
    await backend.ask_fork(settings, prompt="write a question", history=[], resume_id=None)
    await backend.complete(settings, prompt="classify", model="side/model")

    turn, fork, side = (body["messages"] for body in sent)
    assert turn[0] == {"role": "system", "content": PROMPT}
    assert fork[0] == {"role": "system", "content": PROMPT}
    assert side == [{"role": "user", "content": "classify"}]


def httpx_json(payload: dict[str, object]) -> bytes:
    import json

    return json.dumps(payload).encode()


async def test_openrouter_sends_no_system_message_without_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = _script(monkeypatch, _sse(_finish("stop")))
    settings = _settings(tmp_path, None)

    [_ async for _ in OpenRouterBackend().stream(settings, prompt="hi", history=[], resume_id=None)]

    assert [m["role"] for m in sent[0]["messages"]] == ["user"]


# ----- claude_code -----


def test_claude_code_options_carry_the_system_prompt(tmp_path: Path, prompt_file: Path) -> None:
    with_file = _settings(tmp_path, prompt_file)
    assert build_options(with_file, None).system_prompt == PROMPT
    assert build_fork_options(with_file, "sdk-1").system_prompt == PROMPT

    # None is what the SDK already sent before: an empty system prompt.
    without = _settings(tmp_path, None)
    assert build_options(without, None).system_prompt is None
    assert build_fork_options(without, "sdk-1").system_prompt is None
