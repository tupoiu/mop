#!/usr/bin/env python3
"""Screenshot tour of the main UI states, against the tests_e2e stub backend.

Run where Chromium can launch:
    scripts/in-browser-container.sh python scripts/debug_ui_tour.py
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests_e2e.conftest import _build_stub_app, _free_port

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "ui_tour"


def _serve() -> str:
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app=_build_stub_app(), host="127.0.0.1", port=port, log_level="error")
    )
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError("stub backend failed to start within 5s")
    return f"http://127.0.0.1:{port}"


def _shot(page: Page, name: str) -> None:
    path = SHOTS / f"{name}.png"
    page.screenshot(path=str(path))
    print(f"saved {path}")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    url = _serve()
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(f"{url}/")
        page.locator("#session-list li").first.wait_for()
        _shot(page, "01_fresh_load")

        page.locator("#session-list li", has_text="Stored history").click()
        page.locator(".notice.error").wait_for()
        page.locator("details.tool-block").first.evaluate("el => el.open = true")
        _shot(page, "02_stored_history")

        page.locator("#session-list li").first.click()
        page.locator("#composer-input").fill("say hi")
        page.locator("#composer-input").press("Enter")
        page.locator("#ally-topic", has_text="Quantum").wait_for()
        _shot(page, "03_after_turn")

        page.locator("#random-words").click()
        page.keyboard.press("Control+Shift+P")
        page.locator("#palette-list li").first.wait_for()
        _shot(page, "04_palette")
        page.keyboard.press("Escape")

        page.locator("#session-list li", has_text="Slow reply").click()
        page.locator("#composer-input").fill("take your time")
        page.locator("#composer-input").press("Enter")
        page.locator("#composer-send", has_text="Stop").wait_for()
        _shot(page, "05_streaming_stop_button")

        phone = browser.new_page(viewport={"width": 390, "height": 760})
        phone.goto(f"{url}/#history-session")
        phone.locator(".notice.error").wait_for()
        _shot(phone, "06_phone_history")
        browser.close()

    for e in errors:
        print(f"console error: {e}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
