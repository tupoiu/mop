"""Chat-switch keybinds and random words."""

import re

from playwright.sync_api import Page, expect

_WORDS_LINE = re.compile(r"^Random words: \w+$")


def test_alt_arrows_step_through_chats(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    active = page.locator("#session-list li.active")
    expect(page.locator("#session-list li")).to_have_count(3)

    page.keyboard.press("Alt+ArrowDown")
    expect(active).to_have_text("stub-ses")
    page.keyboard.press("Alt+ArrowDown")
    expect(active).to_have_text("Stored history")
    expect(page.locator(".bubble.user")).to_have_text(["look it up"])

    page.keyboard.press("Alt+ArrowUp")
    expect(active).to_have_text("stub-ses")
    # The top of the list is a stop, not a wrap.
    page.keyboard.press("Alt+ArrowUp")
    expect(active).to_have_text("stub-ses")


def test_random_words_button_adds_one_word_per_press(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    composer = page.locator("#composer-input")
    composer.fill("Name my boat.")

    page.locator("#random-words").click()

    typed, blank, words = composer.input_value().split("\n")
    assert (typed, blank) == ("Name my boat.", "")
    assert _WORDS_LINE.match(words), words
    expect(composer).to_be_focused()

    page.locator("#random-words").click()
    page.locator("#random-words").click()

    typed, blank, more = composer.input_value().split("\n")
    assert (typed, blank) == ("Name my boat.", "")
    assert re.match(r"^Random words: (\w+, ){2}\w+$", more), more
    assert more.startswith(f"{words}, ")
    assert len(set(more.removeprefix("Random words: ").split(", "))) == 3


def test_random_words_palette_command(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()
    page.keyboard.press("Control+Shift+P")
    page.locator("#palette-input").fill("random")
    page.keyboard.press("Enter")

    assert _WORDS_LINE.match(page.locator("#composer-input").input_value())
