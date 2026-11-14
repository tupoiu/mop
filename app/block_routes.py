"""HTTP routes for HTML blocks: the JSON API and the sandboxed permalinks.

``api`` serves ``/api/blocks...`` and the grant routes. ``pages`` serves
``/b/{id}`` and ``/b/{id}/v/{n}`` with the block CSP from the spec.
"""

from html import escape

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel
from typing_extensions import TypedDict

from app import blocks, sqlite_dal
from app.blocks import BlockRow
from app.sqlite_dal import get_session

# One header line. The sandbox without allow-same-origin gives the page an opaque origin.
BLOCK_CSP = (
    "sandbox allow-scripts allow-forms allow-modals allow-pointer-lock; "
    "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
    "img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)
# The viewer is mop's own page around a block opened as a tab. It runs no script.
# Its frame-src keeps the block's frame on this origin, so a block cannot navigate out.
VIEWER_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; frame-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
FRAME_SANDBOX = "allow-scripts allow-forms allow-modals allow-pointer-lock"
LATEST_CACHE_CONTROL = "no-store"
VERSION_CACHE_CONTROL = "private, max-age=31536000, immutable"


def apply_block_headers(response: Response) -> None:
    """Give any ``/b/`` response the block headers, keeping a route's own choices."""
    headers = response.headers
    # The strict block policy is the default. Only the viewer sets another one.
    headers.setdefault("Content-Security-Policy", BLOCK_CSP)
    headers["X-Content-Type-Options"] = "nosniff"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Vary"] = "Sec-Fetch-Dest"
    headers.setdefault("Cache-Control", LATEST_CACHE_CONTROL)


# ---------------------------------------------------------------------------
# Response shapes
# ---------------------------------------------------------------------------


class BlockOut(TypedDict):
    id: str
    title: str
    session_id: str | None
    starred: bool
    version: int
    created_at: str
    updated_at: str


class BlockVersionOut(TypedDict):
    version: int
    created_at: str
    url: str


class BlockDetailOut(BlockOut):
    versions: list[BlockVersionOut]


class GrantOut(TypedDict):
    session_id: str
    block_id: str
    granted: bool


class GrantListOut(TypedDict):
    block_ids: list[str]


class _StarBody(BaseModel):
    starred: bool


def _block_out(b: BlockRow) -> BlockOut:
    return BlockOut(
        id=b.id,
        title=b.title,
        session_id=b.session_id,
        starred=b.starred,
        version=b.version,
        created_at=b.created_at,
        updated_at=b.updated_at,
    )


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")


async def _existing_block(request: Request, block_id: str) -> BlockRow:
    db = request.app.state.settings.conversations_db_path
    block = await sqlite_dal.get_block(db, block_id) if blocks.is_block_id(block_id) else None
    if block is None:
        raise _not_found("block")
    return block


# ---------------------------------------------------------------------------
# JSON API
# ---------------------------------------------------------------------------

api = APIRouter(prefix="/api")


@api.get("/blocks")
async def _list_blocks(request: Request) -> dict[str, list[BlockOut]]:
    db = request.app.state.settings.conversations_db_path
    return {"blocks": [_block_out(b) for b in await sqlite_dal.list_blocks(db)]}


@api.get("/blocks/{block_id}")
async def _get_block(request: Request, block_id: str) -> BlockDetailOut:
    block = await _existing_block(request, block_id)
    db = request.app.state.settings.conversations_db_path
    versions = await sqlite_dal.list_block_versions(db, block.id)
    return BlockDetailOut(
        **_block_out(block),
        versions=[
            BlockVersionOut(
                version=v.version,
                created_at=v.created_at,
                url=blocks.version_url(v.block_id, v.version),
            )
            for v in versions
        ],
    )


@api.put("/blocks/{block_id}/star")
async def _star_block(request: Request, block_id: str, body: _StarBody) -> BlockOut:
    await _existing_block(request, block_id)
    db = request.app.state.settings.conversations_db_path
    block = await sqlite_dal.set_block_starred(db, block_id, body.starred)
    if block is None:
        raise _not_found("block")
    return _block_out(block)


async def _grant_target(request: Request, session_id: str, block_id: str) -> None:
    db = request.app.state.settings.conversations_db_path
    if await get_session(db, session_id) is None:
        raise _not_found("session")
    await _existing_block(request, block_id)


@api.get("/sessions/{session_id}/grants")
async def _list_grants(request: Request, session_id: str) -> GrantListOut:
    db = request.app.state.settings.conversations_db_path
    if await get_session(db, session_id) is None:
        raise _not_found("session")
    return GrantListOut(block_ids=sorted(await sqlite_dal.granted_block_ids(db, session_id)))


@api.put("/sessions/{session_id}/grants/{block_id}")
async def _grant(request: Request, session_id: str, block_id: str) -> GrantOut:
    await _grant_target(request, session_id, block_id)
    await sqlite_dal.grant_block(
        request.app.state.settings.conversations_db_path, session_id, block_id
    )
    return GrantOut(session_id=session_id, block_id=block_id, granted=True)


@api.delete("/sessions/{session_id}/grants/{block_id}")
async def _revoke(request: Request, session_id: str, block_id: str) -> GrantOut:
    await _grant_target(request, session_id, block_id)
    await sqlite_dal.revoke_block_grant(
        request.app.state.settings.conversations_db_path, session_id, block_id
    )
    return GrantOut(session_id=session_id, block_id=block_id, granted=False)


# ---------------------------------------------------------------------------
# Permalinks
# ---------------------------------------------------------------------------

pages = APIRouter()


def _page(html: str, cache_control: str) -> HTMLResponse:
    response = HTMLResponse(html, headers={"Cache-Control": cache_control})
    apply_block_headers(response)
    return response


def _is_frame_request(request: Request) -> bool:
    """Block HTML is served into frames only. A tab gets the viewer."""
    dest = request.headers.get("sec-fetch-dest")
    if dest is None:
        # Browsers send no fetch metadata on plain-HTTP origins. Trust the marker there.
        return request.query_params.get("frame") == "1"
    return dest == "iframe"


def _viewer(title: str, path: str) -> HTMLResponse:
    """A page with no script that frames the block at ``path``."""
    html = (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)} \u00b7 mop block</title>"
        "<style>html,body{margin:0;height:100%}"
        "iframe{display:block;width:100%;height:100%;border:0}</style></head>"
        f'<body><iframe sandbox="{FRAME_SANDBOX}" referrerpolicy="no-referrer" '
        f'title="{escape(title)}" src="{escape(path)}?frame=1"></iframe></body></html>\n'
    )
    response = HTMLResponse(
        html,
        headers={"Content-Security-Policy": VIEWER_CSP, "Cache-Control": LATEST_CACHE_CONTROL},
    )
    apply_block_headers(response)
    return response


