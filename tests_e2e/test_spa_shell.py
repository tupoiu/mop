"""Smoke test for the SPA shell: it loads without any in-app auth step (access
control lives in the reverse proxy) and persists no auth state of its own to
localStorage, sessionStorage, or cookies.

Covers requirements 8.1, 8.2, 8.4 (Playwright shell coverage; exposed via
`poe test-e2e`).
Also covers requirement 5.9 (Enter-to-send / Shift+Enter-for-newline).
"""

from playwright.sync_api import Page, expect


def _setup(page: Page, stub_url: str) -> None:
    """Navigate to the app."""
    page.goto(f"{stub_url}/")


def test_spa_shell_stores_no_auth_state(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")

    expect(page.locator("#session-list li").first).to_be_visible()

    local_keys = page.evaluate("() => Object.keys(localStorage)")
    session_keys = page.evaluate("() => Object.keys(sessionStorage)")
    cookies = page.context.cookies()

    assert local_keys == [], f"expected localStorage empty, got {local_keys}"
    assert session_keys == [], f"expected sessionStorage empty, got {session_keys}"
    assert cookies == [], f"expected no cookies, got {cookies}"


def test_enter_submits_message(page: Page, stub_url: str) -> None:
    _setup(page, stub_url)

    # Select the stub session so the composer is active
    expect(page.locator("#session-list li").first).to_be_visible()
    page.locator("#session-list li").first.click()

    page.locator("#composer-input").fill("hello enter")
    page.locator("#composer-input").press("Enter")

    # A user bubble with the submitted text should appear
    expect(page.locator(".bubble.user").first).to_have_text("hello enter")


def test_shift_enter_inserts_newline_without_submitting(page: Page, stub_url: str) -> None:
    _setup(page, stub_url)

    composer = page.locator("#composer-input")
    composer.fill("line one")
    composer.press("Shift+Enter")

    # Textarea value should now contain a newline
    value = composer.input_value()
    assert "\n" in value, f"expected newline in textarea value, got {value!r}"

    # No user bubble should have been submitted
    assert page.locator(".bubble.user").count() == 0
