"""The page after the Authelia login ends.

`_log_out` makes the stub answer as Caddy and Authelia do with no session cookie. A
request with `X-Requested-With: XMLHttpRequest` gets 401. Any other request is
redirected to the login page on another origin, which `fetch` cannot follow. A page
load gets the login page.
"""

from playwright.sync_api import Page, Route, expect

LOGGED_OUT = "Logged out. Reload the page to log in again."
LOGIN_PAGE = "<!doctype html><title>Login</title><h1>Authelia login</h1>"


def _gate(route: Route) -> None:
    if route.request.headers.get("x-requested-with") == "XMLHttpRequest":
        route.fulfill(status=401)
    else:
        route.fulfill(status=302, headers={"Location": "http://localhost:1/login"})


def _log_out(page: Page, stub_url: str) -> None:
    page.route("**/api/**", _gate)
    page.route(
        f"{stub_url}/", lambda route: route.fulfill(body=LOGIN_PAGE, content_type="text/html")
    )


def _open(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    page.locator("#session-list li").first.click()
    expect(page.locator("#composer-input")).to_be_enabled()
    # Opening a chat starts background requests. One that lands after the log-out
    # would reload the page, which is right while idle but not what these tests check.
    page.wait_for_load_state("networkidle")


def test_a_request_while_idle_reloads_to_the_login_page(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()
    _log_out(page, stub_url)

    page.locator("#session-list li").first.click()

    expect(page.locator("h1")).to_have_text("Authelia login")


def test_a_turn_says_logged_out_and_stays(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    _log_out(page, stub_url)

    page.locator("#composer-input").fill("hello")
    # The chat list is refreshed after the turn. That refresh must not reload the page.
    with page.expect_response("**/api/sessions"):
        page.locator("#composer-input").press("Enter")

    expect(page.locator(".notice.error")).to_have_text(LOGGED_OUT)
    expect(page.get_by_text("hello", exact=True)).to_be_visible()


def test_a_call_says_logged_out_and_stays(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    _log_out(page, stub_url)

    page.locator("#voice-toggle").click()

    expect(page.locator(".notice.error")).to_have_text(LOGGED_OUT)
    expect(page.locator("#voice-toggle")).to_have_text("voice")
