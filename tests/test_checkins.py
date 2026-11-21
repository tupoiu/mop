"""Ally check-ins: the rules, the once-a-day acknowledgement, and the routes."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import httpx
import pytest

from app import checkins, sqlite_dal
from app.checkins import CheckinKind, Window
from app.sqlite_dal import append_message, create_session, init_db

LATE = Window(time(21, 30), time(5, 0))


def _uk(day: int, hour: int, minute: int = 0) -> datetime:
    """A November 2026 moment. The UK is on GMT, so UK time equals UTC."""
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


# 9 Nov 2026 is a Monday. 14 Nov is a Saturday.
@pytest.mark.parametrize(
    ("now", "messages", "expected"),
    [
        (_uk(9, 10), 3, []),
        (_uk(9, 12, 30), 3, [CheckinKind.LUNCH]),
        (_uk(9, 14), 3, []),
        (_uk(9, 19), 3, [CheckinKind.DINNER]),
        (_uk(9, 23), 3, [CheckinKind.PLACE]),
        (_uk(10, 2), 3, [CheckinKind.PLACE]),
        (_uk(9, 9), 3, []),
        (_uk(14, 9), 3, [CheckinKind.OUTSIDE]),
        (_uk(14, 12, 30), 3, [CheckinKind.LUNCH]),
        (_uk(9, 10), 40, [CheckinKind.DRIFT]),
        (_uk(9, 23), 40, [CheckinKind.PLACE, CheckinKind.DRIFT]),
    ],
)
def test_due_kinds(now: datetime, messages: int, expected: list[CheckinKind]) -> None:
    assert checkins.due_kinds(LATE, messages, now) == expected


def test_summer_time_moves_the_windows() -> None:
    # In July the UK is on BST. 11:30 UTC is 12:30 in London: lunch.
    july = datetime(2026, 7, 6, 11, 30, tzinfo=UTC)
    assert checkins.due_kinds(LATE, 0, july) == [CheckinKind.LUNCH]


def test_the_day_turns_over_at_five() -> None:
    assert checkins.day_key(_uk(9, 23, 30)) == "2026-11-09"
    assert checkins.day_key(_uk(10, 1)) == "2026-11-09"
    assert checkins.day_key(_uk(10, 5)) == "2026-11-10"


def test_every_kind_has_a_question() -> None:
    assert set(checkins.QUESTIONS) == set(CheckinKind)


@pytest.fixture
async def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test.db"
    await init_db(path)
    return path


async def _next(
    db_path: Path, session_id: str, message_count: int, now: datetime
) -> checkins.Checkin | None:
    day = checkins.day_key(now)
    return checkins.next_checkin(
        await sqlite_dal.acknowledged_checkins(db_path, session_id, day),
        await sqlite_dal.muted_checkins(db_path, session_id, day),
        late_window=LATE,
        message_count=message_count,
        now=now,
    )


async def test_acknowledged_checkin_stays_away_for_the_night(db_path: Path) -> None:
    async def due(now: datetime, session_id: str = "a") -> CheckinKind | None:
        found = await _next(db_path, session_id, 3, now)
        return found.kind if found else None

    assert await due(_uk(9, 23)) is CheckinKind.PLACE
    await sqlite_dal.acknowledge_checkin(db_path, CheckinKind.PLACE, "a", _uk(9, 23))

    assert await due(_uk(9, 23, 30)) is None
    # After midnight it is still the same night, in any chat.
    assert await due(_uk(10, 1), session_id="b") is None
    # The next night it asks again.
    assert await due(_uk(10, 23)) is CheckinKind.PLACE


async def test_drift_is_acknowledged_per_chat(db_path: Path) -> None:
    async def due(session_id: str) -> CheckinKind | None:
        found = await _next(db_path, session_id, 40, _uk(9, 10))
        return found.kind if found else None

    await sqlite_dal.acknowledge_checkin(db_path, CheckinKind.DRIFT, "a", _uk(9, 10))
    assert await due("a") is None
    assert await due("b") is CheckinKind.DRIFT


async def test_the_next_kind_shows_after_the_first_is_acknowledged(db_path: Path) -> None:
    now = _uk(9, 23)
    await sqlite_dal.acknowledge_checkin(db_path, CheckinKind.PLACE, "a", now)
    found = await _next(db_path, "a", 40, now)
    assert found is not None
    assert (found.kind, found.question) == (
        CheckinKind.DRIFT,
        "Is this still the conversation you came for?",
    )


async def test_a_checkin_is_muted_for_five_minutes_and_only_once(db_path: Path) -> None:
    async def due(now: datetime) -> tuple[CheckinKind, bool] | None:
        found = await _next(db_path, "a", 3, now)
        return (found.kind, found.can_mute) if found else None

    start = _uk(9, 23)
    assert await due(start) == (CheckinKind.PLACE, True)

    await sqlite_dal.mute_checkin(db_path, CheckinKind.PLACE, "a", start)
    assert await due(start + timedelta(minutes=4, seconds=59)) is None
    assert await due(start + timedelta(minutes=5)) == (CheckinKind.PLACE, False)

    # A second mute does not start a new five minutes.
    await sqlite_dal.mute_checkin(db_path, CheckinKind.PLACE, "a", start + timedelta(minutes=6))
    assert await due(start + timedelta(minutes=7)) == (CheckinKind.PLACE, False)

    # The next night is a new check-in.
    assert await due(_uk(10, 23)) == (CheckinKind.PLACE, True)


async def test_a_muted_checkin_lets_the_next_kind_show(db_path: Path) -> None:
    now = _uk(9, 23)
    await sqlite_dal.mute_checkin(db_path, CheckinKind.PLACE, "a", now)
    found = await _next(db_path, "a", 40, now)
    assert found is not None
    assert (found.kind, found.can_mute) == (CheckinKind.DRIFT, True)


# ----- routes -----


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(tmp_path / "test.db"))
    # The whole day is "late", so a check-in is due whenever the test runs.
    monkeypatch.setenv("ALLY_LATE_WINDOW", "00:00-23:59")
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    monkeypatch.delenv("ALLY_CHECKINS", raising=False)
    from app.main import app

    async with (
        _lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


@contextlib.asynccontextmanager
async def _lifespan(app: object) -> AsyncIterator[None]:
    from app.main import app as fastapi_app

    async with fastapi_app.router.lifespan_context(fastapi_app):
        yield


async def test_checkin_route_asks_then_stays_quiet_after_ack(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    sid = (await create_session(tmp_path / "test.db")).id

    first = (await client.get(f"/api/sessions/{sid}/checkin")).json()
    assert first == {
        "checkin": {"kind": "place", "question": "Are you in the right place?", "can_mute": True}
    }

    ack = await client.post(f"/api/sessions/{sid}/checkin/place/ack")
    assert ack.status_code == 204

    after = (await client.get(f"/api/sessions/{sid}/checkin")).json()
    assert after["checkin"] is None or after["checkin"]["kind"] != "place"


async def test_checkin_route_mutes_once(client: httpx.AsyncClient, tmp_path: Path) -> None:
    sid = (await create_session(tmp_path / "test.db")).id

    assert (await client.post(f"/api/sessions/{sid}/checkin/place/mute")).status_code == 204
    muted = (await client.get(f"/api/sessions/{sid}/checkin")).json()
    assert muted["checkin"] is None or muted["checkin"]["kind"] != "place"
    assert (await client.post("/api/sessions/nope/checkin/place/mute")).status_code == 404


async def test_checkin_route_counts_text_messages_for_drift(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    db = tmp_path / "test.db"
    sid = (await create_session(db)).id
    await client.post(f"/api/sessions/{sid}/checkin/place/ack")
    for kind in ("lunch", "dinner", "outside"):
        await client.post(f"/api/sessions/{sid}/checkin/{kind}/ack")
    assert (await client.get(f"/api/sessions/{sid}/checkin")).json() == {"checkin": None}

    await asyncio.gather(
        *(
            append_message(
                db, session_id=sid, role="user", kind="text", content_json='{"text": "x"}'
            )
            for _ in range(checkins.DRIFT_MESSAGE_COUNT)
        )
    )
    due = (await client.get(f"/api/sessions/{sid}/checkin")).json()["checkin"]
    assert due["kind"] == "drift"


async def test_checkin_routes_reject_unknown_chat_and_kind(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    sid = (await create_session(tmp_path / "test.db")).id
    assert (await client.get("/api/sessions/nope/checkin")).status_code == 404
    assert (await client.post("/api/sessions/nope/checkin/place/ack")).status_code == 404
    assert (await client.post(f"/api/sessions/{sid}/checkin/nap/ack")).status_code == 422


async def test_checkins_off_never_asks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("ALLY_LATE_WINDOW", "00:00-23:59")
    monkeypatch.setenv("ALLY_CHECKINS", "off")
    monkeypatch.delenv("AGENT_BACKEND", raising=False)
    from app.main import app

    async with (
        _lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        sid = (await create_session(tmp_path / "test.db")).id
        assert (await c.get(f"/api/sessions/{sid}/checkin")).json() == {"checkin": None}


def test_checkins_switch_rejects_other_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("ALLY_CHECKINS", "maybe")
    from app.config import load_settings

    with pytest.raises(RuntimeError, match="ALLY_CHECKINS"):
        load_settings()
