"""Block routes: the JSON API, the permalinks and their security headers."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app import sqlite_dal
from app.sqlite_dal import create_session

# Copied from the spec, joined into one header line.
SPEC_CSP = (
    "sandbox allow-scripts allow-forms allow-modals allow-pointer-lock; "
    "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
    "img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture
async def client(
    db_file: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    """Start the app via its ASGI lifespan, yield a client bound to it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CONVERSATIONS_DB_PATH", str(db_file))

    from app.main import app

    receive_q: asyncio.Queue[dict] = asyncio.Queue()  # type: ignore[type-arg]
    send_q: asyncio.Queue[dict] = asyncio.Queue()  # type: ignore[type-arg]

    async def _receive() -> dict:  # type: ignore[type-arg]
        return await receive_q.get()

    async def _send(msg: dict) -> None:  # type: ignore[type-arg]
        await send_q.put(msg)

    task = asyncio.ensure_future(
        app({"type": "lifespan", "asgi": {"version": "3.0"}}, _receive, _send)
    )
    await receive_q.put({"type": "lifespan.startup"})
    assert (await send_q.get())["type"] == "lifespan.startup.complete"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as c:
        yield c

    await receive_q.put({"type": "lifespan.shutdown"})
    assert (await send_q.get())["type"] == "lifespan.shutdown.complete"
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


@pytest.fixture
async def session_id(client: httpx.AsyncClient, db_file: Path) -> str:
    return (await create_session(db_file, title="owner")).id


@pytest.fixture
async def block_id(client: httpx.AsyncClient, db_file: Path, session_id: str) -> str:
    block = await sqlite_dal.create_block(
        db_file, session_id=session_id, title="Demo", html="<p>one</p>"
    )
    await sqlite_dal.add_block_version(db_file, block.id, html="<p>two</p>")
    return block.id


def _assert_block_headers(resp: httpx.Response) -> None:
    assert resp.headers.get_list("content-security-policy") == [SPEC_CSP]
    assert "x-frame-options" not in resp.headers
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"


# ----- permalinks -----


# What a browser sends when an <iframe> loads the URL, and when a tab does.
AS_FRAME = {"sec-fetch-dest": "iframe"}
AS_TAB = {"sec-fetch-dest": "document"}


async def test_latest_permalink_serves_html_with_block_headers(
    client: httpx.AsyncClient, block_id: str
) -> None:
    resp = await client.get(f"/b/{block_id}", headers=AS_FRAME)
    assert resp.status_code == 200
    assert resp.text == "<p>two</p>"
    assert resp.headers["content-type"].startswith("text/html")
    _assert_block_headers(resp)
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["vary"] == "Sec-Fetch-Dest"


async def test_version_permalink_is_immutable(client: httpx.AsyncClient, block_id: str) -> None:
    resp = await client.get(f"/b/{block_id}/v/1", headers=AS_FRAME)
    assert resp.status_code == 200
    assert resp.text == "<p>one</p>"
    _assert_block_headers(resp)
    assert "immutable" in resp.headers["cache-control"]
    assert "no-cache" not in resp.headers["cache-control"]


@pytest.mark.parametrize("suffix", ["", "/v/1"])
async def test_a_tab_gets_the_viewer_not_the_block_html(
    client: httpx.AsyncClient, block_id: str, suffix: str
) -> None:
    """Block HTML as a top-level page could navigate itself anywhere."""
    for headers in (AS_TAB, {**AS_TAB, "x-note": "frame=1 must not win over the header"}):
        resp = await client.get(f"/b/{block_id}{suffix}?frame=1", headers=headers)
        assert resp.status_code == 200
        assert "<p>" not in resp.text
        assert f'src="/b/{block_id}{suffix}?frame=1"' in resp.text
        assert 'sandbox="allow-scripts allow-forms allow-modals allow-pointer-lock"' in resp.text
        assert "<script" not in resp.text
        csp = resp.headers["content-security-policy"]
        assert "frame-src 'self'" in csp
        assert "default-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert resp.headers["cache-control"] == "no-store"
        assert resp.headers["vary"] == "Sec-Fetch-Dest"


async def test_viewer_escapes_the_block_title(
    client: httpx.AsyncClient, db_file: Path, session_id: str
) -> None:
    block = await sqlite_dal.create_block(
        db_file, session_id=session_id, title='"><script>x</script>', html="<p>one</p>"
    )
    resp = await client.get(f"/b/{block.id}", headers=AS_TAB)
    assert "<script" not in resp.text
    assert "&lt;script&gt;" in resp.text


async def test_without_fetch_metadata_the_frame_marker_decides(
    client: httpx.AsyncClient, block_id: str
) -> None:
    """Plain-HTTP origins get no Sec-Fetch-Dest. The viewer must not frame itself."""
    assert "<iframe" in (await client.get(f"/b/{block_id}")).text
    assert (await client.get(f"/b/{block_id}?frame=1")).text == "<p>two</p>"


