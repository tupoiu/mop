#!/usr/bin/env python3
"""Headless check of the mobile sidebar drawer: collapsed by default, toggles open,
closes on backdrop click, and stays fixed open at desktop width.

Runs against the tests_e2e stub backend so no real agent or database is needed.
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests_e2e.conftest import _build_stub_app  # noqa: E402

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "mobile_sidebar"


def _serve() -> tuple[str, uvicorn.Server, threading.Thread]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(app=_build_stub_app(), host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError("stub backend failed to start within 5s")
    return f"http://127.0.0.1:{port}", server, thread


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=None, help="Existing server URL; otherwise a stub is started")
    args = parser.parse_args()
    SHOTS.mkdir(parents=True, exist_ok=True)

    url, server, thread = (args.url, None, None) if args.url else _serve()
    failures: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 780})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

            page.goto(url)
            page.wait_for_selector("#sidebar-toggle")
            page.wait_for_timeout(300)
            page.screenshot(path=SHOTS / "01_mobile_collapsed.png")
            sidebar_box = page.locator("#sidebar").bounding_box()
            print(f"mobile, collapsed: sidebar box = {sidebar_box}")
            if sidebar_box and sidebar_box["x"] + sidebar_box["width"] > 1:
                failures.append("sidebar is not off-canvas on mobile at load")
            if not page.locator("#sidebar-toggle").is_visible():
                failures.append("toggle button not visible on mobile")

            page.click("#sidebar-toggle")
            page.wait_for_timeout(400)
            page.screenshot(path=SHOTS / "02_mobile_open.png")
            sidebar_box = page.locator("#sidebar").bounding_box()
            print(f"mobile, open: sidebar box = {sidebar_box}")
            if not sidebar_box or sidebar_box["x"] < -1:
                failures.append("sidebar did not slide in when toggled")
            if page.locator("#sidebar-backdrop").is_hidden():
                failures.append("backdrop not shown while drawer is open")

            # Click to the right of the drawer, on the exposed part of the backdrop.
            page.click("#sidebar-backdrop", position={"x": 340, "y": 400})
            page.wait_for_timeout(400)
            page.screenshot(path=SHOTS / "03_mobile_closed_via_backdrop.png")
            sidebar_box = page.locator("#sidebar").bounding_box()
            print(f"mobile, after backdrop click: sidebar box = {sidebar_box}")
            if sidebar_box and sidebar_box["x"] + sidebar_box["width"] > 1:
                failures.append("backdrop click did not close the drawer")

            # Selecting a session should also close the drawer.
            page.click("#sidebar-toggle")
            page.wait_for_timeout(300)
            page.click("#session-list li")
            page.wait_for_timeout(400)
            page.screenshot(path=SHOTS / "04_mobile_closed_after_select.png")
            sidebar_box = page.locator("#sidebar").bounding_box()
            print(f"mobile, after session select: sidebar box = {sidebar_box}")
            if sidebar_box and sidebar_box["x"] + sidebar_box["width"] > 1:
                failures.append("selecting a session did not close the drawer")

            # Desktop width: sidebar pinned, toggle hidden.
            page.set_viewport_size({"width": 1200, "height": 800})
            page.wait_for_timeout(300)
            page.screenshot(path=SHOTS / "05_desktop_pinned.png")
            sidebar_box = page.locator("#sidebar").bounding_box()
            print(f"desktop: sidebar box = {sidebar_box}")
            if not sidebar_box or sidebar_box["x"] < -1:
                failures.append("sidebar not pinned open at desktop width")
            if page.locator("#sidebar-toggle").is_visible():
                failures.append("toggle button visible at desktop width")

            if errors:
                failures.append(f"console/page errors: {errors}")
            browser.close()
    finally:
        if server is not None and thread is not None:
            server.should_exit = True
            thread.join(timeout=2.0)

    if failures:
        for f in failures:
            print(f"✗ {f}")
        return 1
    print("✓ mobile drawer collapses, toggles, closes on backdrop/select; desktop unchanged")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
