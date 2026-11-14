"""Ally check-ins in the browser, on the real app. See specs/ally-checkins/spec.md.

The late window is set to the whole day, so the `place` check-in is always due.
"""

from collections.abc import Iterator

import pytest
from playwright.sync_api import Page, expect

from tests_e2e.test_real_app import real_app

PLACE = "Are you in the right place?"


@pytest.fixture(scope="module")
def checkin_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with real_app(
        tmp_path_factory.mktemp("mop-checkins"),
        ALLY_CHECKINS="on",
        ALLY_LATE_WINDOW="00:00-23:59",
    ) as url:
        yield url


def test_checkin_holds_send_until_acknowledged(page: Page, checkin_url: str) -> None:
    page.goto(f"{checkin_url}/")
    composer = page.locator("#composer-input")
    send = page.locator("#composer-send")
    strip = page.locator("#checkin")
    expect(strip).to_be_hidden()

    composer.fill("When is high water?")
    composer.press("Enter")
    expect(page.locator(".bubble.assistant li")).to_have_count(2)

    # The reply has ended. The question appears and Send is held.
    expect(strip).to_be_visible()
    expect(page.locator("#checkin-question")).to_have_text(PLACE)
    expect(send).to_be_disabled()
    composer.fill("and low water?")
    composer.press("Enter")
    expect(page.locator(".bubble.user")).to_have_count(1)
    expect(composer).to_have_value("and low water?")

    page.locator("#checkin-ack").click()
    expect(strip).to_be_hidden()
    expect(send).to_be_enabled()
    expect(composer).to_be_focused()

    # The held message is still there to send. The same question does not return.
    composer.press("Enter")
    expect(page.locator(".bubble.user")).to_have_count(2)
    expect(page.locator(".bubble.assistant li")).to_have_count(4)
    expect(send).to_have_text("Send")
    page.wait_for_timeout(300)
    assert page.locator("#checkin-question").text_content() != PLACE or strip.is_hidden()


def test_acknowledgement_survives_a_reload_and_other_chats(page: Page, checkin_url: str) -> None:
    """Runs after the test above: `place` was acknowledged for today on the server."""
    page.goto(f"{checkin_url}/")
    page.locator("#new-chat").click()
    page.locator("#composer-input").fill("When is high water?")
    page.locator("#composer-input").press("Enter")
    expect(page.locator(".bubble.assistant li")).to_have_count(2)
    expect(page.locator("#composer-send")).to_have_text("Send")
    page.wait_for_timeout(300)

    shown = page.locator("#checkin-question").text_content()
    assert shown != PLACE or page.locator("#checkin").is_hidden()


def test_mute_frees_send_and_hides_the_question(
    page: Page, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A fresh app: the tests above have acknowledged `place` on the shared one."""
    with real_app(
        tmp_path_factory.mktemp("mop-checkin-mute"),
        ALLY_CHECKINS="on",
        ALLY_LATE_WINDOW="00:00-23:59",
    ) as url:
        page.goto(f"{url}/")
        composer = page.locator("#composer-input")
        composer.fill("When is high water?")
        composer.press("Enter")
        expect(page.locator(".bubble.assistant li")).to_have_count(2)
        expect(page.locator("#checkin-question")).to_have_text(PLACE)
        expect(page.locator("#checkin-mute")).to_be_visible()

        page.locator("#checkin-mute").click()
        expect(page.locator("#checkin")).to_be_hidden()
        expect(page.locator("#composer-send")).to_be_enabled()
        expect(composer).to_be_focused()

        # Inside the five minutes the question stays away after the next reply.
        composer.fill("and low water?")
        composer.press("Enter")
        expect(page.locator(".bubble.assistant li")).to_have_count(4)
        expect(page.locator("#composer-send")).to_have_text("Send")
        page.wait_for_timeout(300)
        shown = page.locator("#checkin-question").text_content()
        assert shown != PLACE or page.locator("#checkin").is_hidden()
