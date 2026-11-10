"""Browser tests against the real app, not the API stub.

The real FastAPI app runs on a temp database with the `openrouter` backend.
`OPENROUTER_BASE_URL` points at a fake provider in this process, so the whole
path is exercised (routes, agent loop, persistence, SSE, frontend) and no
model is called.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from playwright.sync_api import Page, expect

from tests_e2e.conftest import _free_port

_REPLY_CHUNKS = [
    "High water is at **06:42**.\n\n",
    "- Springs on the 14th\n",
    "- Neaps on the 21st\n",
]
_ANALYSIS = {"topic": "Tide tables for Whitby", "classification": "Other"}


def _fake_provider() -> FastAPI:
    """Just enough of the OpenRouter chat-completions API for one scripted reply."""
    app = FastAPI()

    @app.post("/chat/completions", response_model=None)
    async def completions(request: Request) -> StreamingResponse | JSONResponse:
        body: dict[str, Any] = await request.json()
        if not body.get("stream"):
            # The ally side-model call. It wants strict JSON back.
            return JSONResponse({"choices": [{"message": {"content": json.dumps(_ANALYSIS)}}]})

        async def stream() -> AsyncIterator[bytes]:
            for text in _REPLY_CHUNKS:
                chunk = {"id": "gen-e2e", "choices": [{"delta": {"content": text}}]}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
            usage = {"id": "gen-e2e", "choices": [], "usage": {"total_tokens": 42}}
            yield f"data: {json.dumps(usage)}\n\n".encode()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def _serve(app: FastAPI | str, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError(f"server on port {port} failed to start within 10s")
    return server


@pytest.fixture(scope="module")
def app_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    data_dir: Path = tmp_path_factory.mktemp("mop")
    provider_port, app_port = _free_port(), _free_port()
    env = {
        "AGENT_BACKEND": "openrouter",
        "OPENROUTER_API_KEY": "e2e-not-a-key",
        "OPENROUTER_BASE_URL": f"http://127.0.0.1:{provider_port}",
        "CONVERSATIONS_DB_PATH": str(data_dir / "conversations.db"),
        "BLOCKS_BACKUP_DIR": str(data_dir / "block-backups"),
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


def test_a_turn_streams_persists_and_titles_the_chat(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/")
    expect(page.locator("#model-line")).to_contain_text("openrouter")

    page.locator("#composer-input").fill("When is high water?")
    page.locator("#composer-input").press("Enter")

    bubble = page.locator(".bubble.assistant")
    expect(bubble.locator("strong")).to_have_text("06:42")
    expect(bubble.locator("li")).to_have_text(["Springs on the 14th", "Neaps on the 21st"])
    expect(page.locator("#composer-send")).to_have_text("Send")

    # The ally analysis names the chat and fills the panel.
    expect(page.locator("#session-list li.active")).to_have_text(_ANALYSIS["topic"])
    expect(page.locator("#ally-topic")).to_have_text(_ANALYSIS["topic"])
    expect(page.locator("#ally-length")).to_have_text("15/4W (A/U), 2M")

    # Everything came from the database, not from page state.
    page.reload()
    expect(page.locator(".bubble.user")).to_have_text(["When is high water?"])
    expect(page.locator(".bubble.assistant li")).to_have_count(2)


def test_security_headers_on_the_shell(page: Page, app_url: str) -> None:
    response = page.goto(f"{app_url}/")
    assert response is not None
    headers = response.headers
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"
