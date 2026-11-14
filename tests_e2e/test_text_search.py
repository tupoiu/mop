"""Palette "//" mode: search inside message text, open the chat at the hit.

See specs/command-palette/spec.md.
"""

import re

from playwright.sync_api import Page, expect

from tests_e2e.conftest import HISTORY_SESSION_ID


def _open(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    expect(page.locator("#model-line")).to_contain_text("claude-opus-5")
    page.keyboard.press("Control+Shift+P")
    expect(page.locator("#palette")).to_be_visible()


def test_hits_show_snippet_with_highlighted_match_and_chat(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.locator("#palette-input").fill("//checking")

    label = page.locator("#palette-list .palette-label")
    expect(label).to_have_text(["🔍 Checking."])
    # The emoji is two UTF-16 units. The range must still land on the word.
    expect(label.locator(".match-exact")).to_have_text("Checking")
    meta = page.locator("#palette-list .palette-meta")
    expect(meta.locator(".palette-chat")).to_have_text("Stored history")
    # Stub date is 2025-12-01 UTC; local time may make it 30 Nov 2025.
    expect(meta).to_have_text(re.compile(r"^Stored history · \d+ \w{3} 2025$"))


def test_short_query_shows_hint_and_misses_say_so(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    rows = page.locator("#palette-list li")
    for value in ["//", "//c", "//  c  "]:
        page.locator("#palette-input").fill(value)
        expect(rows).to_have_text(["Type at least 2 characters"])

    page.locator("#palette-input").fill("//zzzz")
    expect(rows).to_have_text(["No matching messages"])


def test_failed_request_shows_a_row(page: Page, stub_url: str) -> None:
    page.route("**/api/search?*", lambda route: route.fulfill(status=500))
    _open(page, stub_url)
    page.locator("#palette-input").fill("//checking")
    expect(page.locator("#palette-list li")).to_have_text(["Search failed"])


def test_command_enters_text_mode_and_stays_open(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.keyboard.press("ArrowDown")
    expect(page.locator('#palette-list li[aria-selected="true"]')).to_have_text(
        "// Search in chats…"
    )
    page.keyboard.press("Enter")

    expect(page.locator("#palette")).to_be_visible()
    expect(page.locator("#palette-input")).to_have_value("//")
    expect(page.locator("#palette-list li")).to_have_text(["Type at least 2 characters"])

    page.locator("#palette-input").press_sequentially("it up")
    expect(page.locator("#palette-list .palette-label")).to_have_text(["look it up"])


def test_enter_opens_chat_and_reveals_the_hit(page: Page, stub_url: str) -> None:
    # Short enough that the stored chat overflows, so the first row starts out of view.
    page.set_viewport_size({"width": 1000, "height": 360})
    _open(page, stub_url)
    page.locator("#palette-input").fill("//in")

    # Newest first: the Markdown reply ("link") then "Checking".
    expect(page.locator("#palette-list li")).to_have_count(2)
    page.keyboard.press("ArrowDown")
    expect(page.locator('#palette-list li[aria-selected="true"]')).to_contain_text("Checking")
    page.keyboard.press("Enter")

    expect(page.locator("#palette")).to_be_hidden()
    assert page.evaluate("() => location.hash") == f"#{HISTORY_SESSION_ID}"
    target = page.locator('#conversation [data-ord="2"]')
    expect(target).to_have_class(re.compile(r"\bsearch-hit\b"))
    expect(target).to_be_in_viewport()
    expect(page.locator("#composer-input")).to_be_focused()
    # The flash is brief.
    expect(target).not_to_have_class(re.compile(r"\bsearch-hit\b"), timeout=5000)


def test_click_opens_a_hit_scrolled_off_the_top(page: Page, stub_url: str) -> None:
    page.set_viewport_size({"width": 1000, "height": 360})
    _open(page, stub_url)
    page.locator("#palette-input").fill("//look it")
    page.locator("#palette-list li", has_text="look it up").click()

    conv = page.locator("#conversation")
    target = conv.locator('[data-ord="1"]')
    expect(target).to_have_class(re.compile(r"\bsearch-hit\b"))
    expect(target).to_be_in_viewport()
    # History scrolls to the bottom first. Row 1 is only in view if we scrolled back.
    assert conv.evaluate("el => el.scrollHeight > el.clientHeight + 50")
    expect(page.locator("#session-list li.active")).to_have_text("Stored history")


def test_history_rows_carry_their_ord(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    page.locator("#session-list li", has_text="Stored history").click()
    expect(page.locator(".bubble.user")).to_have_text(["look it up"])
    ords = page.locator("#conversation").evaluate(
        "el => [...el.children].map(c => c.dataset.ord)"
    )
    assert ords == ["1", "2", "3", "4", "5", "6"]
