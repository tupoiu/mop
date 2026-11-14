"""Ally check-ins: one leading question at certain moments. No model call.

See ``specs/ally-checkins/spec.md``. The rules are pure functions of the clock
and the chat's message count. Acknowledgements and mutes are stored per day.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo

import aiosqlite

_UK_ZONE = ZoneInfo("Europe/London")
# The day turns over at 05:00, so 23:30 and 01:00 belong to the same night.
_DAY_STARTS = timedelta(hours=5)
DRIFT_MESSAGE_COUNT = 40
MUTE_FOR = timedelta(minutes=5)

SCHEMA = """
CREATE TABLE IF NOT EXISTS ally_checkins (
    kind             TEXT NOT NULL,
    scope            TEXT NOT NULL,
    day              TEXT NOT NULL,
    acknowledged_at  TEXT NOT NULL,
    PRIMARY KEY (kind, scope, day)
);
CREATE TABLE IF NOT EXISTS ally_checkin_mutes (
    kind      TEXT NOT NULL,
    scope     TEXT NOT NULL,
    day       TEXT NOT NULL,
    muted_at  TEXT NOT NULL,
    PRIMARY KEY (kind, scope, day)
);
"""


class CheckinKind(StrEnum):
    """In priority order: the first one due is the one shown."""

    PLACE = "place"
    LUNCH = "lunch"
    DINNER = "dinner"
    OUTSIDE = "outside"
    DRIFT = "drift"


QUESTIONS: dict[CheckinKind, str] = {
    CheckinKind.PLACE: "Are you in the right place?",
    CheckinKind.LUNCH: "Are you forgetting something?",
    CheckinKind.DINNER: "Are you forgetting something?",
    CheckinKind.OUTSIDE: "Is there somewhere you meant to be this morning?",
    CheckinKind.DRIFT: "Is this still the conversation you came for?",
}


@dataclass(frozen=True)
class Checkin:
    kind: CheckinKind
    question: str
    # False after the one mute of this check-in was used.
    can_mute: bool


@dataclass(frozen=True)
class Window:
    """A UK time-of-day span ``[start, end)``. It may cross midnight."""

    start: time
    end: time

    def holds(self, moment: time) -> bool:
        if self.start > self.end:
            return moment >= self.start or moment < self.end
        return self.start <= moment < self.end


_LUNCH = Window(time(12, 0), time(14, 0))
_DINNER = Window(time(18, 0), time(20, 0))
_MORNING = Window(time(8, 0), time(12, 0))
_SATURDAY = 5


def uk_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(_UK_ZONE)


def day_key(now: datetime | None = None) -> str:
    """The check-in day of ``now``: the UK date, turning over at 05:00."""
    shifted: date = (uk_now(now) - _DAY_STARTS).date()
    return shifted.isoformat()


def scope_of(kind: CheckinKind, session_id: str) -> str:
    """``drift`` is acknowledged per chat. The others are acknowledged once for all chats."""
    return session_id if kind is CheckinKind.DRIFT else ""


def due_kinds(
    late_window: Window, message_count: int, now: datetime | None = None
) -> list[CheckinKind]:
    """Every check-in whose moment has come, in priority order."""
    local = uk_now(now)
    moment = local.time()
    conditions = {
        CheckinKind.PLACE: late_window.holds(moment),
        CheckinKind.LUNCH: _LUNCH.holds(moment),
        CheckinKind.DINNER: _DINNER.holds(moment),
        CheckinKind.OUTSIDE: local.weekday() >= _SATURDAY and _MORNING.holds(moment),
        CheckinKind.DRIFT: message_count >= DRIFT_MESSAGE_COUNT,
    }
    return [kind for kind in CheckinKind if conditions[kind]]


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _connect(path: Path) -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(path) as conn:
        yield conn


async def acknowledge(
    path: Path, kind: CheckinKind, session_id: str, now: datetime | None = None
) -> None:
    stamp = (now or datetime.now(UTC)).isoformat()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO ally_checkins (kind, scope, day, acknowledged_at) "
            "VALUES (?, ?, ?, ?)",
            (kind.value, scope_of(kind, session_id), day_key(now), stamp),
        )
        await conn.commit()


async def mute(path: Path, kind: CheckinKind, session_id: str, now: datetime | None = None) -> None:
    """Hide the check-in for ``MUTE_FOR``. Only the first mute of a check-in counts."""
    stamp = (now or datetime.now(UTC)).isoformat()
    async with _connect(path) as conn:
        await conn.execute(
            "INSERT OR IGNORE INTO ally_checkin_mutes (kind, scope, day, muted_at) "
            "VALUES (?, ?, ?, ?)",
            (kind.value, scope_of(kind, session_id), day_key(now), stamp),
        )
        await conn.commit()


async def _muted(path: Path, session_id: str, day: str) -> dict[CheckinKind, datetime]:
    """When each check-in of the day was muted."""
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT kind, muted_at FROM ally_checkin_mutes WHERE day = ? AND scope IN ('', ?)",
            (day, session_id),
        )
        rows = await cursor.fetchall()
    return {CheckinKind(r[0]): datetime.fromisoformat(r[1]) for r in rows if r[0] in CheckinKind}


async def _acknowledged(path: Path, session_id: str, day: str) -> set[CheckinKind]:
    async with _connect(path) as conn:
        cursor = await conn.execute(
            "SELECT kind FROM ally_checkins WHERE day = ? AND scope IN ('', ?)",
            (day, session_id),
        )
        rows = await cursor.fetchall()
    return {CheckinKind(r[0]) for r in rows if r[0] in CheckinKind}


async def next_checkin(
    path: Path,
    *,
    session_id: str,
    late_window: Window,
    message_count: int,
    now: datetime | None = None,
) -> Checkin | None:
    """The first due check-in that is not acknowledged today and not muted now, if any."""
    due = due_kinds(late_window, message_count, now)
    if not due:
        return None
    moment = now or datetime.now(UTC)
    done = await _acknowledged(path, session_id, day_key(now))
    muted = await _muted(path, session_id, day_key(now))
    for kind in due:
        muted_at = muted.get(kind)
        if kind in done or (muted_at is not None and moment < muted_at + MUTE_FOR):
            continue
        return Checkin(kind=kind, question=QUESTIONS[kind], can_mute=muted_at is None)
    return None
