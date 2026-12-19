"""Screenshot tests for the stylesheets.

Each screen is the real index.html with sample content put in place.
The app's own script is not run, so the content stays the same on every run.
A screenshot must match its baseline byte for byte.

Set UPDATE_VISUAL_BASELINES=1 to write new baselines.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route

BASELINES = Path(__file__).parent / "visual_baselines"
# Failing screenshots go here, outside git.
ACTUALS = Path(__file__).parent.parent / "visual-diffs"

STAGE_JS = (Path(__file__).parent / "visual_stage.js").read_text()

DESKTOP = (1100, 640)
PHONE = (390, 760)


@dataclass(frozen=True)
class Screen:
    name: str
    size: tuple[int, int] = DESKTOP
    conversation: str = "chat"
    no_active: bool = False
    text: dict[str, str] = field(default_factory=dict)
    warning: bool = False
    palette: bool = False
    checkin: bool = False
    voice: str = ""
    drawer: bool = False
    stop: bool = False
    scroll_end: bool = False


SCREENS = [
    Screen("chat"),
    Screen("chat-end", scroll_end=True),
    Screen(
        "empty-chat",
        conversation="empty",
        no_active=True,
        text={"ally-topic": "", "ally-class": "", "ally-length": "0/0W (A/U), 0M"},
    ),
    Screen("palette", palette=True),
    Screen("checkin-warning", warning=True, checkin=True, text={"ally-time": "01:12"}),
    Screen("voice-speaking", voice="speaking"),
    Screen("voice-listening", voice="listening"),
    Screen("voice-hearing", voice="hearing"),
    Screen("blocks-streaming", conversation="blocks", stop=True, scroll_end=True),
    Screen("phone-chat", size=PHONE),
    Screen("phone-chat-end", size=PHONE, scroll_end=True),
    Screen("phone-drawer", size=PHONE, drawer=True),
    Screen("phone-voice", size=PHONE, voice="speaking"),
    Screen("phone-palette", size=PHONE, palette=True),
]


def _no_app_script(route: Route) -> None:
    route.fulfill(body="", content_type="text/javascript")


@pytest.mark.parametrize("screen", SCREENS, ids=[s.name for s in SCREENS])
def test_screen_matches_baseline(page: Page, stub_url: str, screen: Screen) -> None:
    width, height = screen.size
    page.set_viewport_size({"width": width, "height": height})
    page.route("**/app.js", _no_app_script)
    page.goto(f"{stub_url}/")
    page.evaluate(
        STAGE_JS,
        {
            "conversation": screen.conversation,
            "noActive": screen.no_active,
            "text": screen.text,
            "warning": screen.warning,
            "palette": screen.palette,
            "checkin": screen.checkin,
            "voice": screen.voice,
            "drawer": screen.drawer,
            "stop": screen.stop,
            "scrollEnd": screen.scroll_end,
        },
    )
    shot = page.screenshot(animations="disabled", caret="hide")

    baseline = BASELINES / f"{screen.name}.png"
    if os.environ.get("UPDATE_VISUAL_BASELINES") == "1":
        BASELINES.mkdir(exist_ok=True)
        baseline.write_bytes(shot)
        return
    assert baseline.is_file(), f"no baseline for {screen.name}: run with UPDATE_VISUAL_BASELINES=1"
    if shot != baseline.read_bytes():
        ACTUALS.mkdir(exist_ok=True)
        actual = ACTUALS / f"{screen.name}.png"
        actual.write_bytes(shot)
        pytest.fail(f"{screen.name} differs from its baseline. This run's screenshot: {actual}")
