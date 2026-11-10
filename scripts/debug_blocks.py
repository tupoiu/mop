#!/usr/bin/env python3
"""Screenshots of the HTML block demo chats, on the real app with a temp database.

Run where Chromium can launch:
    scripts/in-browser-container.sh python scripts/debug_blocks.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.main import create_app
from tests_e2e.conftest import _free_port
from tests_e2e.test_real_app import _seed_demo_chats, _serve

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "blocks"


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    data_dir = Path(tempfile.mkdtemp(prefix="mop-blocks-"))
    os.environ.update(
        {
            "AGENT_BACKEND": "openrouter",
            "OPENROUTER_API_KEY": "debug-not-a-key",
            "CONVERSATIONS_DB_PATH": str(data_dir / "conversations.db"),
            "BLOCKS_BACKUP_DIR": str(data_dir / "block-backups"),
        }
    )
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        seed = _seed_demo_chats(data_dir / "conversations.db", data_dir / "block-backups")
        port = _free_port()
        _serve(create_app(), port)
        url = f"http://127.0.0.1:{port}"

        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(f"{url}/#{seed.CHAT_BOIDS}")
        page.locator(".block-card").nth(1).scroll_into_view_if_needed()
        page.locator(".block-card").nth(1).frame_locator("iframe").locator("canvas").wait_for()
        page.wait_for_timeout(1500)
        page.screenshot(path=str(SHOTS / "01_boids_chat.png"))

        page.goto(f"{url}/#{seed.CHAT_TIMER}")
        page.locator(".block-request").wait_for()
        page.locator(".block-card").scroll_into_view_if_needed()
        page.wait_for_timeout(800)
        page.screenshot(path=str(SHOTS / "02_timer_chat.png"))
        page.locator("#conversation").evaluate("el => el.scrollTop = el.scrollHeight")
        page.screenshot(path=str(SHOTS / "03_allow_prompt.png"))

        page.goto(f"{url}/b/{seed.TIMER_ID}")
        page.wait_for_timeout(800)
        page.screenshot(path=str(SHOTS / "04_timer_permalink.png"))

        phone = browser.new_page(viewport={"width": 390, "height": 780})
        phone.goto(f"{url}/#{seed.CHAT_BOIDS}")
        phone.locator(".block-card").first.wait_for()
        phone.wait_for_timeout(1200)
        phone.screenshot(path=str(SHOTS / "05_phone_boids.png"))
        browser.close()

    for e in errors:
        print(f"console error: {e}")
    print(f"saved screenshots to {SHOTS}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
