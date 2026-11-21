"""HTTP routes for Ally check-ins. See ``specs/ally-checkins/spec.md``."""

from fastapi import APIRouter, HTTPException, Request, Response, status
from typing_extensions import TypedDict

from app import ally, checkins, sqlite_dal
from app.checkins import CheckinKind, Window
from app.config import Settings
from app.sqlite_dal import get_session, list_messages

api = APIRouter(prefix="/api")


class CheckinOut(TypedDict):
    kind: str
    question: str
    can_mute: bool


class CheckinResponse(TypedDict):
    checkin: CheckinOut | None


async def _require_session(request: Request, session_id: str) -> Settings:
    settings: Settings = request.app.state.settings
    if await get_session(settings.conversations_db_path, session_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    return settings


@api.get("/sessions/{session_id}/checkin")
async def _get_checkin(request: Request, session_id: str) -> CheckinResponse:
    settings = await _require_session(request, session_id)
    if not settings.ally_checkins:
        return CheckinResponse(checkin=None)
    db = settings.conversations_db_path
    late = ally.parse_late_window(settings.ally_late_window)
    metrics = ally.compute_metrics(await list_messages(db, session_id))
    day = checkins.day_key()
    due = checkins.next_checkin(
        await sqlite_dal.acknowledged_checkins(db, session_id, day),
        await sqlite_dal.muted_checkins(db, session_id, day),
        late_window=Window(late.start, late.end),
        message_count=metrics.message_count,
    )
    if due is None:
        return CheckinResponse(checkin=None)
    return CheckinResponse(
        checkin=CheckinOut(kind=due.kind.value, question=due.question, can_mute=due.can_mute)
    )


@api.post("/sessions/{session_id}/checkin/{kind}/ack", status_code=status.HTTP_204_NO_CONTENT)
async def _ack_checkin(request: Request, session_id: str, kind: CheckinKind) -> Response:
    settings = await _require_session(request, session_id)
    await sqlite_dal.acknowledge_checkin(settings.conversations_db_path, kind, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@api.post("/sessions/{session_id}/checkin/{kind}/mute", status_code=status.HTTP_204_NO_CONTENT)
async def _mute_checkin(request: Request, session_id: str, kind: CheckinKind) -> Response:
    settings = await _require_session(request, session_id)
    await sqlite_dal.mute_checkin(settings.conversations_db_path, kind, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
