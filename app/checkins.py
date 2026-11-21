"""Ally check-ins: one leading question at certain moments. No model call.

See ``specs/ally-checkins/spec.md``. The rules are pure functions of the clock
and the chat's message count. Acknowledgements and mutes are stored per day in ``app.sqlite_dal``.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

_UK_ZONE = ZoneInfo("Europe/London")
# The day turns over at 05:00, so 23:30 and 01:00 belong to the same night.
_DAY_STARTS = timedelta(hours=5)
DRIFT_MESSAGE_COUNT = 40
MUTE_FOR = timedelta(minutes=5)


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


def next_checkin(
    acknowledged: set[CheckinKind],
    muted: dict[CheckinKind, datetime],
    *,
    late_window: Window,
    message_count: int,
    now: datetime | None = None,
) -> Checkin | None:
    """The first due check-in that is not acknowledged today and not muted now, if any.

    ``muted`` says when each check-in of the day was muted.
    """
    moment = now or datetime.now(UTC)
    for kind in due_kinds(late_window, message_count, now):
        muted_at = muted.get(kind)
        if kind in acknowledged or (muted_at is not None and moment < muted_at + MUTE_FOR):
            continue
        return Checkin(kind=kind, question=QUESTIONS[kind], can_mute=muted_at is None)
    return None
