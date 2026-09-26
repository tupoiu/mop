#!/usr/bin/env python3
"""Headless check of the model statusline: under the composer and in the Ally header.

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
from tests_e2e.conftest import _build_stub_app

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "model_statusline"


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
    parser.add_argument(
        "--url", default=None, help="Existing server URL; otherwise a stub is started"
    )
    args = parser.parse_args()
    SHOTS.mkdir(parents=True, exist_ok=True)

    url, server, thread = (args.url, None, None) if args.url else _serve()
    failures: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1200, "height": 800})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

            page.goto(url)
            page.wait_for_selector("#model-line")
            page.wait_for_timeout(400)
            page.screenshot(path=SHOTS / "01_desktop_load.png")

            line = page.locator("#model-line").inner_text()
            ally = page.locator("#ally-model").inner_text()
            print(f"composer statusline = {line!r}")
            print(f"ally model = {ally!r}")
            if "claude-opus-5" not in line:
                failures.append("composer statusline does not name the chat model")
            if "claude-haiku" not in ally:
                failures.append("ally header does not name the summary model")

            colour = page.eval_on_selector("#model-line", "el => getComputedStyle(el).color")
            print(f"statusline colour = {colour}")

            # Crop to the two regions so the greys are readable at a glance.
            page.locator(".composer").screenshot(path=SHOTS / "02_composer_region.png")
            page.locator("#ally-panel").screenshot(path=SHOTS / "03_ally_panel.png")

            page.set_viewport_size({"width": 390, "height": 780})
            page.wait_for_timeout(300)
            page.screenshot(path=SHOTS / "04_mobile.png")
            if not page.locator("#model-line").is_visible():
                failures.append("statusline not visible on mobile")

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
    print("✓ model statusline renders in both places")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
