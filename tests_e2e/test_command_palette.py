"""Command palette: Ctrl+Shift+P, filtering, keyboard navigation, web toggles.

See specs/command-palette/spec.md.
"""

import json
import re

from playwright.sync_api import Page, expect


def _open(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    expect(page.locator("#model-line")).to_contain_text("claude-opus-5")
    page.keyboard.press("Control+Shift+P")
    expect(page.locator("#palette")).to_be_visible()


def test_shortcut_opens_palette_with_focus_and_escape_closes(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    expect(page.locator("#palette-input")).to_be_focused()
    expect(page.locator("#palette-list li")).to_have_count(9)

    page.keyboard.press("Escape")
    expect(page.locator("#palette")).to_be_hidden()


def test_typing_filters_commands(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.locator("#palette-input").fill("fetch")
    expect(page.locator("#palette-list li")).to_have_text(["Toggle Web Fetch (off -> on)"])

    page.locator("#palette-input").fill("zzz")
    expect(page.locator("#palette-list li")).to_have_text(["No matching commands"])


def test_arrow_and_enter_run_highlighted_command(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    expect(page.locator("#model-line")).to_contain_text("web: search")

    # Search chats -> Search in chats -> New Chat -> Toggle Web Search.
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    expect(page.locator('#palette-list li[aria-selected="true"]')).to_contain_text("Web Search")
    page.keyboard.press("Enter")

    expect(page.locator("#palette")).to_be_hidden()
    expect(page.locator("#model-line")).to_contain_text("offline")


def test_offline_toggle_round_trips_to_defaults(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.locator("#palette-input").fill("offline")
    page.keyboard.press("Enter")
    expect(page.locator("#model-line")).to_contain_text("offline")

    page.keyboard.press("Control+Shift+P")
    page.locator("#palette-input").fill("offline")
    expect(page.locator("#palette-list li")).to_have_text(["Toggle Offline (on -> off)"])
    page.keyboard.press("Enter")
    expect(page.locator("#model-line")).to_contain_text("web: search")


def test_new_chat_command_clears_conversation(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    page.locator("#session-list li").first.click()
    page.locator("#composer-input").fill("hi")
    page.locator("#composer-input").press("Enter")
    expect(page.locator(".bubble.user")).to_have_count(1)

    page.keyboard.press("Control+Shift+P")
    page.locator("#palette-input").fill("new chat")
    page.keyboard.press("Enter")
    expect(page.locator(".bubble")).to_have_count(0)
    expect(page.locator("#composer-input")).to_be_focused()


def test_web_flags_are_sent_with_the_turn(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.locator("#palette-input").fill("web fetch")
    page.keyboard.press("Enter")
    expect(page.locator("#model-line")).to_contain_text("web: search+fetch")

    page.locator("#session-list li").first.click()
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/messages")) as req:
        page.locator("#composer-input").fill("hello")
        page.locator("#composer-input").press("Enter")

    body = json.loads(req.value.post_data or "{}")
    assert body == {"content": "hello", "web_search": True, "web_fetch": True}


def test_slash_hint_enters_chat_search_and_opens_chat(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.keyboard.press("Enter")  # First row is "/ Search chats…".
    expect(page.locator("#palette-input")).to_have_value("/")
    expect(page.locator("#palette-list .palette-label")).to_have_text(
        ["stub-ses", "Stored history", "Slow reply"]
    )
    # Stub date is 2026-01-01 UTC; local time may make it 31 Dec 2025.
    expect(page.locator("#palette-list .palette-meta").first).to_have_text(
        re.compile(r"^\d+ \w{3}")
    )

    page.keyboard.press("Enter")
    expect(page.locator("#palette")).to_be_hidden()
    expect(page.locator("#session-list li.active")).to_have_count(1)
    expect(page.locator("#composer-input")).to_be_focused()