@pytest.mark.parametrize(
    "path",
    [
        "/b/0123456789ab",
        "/b/NOT-AN-ID",
        "/b/0123456789ab/v/1",
        "/b/{id}/v/3",
        "/b/{id}/v/0",
        "/b/{id}/v/abc",
        "/b/{id}/v/-1",
        "/b/{id}/nope",
    ],
)
async def test_permalink_404s_keep_block_headers(
    client: httpx.AsyncClient, block_id: str, path: str
) -> None:
    resp = await client.get(path.replace("{id}", block_id))
    assert resp.status_code == 404
    _assert_block_headers(resp)
    assert resp.headers["cache-control"] == "no-store"


async def test_other_routes_keep_frame_deny(client: httpx.AsyncClient, block_id: str) -> None:
    for path in ("/", "/api/blocks", f"/api/blocks/{block_id}", "/api/sessions"):
        resp = await client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers["x-frame-options"] == "DENY", path
        csp = resp.headers["content-security-policy"]
        # frame-src is what stops a block's frame from navigating off this origin.
        assert "frame-src 'self'" in csp, path
        assert "script-src 'self'" in csp, path
        assert "frame-ancestors 'none'" in csp, path
        assert "unsafe" not in csp, path


# ----- JSON API -----


async def test_list_blocks(client: httpx.AsyncClient, db_file: Path, block_id: str) -> None:
    newer = await sqlite_dal.create_block(db_file, session_id=None, title="Newer", html="x")
    resp = await client.get("/api/blocks")
    assert resp.status_code == 200
    rows = resp.json()["blocks"]
    assert [r["id"] for r in rows] == [newer.id, block_id]
    assert set(rows[1]) == {
        "id",
        "title",
        "session_id",
        "starred",
        "version",
        "created_at",
        "updated_at",
    }
    assert rows[1]["version"] == 2
    assert rows[1]["starred"] is False


async def test_get_block_with_versions(
    client: httpx.AsyncClient, block_id: str, session_id: str
) -> None:
    resp = await client.get(f"/api/blocks/{block_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == block_id
    assert body["title"] == "Demo"
    assert body["session_id"] == session_id
    assert body["version"] == 2
    assert body["starred"] is False
    assert [(v["version"], v["url"]) for v in body["versions"]] == [
        (1, f"/b/{block_id}/v/1"),
        (2, f"/b/{block_id}/v/2"),
    ]
    assert all(v["created_at"] for v in body["versions"])


@pytest.mark.parametrize("bad", ["0123456789ab", "nope"])
async def test_get_block_404(client: httpx.AsyncClient, bad: str) -> None:
    assert (await client.get(f"/api/blocks/{bad}")).status_code == 404


async def test_star_block(client: httpx.AsyncClient, block_id: str) -> None:
    resp = await client.put(f"/api/blocks/{block_id}/star", json={"starred": True})
    assert resp.status_code == 200
    assert resp.json()["starred"] is True
    listed = (await client.get("/api/blocks")).json()["blocks"]
    assert listed[0]["starred"] is True

    resp = await client.put(f"/api/blocks/{block_id}/star", json={"starred": False})
    assert resp.json()["starred"] is False


async def test_star_errors(client: httpx.AsyncClient, block_id: str) -> None:
    missing = await client.put("/api/blocks/0123456789ab/star", json={"starred": True})
    assert missing.status_code == 404
    bad_body = await client.put(f"/api/blocks/{block_id}/star", json={})
    assert bad_body.status_code == 422


async def test_grant_and_revoke(client: httpx.AsyncClient, db_file: Path, block_id: str) -> None:
    other = (await create_session(db_file, title="other")).id
    url = f"/api/sessions/{other}/grants/{block_id}"

    for _ in range(2):  # idempotent
        resp = await client.put(url)
        assert resp.status_code == 200
        assert resp.json() == {"session_id": other, "block_id": block_id, "granted": True}
    assert await sqlite_dal.granted_block_ids(db_file, other) == {block_id}

    for _ in range(2):
        resp = await client.delete(url)
        assert resp.status_code == 200
        assert resp.json() == {"session_id": other, "block_id": block_id, "granted": False}
    assert await sqlite_dal.granted_block_ids(db_file, other) == set()


async def test_list_grants(client: httpx.AsyncClient, db_file: Path, block_id: str) -> None:
    other = (await create_session(db_file, title="other")).id
    assert (await client.get(f"/api/sessions/{other}/grants")).json() == {"block_ids": []}

    await client.put(f"/api/sessions/{other}/grants/{block_id}")
    resp = await client.get(f"/api/sessions/{other}/grants")
    assert resp.status_code == 200
    assert resp.json() == {"block_ids": [block_id]}

    assert (await client.get("/api/sessions/no-such-session/grants")).status_code == 404


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_grant_404s(
    client: httpx.AsyncClient, session_id: str, block_id: str, method: str
) -> None:
    for path in (
        f"/api/sessions/no-such-session/grants/{block_id}",
        f"/api/sessions/{session_id}/grants/0123456789ab",
        f"/api/sessions/{session_id}/grants/bad",
    ):
        resp = await client.request(method, path)
        assert resp.status_code == 404, path
