"""FastAPI application entry point.

Responsibilities:
- Lifespan: load settings, init DB, run tool discovery, stash settings +
  session_locks on app.state.
- Static mount: serve frontend/ so GET / delivers index.html.
- Route registration: all /api/* routes are defined here. Access control is
  handled by the reverse proxy (Caddy and Authelia), not by the app.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints
from typing_extensions import TypedDict
from uvicorn.logging import AccessFormatter, DefaultFormatter

from app import (
    agent,
    block_routes,
    checkin_routes,
    question_routes,
    server_log,
    tools,
    voice_routes,
)
from app.backends import get_backend
from app.backends.base import WebAccess
from app.config import Settings, load_settings
from app.events import serialize
from app.sqlite_dal import (
    Kind,
    Role,
    SessionRow,
    append_message,
    create_session,
    delete_session,
    get_session,
    init_db,
    list_messages,
    list_sessions,
    search_messages,
    update_session_model,
    update_session_title,
)
from app.voice.call import Call

logger = logging.getLogger(__name__)

_FRONTEND_DIR = Path(__file__).parent.parent / "frontend"

# The app loads only its own files. frame-src also binds every navigation inside
# a block's frame, so a block cannot send data out by navigating itself.
SHELL_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


# ---------------------------------------------------------------------------
# Response shapes
# ---------------------------------------------------------------------------


class _SessionOut(TypedDict):
    id: str
    title: str | None
    created_at: str
    updated_at: str
    model: str | None


def _session_out(row: SessionRow) -> _SessionOut:
    return _SessionOut(
        id=row.id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
        model=row.model,
    )


class _ModelOut(TypedDict):
    backend: str
    model: str
    ally_model: str
    marked_questions: bool
    web_search: bool
    model_choices: list[str]


class _MessageOut(TypedDict):
    ord: int
    session_id: str
    role: Role
    kind: Kind
    content_json: str
    created_at: str


class _SearchHitOut(TypedDict):
    session_id: str
    session_title: str | None
    ord: int
    role: str
    created_at: str
    snippet: str
    # Code point offsets of the match inside ``snippet``.
    match_start: int
    match_end: int


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


_TITLE_MAX_CHARS = 120
_MODEL_MAX_CHARS = 200


class _CreateSessionBody(BaseModel):
    title: str | None = None


class _UpdateSessionBody(BaseModel):
    """Fields left out stay as they are. An empty ``model`` returns to the default."""

    title: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=_TITLE_MAX_CHARS),
        ]
        | None
    ) = None
    model: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True, max_length=_MODEL_MAX_CHARS, pattern=r"^[\w.:/@+-]*$"
            ),
        ]
        | None
    ) = None


class _SendMessageBody(BaseModel):
    content: str
    web_search: bool = True
    web_fetch: bool = False


# ---------------------------------------------------------------------------
# API router  (registered before the static mount so it takes precedence)
# ---------------------------------------------------------------------------

_api = APIRouter(prefix="/api")


@_api.post("/sessions")
async def _create_session(request: Request, body: _CreateSessionBody | None = None) -> _SessionOut:
    db = request.app.state.settings.conversations_db_path
    row = await create_session(db, title=body.title if body else None)
    return _session_out(row)


@_api.get("/model")
async def _get_model(request: Request) -> _ModelOut:
    settings: Settings = request.app.state.settings
    backend = get_backend(settings)
    return _ModelOut(
        backend=settings.agent_backend,
        model=backend.get_model(settings),
        ally_model=settings.ally_summary_model,
        marked_questions=settings.marked_questions,
        web_search=backend.web_search,
        model_choices=list(settings.model_choices),
    )


@_api.get("/sessions")
async def _list_sessions(request: Request) -> dict[str, list[_SessionOut]]:
    db = request.app.state.settings.conversations_db_path
    rows = await list_sessions(db)
    return {"sessions": [_session_out(r) for r in rows]}


@_api.patch("/sessions/{session_id}")
async def _update_session(
    request: Request, session_id: str, body: _UpdateSessionBody
) -> _SessionOut:
    db = request.app.state.settings.conversations_db_path
    if await get_session(db, session_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    if body.title is not None:
        await update_session_title(db, session_id, body.title)
    if body.model is not None:
        await update_session_model(db, session_id, body.model or None)
    row = await get_session(db, session_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    return _session_out(row)


@_api.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def _delete_session(request: Request, session_id: str) -> Response:
    db = request.app.state.settings.conversations_db_path
    locks: dict[str, asyncio.Lock] = request.app.state.session_locks
    lock = locks.get(session_id)
    # A turn in flight still writes rows for this chat.
    if lock is not None and lock.locked():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="session_busy")
    if not await delete_session(db, session_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    locks.pop(session_id, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@_api.get("/sessions/{session_id}/messages")
async def _get_messages(request: Request, session_id: str) -> dict[str, list[_MessageOut]]:
    db = request.app.state.settings.conversations_db_path
    if await get_session(db, session_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    rows = await list_messages(db, session_id)
    return {
        "messages": [
            _MessageOut(
                ord=m.ord,
                session_id=m.session_id,
                role=m.role,
                kind=m.kind,
                content_json=m.content_json,
                created_at=m.created_at,
            )
            for m in rows
        ]
    }


@_api.post("/sessions/{session_id}/messages", response_model=None)
async def _send_message(
    request: Request,
    session_id: str,
    body: _SendMessageBody,
) -> StreamingResponse | JSONResponse:
    settings: Settings = request.app.state.settings
    db_path = settings.conversations_db_path

    session = await get_session(db_path, session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")

    locks: dict[str, asyncio.Lock] = request.app.state.session_locks
    if session_id not in locks:
        locks[session_id] = asyncio.Lock()
    lock = locks[session_id]

    # Refuse before saving. A rejected message must not stay in the history.
    if lock.locked():
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"error": "session_busy"},
        )
    await lock.acquire()

    try:
        await append_message(
            db_path,
            session_id=session_id,
            role="user",
            kind="text",
            content_json=json.dumps({"text": body.content}),
        )
    except BaseException:
        lock.release()
        raise

    async def _generate() -> AsyncIterator[bytes]:
        try:
            async with aclosing(
                agent.stream_turn(
                    settings,
                    db_path,
                    session,
                    body.content,
                    WebAccess(search=body.web_search, fetch=body.web_fetch),
                )
            ) as events:
                async for event in events:
                    if await request.is_disconnected():
                        break
                    yield serialize(event)
        finally:
            lock.release()

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


_SEARCH_MIN_CHARS = 2
_SEARCH_MAX_LIMIT = 100


@_api.get("/search")
async def _search(request: Request, q: str = "", limit: int = 50) -> dict[str, list[_SearchHitOut]]:
    db = request.app.state.settings.conversations_db_path
    query = q.strip()
    # A one-letter query matches nearly every message.
    if len(query) < _SEARCH_MIN_CHARS:
        return {"results": []}
    hits = await search_messages(db, query, limit=max(1, min(limit, _SEARCH_MAX_LIMIT)))
    return {
        "results": [
            _SearchHitOut(
                session_id=h.session_id,
                session_title=h.session_title,
                ord=h.ord,
                role=h.role,
                created_at=h.created_at,
                snippet=h.snippet,
                match_start=h.match_start,
                match_end=h.match_end,
            )
            for h in hits
        ]
    }


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


def _show_app_logs() -> None:
    """Send app.* records to uvicorn's handlers at uvicorn's level.

    Uvicorn configures only its own loggers, so app INFO records were dropped.
    """
    app_logger = logging.getLogger("app")
    if app_logger.handlers or logging.getLogger().handlers:
        return  # Logging is configured elsewhere.
    app_logger.handlers = list(logging.getLogger("uvicorn").handlers)
    app_logger.setLevel(logging.getLogger("uvicorn.error").getEffectiveLevel())
    # Uvicorn's console lines have no time. Add it.
    for handler in logging.getLogger("uvicorn").handlers:
        handler.setFormatter(DefaultFormatter("%(asctime)s %(levelprefix)s %(message)s"))
    for handler in logging.getLogger("uvicorn.access").handlers:
        handler.setFormatter(
            AccessFormatter(
                '%(asctime)s %(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'
            )
        )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup / shutdown lifecycle handler.

    Startup order:
    0. Route app.* logs through uvicorn's handlers.
    1. Load and validate settings from env vars.
    2. Initialise the SQLite database (idempotent DDL).
    3. Run tool discovery (walks app.tools, building the local MCP server) and
       log the discovered tools (echo, read_url, …).
    4. Stash settings and an empty session_locks dict on app.state so route
       handlers can access them without importing global state.
    """
    _show_app_logs()
    settings: Settings = load_settings()
    logger.info("Server log: %s", server_log.log_to_file(settings.log_dir))
    logger.info(
        "Settings loaded (backend=%s, model=%s, db=%s)",
        settings.agent_backend,
        settings.openrouter_model
        if settings.agent_backend == "openrouter"
        else settings.anthropic_model,
        settings.conversations_db_path,
    )

    await init_db(settings.conversations_db_path)
    logger.info("Database initialised at %s", settings.conversations_db_path)

    registry = tools.discover_tools()
    if settings.agent_backend == "openrouter":
        # The same tools, offered as function definitions and run in-process.
        logger.info(
            "Tool discovery complete: %d tool(s) offered as functions — %s",
            len(registry.allowed_tools),
            list(registry.allowed_tools),
        )
    else:
        logger.info(
            "Tool discovery complete: %d tool(s) registered — %s",
            len(registry.allowed_tools),
            list(registry.allowed_tools),
        )

    app.state.settings = settings
    session_locks: dict[str, asyncio.Lock] = {}
    app.state.session_locks = session_locks
    voice_calls: dict[str, Call] = {}
    app.state.voice_calls = voice_calls

    yield

    for call in voice_calls.values():
        call.close()

    logger.info("Shutting down.")


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app() -> FastAPI:
    """Factory that creates and configures the FastAPI application."""
    application = FastAPI(title="Claude Agent Web App", lifespan=_lifespan)

    @application.middleware("http")
    async def _security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/b/"):
            # Blocks are framed by mop. Their CSP frame-ancestors replaces X-Frame-Options.
            block_routes.apply_block_headers(response)
            return response
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = SHELL_CSP
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        # Force revalidation of static assets so edits to frontend files are
        # picked up immediately without a hard reload.
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # API routes must be registered before the static mount — FastAPI resolves
    # routes in registration order and the catch-all static mount would shadow
    # any route added after it.
    application.include_router(_api)
    application.include_router(block_routes.api)
    application.include_router(block_routes.pages)
    application.include_router(checkin_routes.api)
    application.include_router(question_routes.api)
    application.include_router(voice_routes.api)

    application.mount(
        "/",
        StaticFiles(directory=str(_FRONTEND_DIR), html=True),
        name="frontend",
    )

    return application


app: FastAPI = create_app()
