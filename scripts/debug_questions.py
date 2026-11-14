#!/usr/bin/env python3
"""Screenshots of a marked question and an Ally check-in, on the real app.

Run where Chromium can launch:
    scripts/in-browser-container.sh python scripts/debug_questions.py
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
from tests_e2e.test_marked_questions import _fake_provider
from tests_e2e.test_real_app import _serve

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "questions"


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    data_dir = Path(tempfile.mkdtemp(prefix="mop-questions-"))
    provider_port, app_port = _free_port(), _free_port()
    os.environ.update(
        {
            "AGENT_BACKEND": "openrouter",
            "OPENROUTER_API_KEY": "debug-not-a-key",
            "OPENROUTER_BASE_URL": f"http://127.0.0.1:{provider_port}",
            "CONVERSATIONS_DB_PATH": str(data_dir / "conversations.db"),
            "BLOCKS_BACKUP_DIR": str(data_dir / "block-backups"),
            "MARKED_QUESTIONS": "on",
            "ALLY_CHECKINS": "on",
            # The whole day is "late", so a check-in is due.
            "ALLY_LATE_WINDOW": "00:00-23:59",
        }
    )
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        _serve(_fake_provider(), provider_port)
        _serve(create_app(), app_port)
        page = browser.new_page(viewport={"width": 1200, "height": 760})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(f"http://127.0.0.1:{app_port}/")
        page.locator("#composer-input").fill("How does await work?")
        page.locator("#composer-input").press("Enter")
        page.locator(".question-panel").wait_for(timeout=15000)
        page.locator("#checkin").wait_for()
        page.screenshot(path=str(SHOTS / "01_question_and_checkin.png"))

        page.locator("#checkin-ack").click()
        page.locator(".question-option").first.click()
        page.locator(".question-explanation").wait_for()
        page.screenshot(path=str(SHOTS / "02_wrong_answer_marked.png"))
        browser.close()

    for e in errors:
        print(f"console error: {e}")
    print(f"saved screenshots to {SHOTS}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
