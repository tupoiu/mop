import logging
import pkgutil
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from claude_agent_sdk import SdkMcpTool, tool

from app.tools._context import ToolContext

# ----- 4.1: example tools -----


def test_echo_module_exports_a_tool() -> None:
    from app.tools.echo import TOOLS

    assert len(TOOLS) == 1
    assert isinstance(TOOLS[0], SdkMcpTool)
    assert TOOLS[0].name == "echo"


def _ctx(tmp_path: Path, *, web_fetch: bool) -> ToolContext:
    return ToolContext(
        db_path=tmp_path / "t.db",
        session_id="s",
        blocks_backup_dir=tmp_path / "bk",
        web_fetch=web_fetch,
    )


def test_read_url_is_offered_only_while_web_fetch_is_on(tmp_path: Path) -> None:
    from app.tools import turn_tools
    from app.tools.read_url import build_tools

    assert build_tools(_ctx(tmp_path, web_fetch=False)) == []
    on = build_tools(_ctx(tmp_path, web_fetch=True))
    assert [t.name for t in on] == ["read_url"]
    assert isinstance(on[0], SdkMcpTool)

    # No context (a side-model call) and a turn with fetch off both leave it out.
    assert "read_url" not in [t.name for t in turn_tools(None)]
    assert "read_url" not in [t.name for t in turn_tools(_ctx(tmp_path, web_fetch=False))]
    assert "read_url" in [t.name for t in turn_tools(_ctx(tmp_path, web_fetch=True))]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:10000/api/sessions",
        "http://localhost/",
        "http://10.0.0.5/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://100.64.0.1/",
    ],
)
async def test_read_url_refuses_private_addresses(url: str) -> None:
    from app.tools.read_url import read_url

    with pytest.raises(ValueError, match="not a public address"):
        await read_url.handler({"url": url})


def _mock_client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    from app.tools.read_url import refuse_private_hosts

    return httpx.AsyncClient(
        transport=handler, follow_redirects=True, event_hooks={"request": [refuse_private_hosts]}
    )


async def test_read_url_fetches_a_public_address(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.tools import read_url as module

    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="tide tables"))
    monkeypatch.setattr(module, "_client", lambda: _mock_client(transport))

    result = await module.read_url.handler({"url": "http://93.184.216.34/"})

    assert result["content"][0]["text"] == "tide tables"


async def test_read_url_returns_a_web_page_as_its_visible_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tools import read_url as module

    page = (
        "<html><head><title>T</title><style>p { color: red }</style></head><body>"
        "<script>var hidden = 1;</script><h1>Elephants</h1>\n<p>They live <b>60</b> years.</p>"
        "</body></html>"
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text=page, headers={"content-type": "text/html"})
    )
    monkeypatch.setattr(module, "_client", lambda: _mock_client(transport))

    result = await module.read_url.handler({"url": "http://93.184.216.34/"})

    assert result["content"][0]["text"] == "Elephants They live 60 years."


async def test_read_url_refuses_a_redirect_to_a_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The public page answers with a redirect to mop's own API."""
    from app.tools import read_url as module

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "93.184.216.34":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:10000/api/sessions"})
        return httpx.Response(200, text="private data")

    monkeypatch.setattr(module, "_client", lambda: _mock_client(httpx.MockTransport(respond)))

    with pytest.raises(ValueError, match="not a public address"):
        await module.read_url.handler({"url": "http://93.184.216.34/"})


async def test_echo_handler_returns_input_unchanged() -> None:
    from app.tools.echo import TOOLS

    result = await TOOLS[0].handler({"text": "hello world"})
    assert result == {"content": [{"type": "text", "text": "hello world"}]}


async def test_echo_handler_validates_args_via_pydantic() -> None:
    from pydantic import ValidationError

    from app.tools.echo import TOOLS

    with pytest.raises(ValidationError):
        await TOOLS[0].handler({"text": 123})  # type: ignore[arg-type]


async def test_echo_handler_rejects_missing_required_field() -> None:
    from pydantic import ValidationError

    from app.tools.echo import TOOLS

    with pytest.raises(ValidationError):
        await TOOLS[0].handler({})


# ----- 4.2: production smoke -----


def test_app_tools_registers_the_static_example() -> None:
    from app.tools import discover_tools

    registry = discover_tools()
    assert registry.mcp_server is not None
    assert sorted(registry.allowed_tools) == ["mcp__local__echo"]


# ----- 4.2: extract_tools (TOOLS-attribute contract) -----


def _make_module(name: str = "fake") -> ModuleType:
    return ModuleType(name)


def _make_tool(name: str) -> SdkMcpTool[Any]:
    @tool(name, "fixture", {})
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": ""}]}

    return handler  # type: ignore[return-value]


def test_extract_tools_returns_empty_when_TOOLS_absent() -> None:
    from app.tools import extract_tools

    assert extract_tools("fake", _make_module()) == []


def test_extract_tools_collects_valid_entries() -> None:
    from app.tools import extract_tools

    module = _make_module()
    module.TOOLS = [_make_tool("a"), _make_tool("b")]  # type: ignore[attr-defined]

    result = extract_tools("fake", module)
    assert [t.name for t in result] == ["a", "b"]


def test_extract_tools_logs_when_TOOLS_is_not_a_list(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.tools import extract_tools

    module = _make_module()
    module.TOOLS = "not a list"  # type: ignore[attr-defined]

    with caplog.at_level(logging.ERROR, logger="app.tools"):
        assert extract_tools("fake", module) == []
    assert any("malformed" in r.getMessage().lower() for r in caplog.records)


def test_extract_tools_filters_non_sdkmcptool_entries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.tools import extract_tools

    module = _make_module()
    module.TOOLS = [_make_tool("real"), "imposter", 42]  # type: ignore[attr-defined]

    with caplog.at_level(logging.ERROR, logger="app.tools"):
        result = extract_tools("fake", module)
    assert [t.name for t in result] == ["real"]
    assert sum("non-SdkMcpTool" in r.getMessage() for r in caplog.records) == 2


# ----- 4.2: walk_package (broken-module tolerance) -----


def test_walk_package_skips_modules_that_fail_to_import(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.tools import walk_package

    fake_pkg = _make_module("fake_pkg")
    fake_pkg.__path__ = []  # type: ignore[attr-defined]

    fake_modules = [
        pkgutil.ModuleInfo(module_finder=None, name="fake_pkg.bad", ispkg=False),
        pkgutil.ModuleInfo(module_finder=None, name="fake_pkg.good", ispkg=False),
    ]
    monkeypatch.setattr(
        "app.tools.pkgutil.iter_modules", lambda paths, prefix="": iter(fake_modules)
    )

    good_module = _make_module("fake_pkg.good")
    good_module.TOOLS = [_make_tool("good_tool")]  # type: ignore[attr-defined]

    def fake_import(name: str) -> ModuleType:
        if name == "fake_pkg.bad":
            raise ImportError("intentionally broken")
        if name == "fake_pkg.good":
            return good_module
        raise AssertionError(f"unexpected import: {name}")

    monkeypatch.setattr("app.tools.importlib.import_module", fake_import)

    with caplog.at_level(logging.ERROR, logger="app.tools"):
        result = walk_package(fake_pkg)

    assert [t.name for t in result] == ["good_tool"]
    assert any("fake_pkg.bad" in r.getMessage() for r in caplog.records)
