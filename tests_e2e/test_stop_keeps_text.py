"""Stop must not lose the text that already streamed. Real app, real disconnect."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from playwright.sync_api import Page, expect

from tests_e2e.conftest import _free_port
from tests_e2e.test_real_app import _serve


def _stalling_provider() -> FastAPI:
    """Streams the start of a reply, then goes quiet, as a slow model would."""
    app = FastAPI()

    @app.post("/chat/completions", response_model=None)
    async def completions(request: Request) -> StreamingResponse | JSONResponse:
        body: dict[str, Any] = await request.json()
        if not body.get("stream"):
            analysis = {"topic": "Slow replies", "classification": "Other"}
            return JSONResponse({"choices": [{"message": {"content": json.dumps(analysis)}}]})

        async def stream() -> AsyncIterator[bytes]:
            for text in ("The first half of the answer ", "is all that arrives"):
                chunk = {"id": "gen-stall", "choices": [{"delta": {"content": text}}]}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
            await asyncio.sleep(30)

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


@pytest.fixture(scope="module")
def app_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    data_dir = tmp_path_factory.mktemp("mop-stop")
    provider_port, app_port = _free_port(), _free_port()
    env = {
        "AGENT_BACKEND": "openrouter",
        "OPENROUTER_API_KEY": "e2e-not-a-key",
        "OPENROUTER_BASE_URL": f"http://127.0.0.1:{provider_port}",
        "CONVERSATIONS_DB_PATH": str(data_dir / "conversations.db"),
        "BLOCKS_BACKUP_DIR": str(data_dir / "block-backups"),
        "ALLY_CHECKINS": "off",
    }
    saved = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    provider = _serve(_stalling_provider(), provider_port)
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


def test_stopped_reply_is_still_there_after_a_reload(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/")
    page.locator("#composer-input").fill("take your time")
    page.locator("#composer-input").press("Enter")

    bubble = page.locator(".bubble.assistant")
    expect(bubble).to_have_text("The first half of the answer is all that arrives")
    page.locator("#composer-send", has_text="Stop").click()
    expect(page.locator(".notice")).to_have_text("Stopped.")
    expect(page.locator("#composer-send")).to_have_text("Send")

    # The server stores the partial text when it sees the disconnect.
    def stored_rows() -> int:
        session_id = page.evaluate("() => location.hash.slice(1)")
        response = page.request.get(f"{app_url}/api/sessions/{session_id}/messages")
        return len(response.json()["messages"])

    for _ in range(50):
        if stored_rows() == 2:
            break
        page.wait_for_timeout(100)
    assert stored_rows() == 2

    page.reload()
    expect(page.locator(".bubble.user")).to_have_text(["take your time"])
    expect(bubble).to_have_text("The first half of the answer is all that arrives")
    expect(page.locator(".notice")).to_have_text("Stopped.")
