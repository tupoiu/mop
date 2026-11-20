"""Per-chat model choice: storage, the old-database upgrade, the route, and the turn."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import sqlite_dal
from app.agent import stream_turn
from app.backends import ClaudeCodeBackend, OpenRouterBackend
from app.backends.base import Completed
from app.config import Settings, load_settings

# The sessions table as it was before the model column existed.
_OLD_SESSIONS = """
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, title TEXT, sdk_session_id TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
INSERT INTO sessions VALUES ('old', 'From before', 'sdk-1', '2026-01-01', '2026-01-02');
"""


def _settings(db_path: Path) -> Settings:
    return Settings(conversations_db_path=db_path, anthropic_model=None)


# ----- storage -----


async def test_old_database_gains_the_column_and_keeps_its_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_SESSIONS)
    conn.close()

    await sqlite_dal.init_db(path)
    # A second start must not try to add the column again.
    await sqlite_dal.init_db(path)

    old = await sqlite_dal.get_session(path, "old")
    assert old is not None
    assert (old.title, old.sdk_session_id, old.model) == ("From before", "sdk-1", None)


async def test_model_round_trip_and_reset(tmp_path: Path) -> None:
    path = tmp_path / "t.db"
    await sqlite_dal.init_db(path)
    session = await sqlite_dal.create_session(path)
    assert session.model is None

    await sqlite_dal.update_session_model(path, session.id, "deepseek/deepseek-v4.1-flash")
    stored = await sqlite_dal.get_session(path, session.id)
    assert stored is not None
    assert stored.model == "deepseek/deepseek-v4.1-flash"
    assert [s.model for s in await sqlite_dal.list_sessions(path)] == [
        "deepseek/deepseek-v4.1-flash"
    ]

    await sqlite_dal.update_session_model(path, session.id, None)
    cleared = await sqlite_dal.get_session(path, session.id)
    assert cleared is not None
    assert cleared.model is None


# ----- backends -----


def test_with_model_changes_only_the_chat_model(tmp_path: Path) -> None:
    base = _settings(tmp_path / "t.db")

    claude = ClaudeCodeBackend().with_model(base, "claude-haiku-5-5")
    assert claude.anthropic_model == "claude-haiku-5-5"
    assert claude.openrouter_model == base.openrouter_model

    router = OpenRouterBackend().with_model(base, "x/y:free")
    assert router.openrouter_model == "x/y:free"
    assert router.anthropic_model is None
    # The side model is not the chat model.
    assert router.ally_summary_model == base.ally_summary_model


# ----- the turn -----


async def test_turn_runs_on_the_chats_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "t.db"
    await sqlite_dal.init_db(path)
    plain = await sqlite_dal.create_session(path)
    chosen = await sqlite_dal.create_session(path)
    await sqlite_dal.update_session_model(path, chosen.id, "x/strong-model")
    chosen_row = await sqlite_dal.get_session(path, chosen.id)
    assert chosen_row is not None

    used: list[str] = []

    class _Backend(OpenRouterBackend):
        async def stream(self, settings: Settings, **kwargs: Any) -> AsyncIterator[Any]:
            used.append(settings.openrouter_model)
            yield Completed(session_id="gen")

    async def no_analysis(settings: Any, messages: Any, **kwargs: Any) -> Any:
        from app import ally

        return ally.PLACEHOLDER_ANALYSIS

    monkeypatch.setattr("app.backends.get_backend", lambda settings: _Backend())
    monkeypatch.setattr("app.ally.analyze", no_analysis)

    base = _settings(path)
    for session in (plain, chosen_row):
        [_ async for _ in stream_turn(base, path, session, "hi")]

    assert used == [base.openrouter_model, "x/strong-model"]


# ----- config -----


def test_model_choices_come_from_a_comma_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    monkeypatch.delenv("MODEL_CHOICES", raising=False)
    assert load_settings().model_choices == ()

    monkeypatch.setenv("MODEL_CHOICES", " a/one , b/two:free ,, ")
    assert load_settings().model_choices == ("a/one", "b/two:free")


# ----- routes -----


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("MODEL_CHOICES", "a/one,b/two")
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    from app.main import app

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


async def test_model_info_lists_the_choices(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/model")).json()["model_choices"] == ["a/one", "b/two"]


async def test_patch_sets_and_clears_the_model_without_touching_the_title(
    client: httpx.AsyncClient,
) -> None:
    sid = (await client.post("/api/sessions", json={"title": "Keep me"})).json()["id"]

    put = await client.patch(f"/api/sessions/{sid}", json={"model": " x/strong-model "})
    assert put.status_code == 200
    assert (put.json()["model"], put.json()["title"]) == ("x/strong-model", "Keep me")
    listed = (await client.get("/api/sessions")).json()["sessions"]
    assert [s["model"] for s in listed] == ["x/strong-model"]

    # A title change leaves the model alone.
    renamed = await client.patch(f"/api/sessions/{sid}", json={"title": "Renamed"})
    assert (renamed.json()["model"], renamed.json()["title"]) == ("x/strong-model", "Renamed")

    cleared = await client.patch(f"/api/sessions/{sid}", json={"model": ""})
    assert cleared.json()["model"] is None


@pytest.mark.parametrize("model", ["has space", "semi;colon", "x" * 201, '"quoted"'])
async def test_patch_rejects_a_malformed_model_id(client: httpx.AsyncClient, model: str) -> None:
    sid = (await client.post("/api/sessions", json={})).json()["id"]
    assert (await client.patch(f"/api/sessions/{sid}", json={"model": model})).status_code == 422