def _page_not_found() -> Response:
    response = Response("block not found", status_code=404, media_type="text/plain")
    apply_block_headers(response)
    return response


@pages.get("/b/{block_id}", response_model=None)
async def _latest_page(request: Request, block_id: str) -> Response:
    if not blocks.is_block_id(block_id):
        return _page_not_found()
    db = request.app.state.settings.conversations_db_path
    block = await sqlite_dal.get_block(db, block_id)
    html = await sqlite_dal.get_block_html(db, block_id)
    if block is None or html is None:
        return _page_not_found()
    if not _is_frame_request(request):
        return _viewer(block.title, f"/b/{block_id}")
    return _page(html, LATEST_CACHE_CONTROL)


@pages.get("/b/{block_id}/v/{version}", response_model=None)
async def _version_page(request: Request, block_id: str, version: str) -> Response:
    # The version is parsed here so a bad one is a 404 with block headers, not a 422.
    if not blocks.is_block_id(block_id) or not version.isdecimal():
        return _page_not_found()
    db = request.app.state.settings.conversations_db_path
    block = await sqlite_dal.get_block(db, block_id)
    html = await sqlite_dal.get_block_html(db, block_id, int(version))
    if block is None or html is None:
        return _page_not_found()
    if not _is_frame_request(request):
        return _viewer(block.title, f"/b/{block_id}/v/{int(version)}")
    return _page(html, VERSION_CACHE_CONTROL)
