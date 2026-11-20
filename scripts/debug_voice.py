#!/usr/bin/env python3
"""Headless screenshots of a voice call at phone, tall-phone and desktop sizes.

Runs against the tests_e2e stub backend, which plays a scripted call. The browser's
speech APIs are replaced by the fakes of tests_e2e/test_voice.py. Run it in the
browser container: scripts/in-browser-container.sh python scripts/debug_voice.py
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests_e2e.conftest import _build_stub_app
from tests_e2e.test_voice import _FAKE_SPEECH

SHOTS = Path(__file__).resolve().parent.parent / "screenshots" / "voice"
SIZES = {
    "phone": {"width": 390, "height": 844},
    "small_phone": {"width": 360, "height": 640},
    "desktop": {"width": 1280, "height": 800},
}


def _serve() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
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


def _overflow(page: Page) -> int:
    """How far the page is wider than the screen. More than 0 means sideways scroll."""
    return int(page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth"))


def _call(page: Page, url: str, name: str) -> list[str]:
    failures: list[str] = []

    def shot(step: str) -> None:
        page.screenshot(path=str(SHOTS / f"{name}_{step}.png"))
        if _overflow(page) > 0:
            failures.append(f"{name} {step}: the page is {_overflow(page)}px wider than the screen")

    page.add_init_script(_FAKE_SPEECH)
    page.goto(f"{url}/")
    page.wait_for_selector("#session-list li", state="attached")
    page.evaluate("() => { window.__holdSpeech = true; }")
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__micOpen")
    shot("01_listening")

    # The user asks. Roylance answers at once: the speech is held so it can be seen.
    page.evaluate(
        """() => {
            const result = [{ transcript: "what is the tide doing" }];
            result.isFinal = true;
            window.__mic.onresult({ results: [result] });
            window.__micOpen = false;
            window.__mic.onend();
        }"""
    )
    page.wait_for_function("() => window.__spoken.length === 1")
    shot("02_roylance_speaking")

    # The chat's own turn arrives, then the spoken summary.
    page.evaluate("() => window.__releaseSpeech()")
    page.wait_for_function("() => window.__spoken.length === 2")
    page.locator(".bubble.assistant").nth(1).wait_for()
    shot("03_summary_speaking")

    page.locator(".voice-log summary").click()
    shot("04_call_log_open")

    page.evaluate("() => window.__releaseSpeech()")
    page.locator("#voice-toggle").click()
    page.locator("#voice-panel").wait_for(state="hidden")
    shot("05_after_hang_up")
    return failures


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    url = _serve()
    failures: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, viewport in SIZES.items():
            page = browser.new_page(viewport=viewport)  # type: ignore[arg-type]
            errors: list[str] = []
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            failures += _call(page, url, name)
            failures += [f"{name}: page error: {e}" for e in errors]
            page.close()
        browser.close()
    for failure in failures:
        print(f"FAIL {failure}")
    print(f"screenshots in {SHOTS}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
