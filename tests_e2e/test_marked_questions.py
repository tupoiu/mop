"""Marked questions in the browser, against the real app (specs/marked-questions/spec.md).

The app runs with MARKED_QUESTIONS=on and the `openrouter` backend pointed at a fake
provider. The provider answers the chat turn, the ally analysis, the question and the marking.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from playwright.sync_api import Page, expect

from tests_e2e.conftest import _free_port
from tests_e2e.test_real_app import _serve

_REPLY = "`await` suspends the coroutine and hands control back to the event loop."
_ANALYSIS = {"topic": "Python asyncio", "classification": "Scientific", "breakpoint": True}
# Asking for this word gets a free-text question instead of multiple choice.
_FREE_WORD = "freetext"
_MC_QUESTION = {
    "question": "What does `await` hand control back to?",
    "options": ["The thread pool", "The event loop", "The garbage collector"],
    "answer": "The event loop",
    "explanation": "An await suspends the coroutine so the loop can run other tasks.",
}
_FREE_QUESTION = {
    "question": "In one phrase, what runs while a coroutine is suspended?",
    "options": None,
    "answer": "Other tasks on the event loop.",
    "explanation": "The loop picks the next ready task.",
}
_MARKING = {"verdict": "partly", "feedback": "Right idea, but say what schedules them."}
# Waits cover one 2 s poll and a slow container.
_WAIT_MS = 10_000


def _reply_json(content: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"choices": [{"message": {"content": json.dumps(content)}}]})


def _fake_provider() -> FastAPI:
    """The chat turn streams. Side calls are told apart by their last message."""
    app = FastAPI()

    @app.post("/chat/completions", response_model=None)
    async def completions(request: Request) -> StreamingResponse | JSONResponse:
        body: dict[str, Any] = await request.json()
        if body.get("stream"):

            async def stream() -> AsyncIterator[bytes]:
                chunk = {"id": "gen-q", "choices": [{"delta": {"content": _REPLY}}]}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
                yield b"data: [DONE]\n\n"

            return StreamingResponse(stream(), media_type="text/event-stream")

        messages = body["messages"]
        last = messages[-1]["content"]
        if last.startswith("Pause the conversation."):
            free = any(_FREE_WORD in m["content"] for m in messages)
            return _reply_json(_FREE_QUESTION if free else _MC_QUESTION)
        if "Reference answer:" in last:
            return _reply_json(_MARKING)
        return _reply_json(_ANALYSIS)

    return app


@pytest.fixture(scope="module")
def app_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    data_dir: Path = tmp_path_factory.mktemp("mop-questions")
    provider_port, app_port = _free_port(), _free_port()
    env = {
        "AGENT_BACKEND": "openrouter",
        "OPENROUTER_API_KEY": "e2e-not-a-key",
        "OPENROUTER_BASE_URL": f"http://127.0.0.1:{provider_port}",
        "CONVERSATIONS_DB_PATH": str(data_dir / "conversations.db"),
        "BLOCKS_BACKUP_DIR": str(data_dir / "block-backups"),
        "MARKED_QUESTIONS": "on",
        # Check-ins depend on the time of day and would hold Send.
        "ALLY_CHECKINS": "off",
    }
    saved = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    provider = _serve(_fake_provider(), provider_port)
    # Settings are read from the environment when the app starts.
    from app.main import create_app

    app = _serve(create_app(), app_port)
    try:
        yield f"http://127.0.0.1:{app_port}"
    finally:
        app.should_exit = True
        provider.should_exit = True
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _ask(page: Page, app_url: str, text: str = "How does await work?") -> None:
    """Start a new chat with one turn and wait for its question."""
    page.goto(f"{app_url}/")
    page.locator("#composer-input").fill(text)
    page.locator("#composer-input").press("Enter")
    expect(page.locator(".bubble.assistant")).to_contain_text("hands control back")
    expect(page.locator(".question-panel")).to_have_count(1, timeout=_WAIT_MS)


def test_a_question_appears_under_the_reply(page: Page, app_url: str) -> None:
    problems: list[str] = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))

    _ask(page, app_url)

    panel = page.locator(".bubble.assistant + .question-panel")
    expect(panel.locator(".question-text")).to_have_text(_MC_QUESTION["question"])
    expect(panel.locator(".question-option")).to_have_text(_MC_QUESTION["options"])
    # The answer and explanation are not in the page before the user answers.
    expect(page.locator(".question-explanation")).to_have_count(0)
    assert _MC_QUESTION["explanation"] not in page.content()
    assert problems == []


def test_a_wrong_choice_shows_the_answer_and_survives_a_reload(page: Page, app_url: str) -> None:
    _ask(page, app_url)
    panel = page.locator(".question-panel")

    panel.get_by_role("button", name="The thread pool").click()

    expect(panel.locator(".question-verdict")).to_have_text("Not quite.")
    expect(panel.locator(".question-answer")).to_have_text("Answer: The event loop")
    expect(panel.locator(".question-explanation")).to_have_text(_MC_QUESTION["explanation"])
    expect(panel.get_by_role("button", name="The thread pool")).to_be_disabled()

    # The answered panel is drawn from history, right after the reply it follows.
    page.reload()
    again = page.locator(".bubble.assistant + .question-panel")
    expect(again.locator(".question-verdict")).to_have_text("Not quite.")
    expect(again.locator(".question-answer")).to_have_text("Answer: The event loop")
    chosen = again.locator(".question-option.chosen")
    expect(chosen).to_have_text("The thread pool")
    expect(chosen).to_be_disabled()


def test_a_right_choice_shows_only_the_tick(page: Page, app_url: str) -> None:
    _ask(page, app_url)
    panel = page.locator(".question-panel")

    panel.get_by_role("button", name="The event loop").click()

    result = panel.locator(".question-result")
    expect(result.locator(".question-verdict.correct")).to_have_text("✓")
    expect(result.locator("> *")).to_have_count(1)
    expect(panel).not_to_contain_text(_MC_QUESTION["explanation"])


def test_discuss_fills_the_composer(page: Page, app_url: str) -> None:
    _ask(page, app_url)
    panel = page.locator(".question-panel")
    panel.get_by_role("button", name="The thread pool").click()

    panel.get_by_role("button", name="Discuss").click()

    expect(page.locator("#composer-input")).to_have_value(
        f"Question: {_MC_QUESTION['question']}\n"
        "My answer: The thread pool (marked wrong)\n"
        "Answer: The event loop"
    )
    expect(page.locator("#composer-input")).to_be_focused()
    # Nothing was sent.
    expect(page.locator(".bubble.user")).to_have_count(1)


def test_a_free_text_answer_is_marked_by_the_side_model(page: Page, app_url: str) -> None:
    _ask(page, app_url, f"Explain await, {_FREE_WORD} please")
    panel = page.locator(".question-panel")
    expect(panel.locator(".question-option")).to_have_count(0)

    panel.get_by_role("textbox", name="Your answer").fill("other coroutines")
    panel.get_by_role("button", name="Answer", exact=True).click()

    expect(panel.locator(".question-verdict")).to_have_text("Partly right.")
    expect(panel.locator(".question-feedback")).to_have_text(_MARKING["feedback"])
    expect(panel.locator(".question-answer")).to_have_text(f"Answer: {_FREE_QUESTION['answer']}")


def test_dismiss_hides_the_panel(page: Page, app_url: str) -> None:
    _ask(page, app_url)
    page.get_by_role("button", name="Dismiss question").click()
    expect(page.locator(".question-panel")).to_have_count(0)
