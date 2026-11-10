"""The conversation pane: stored history, Markdown, Stop, and the chat hash."""

from playwright.sync_api import Page, Route, expect

from tests_e2e.conftest import HISTORY_SESSION_ID


def _open_history(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    page.locator("#session-list li", has_text="Stored history").click()
    expect(page.locator(".bubble.user")).to_have_text(["look it up"])


def test_history_renders_every_row_kind_in_order(page: Page, stub_url: str) -> None:
    _open_history(page, stub_url)
    conv = page.locator("#conversation")

    order = conv.evaluate("el => [...el.children].map(c => c.className)")
    assert order == [
        "bubble user",
        "bubble assistant",
        "tool-block",
        "tool-block",
        "bubble assistant",
        "notice error",
    ]
    # A tool_result row has role "user". It must not become a user bubble.
    expect(conv.locator(".bubble.user")).to_have_count(1)
    expect(conv.locator("details.tool-block summary")).to_have_text(["Tool: echo", "Result"])
    expect(conv.locator(".notice.error")).to_have_text("Error: model overloaded")


def test_assistant_markdown_is_rendered_and_sanitised(page: Page, stub_url: str) -> None:
    _open_history(page, stub_url)
    bubble = page.locator(".bubble.assistant").nth(1)

    expect(bubble.locator("strong")).to_have_text("bold")
    expect(bubble.locator("li")).to_have_text(["one", "two"])
    expect(bubble.locator("pre code")).to_have_text("print('hi')")

    link = bubble.locator("a").first
    expect(link).to_have_attribute("href", "https://example.com")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")

    # Neither probe in the fixture may run or survive as markup.
    assert page.evaluate("() => window.__xss") is None
    assert bubble.locator("script").count() == 0
    assert bubble.locator("[onerror]").count() == 0


def test_model_output_cannot_load_remote_media(page: Page, stub_url: str) -> None:
    requested: list[str] = []
    page.on("request", lambda r: requested.append(r.url))
    _open_history(page, stub_url)
    bubble = page.locator(".bubble.assistant").nth(1)

    # A Markdown image is shown as a link the user may choose to follow.
    expect(bubble.locator("a", has_text="chart")).to_have_attribute(
        "href", "https://example.com/leak.png?q=secret"
    )
    assert bubble.locator("img").count() == 0
    assert not [u for u in requested if not u.startswith(stub_url)], requested


def test_user_text_is_never_parsed_as_markup(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    page.locator("#session-list li").first.click()
    page.locator("#composer-input").fill("<b>not bold</b> **stars**")
    page.locator("#composer-input").press("Enter")

    user = page.locator(".bubble.user")
    expect(user).to_have_text("<b>not bold</b> **stars**")
    assert user.locator("b, strong").count() == 0


def test_stop_ends_a_running_turn(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    page.locator("#session-list li", has_text="Slow reply").click()
    page.locator("#composer-input").fill("take your time")
    page.locator("#composer-input").press("Enter")

    send = page.locator("#composer-send")
    expect(send).to_have_text("Stop")
    expect(page.locator(".bubble.assistant")).to_have_text(["Hello"])

    send.click()
    expect(page.locator(".notice")).to_have_text("Stopped.")
    expect(send).to_have_text("Send")


def test_open_chat_survives_a_reload(page: Page, stub_url: str) -> None:
    _open_history(page, stub_url)
    assert page.evaluate("() => location.hash") == f"#{HISTORY_SESSION_ID}"

    page.reload()
    expect(page.locator("#session-list li.active")).to_have_text("Stored history")
    expect(page.locator(".bubble.user")).to_have_text(["look it up"])


def test_reselecting_a_chat_mid_turn_keeps_the_full_reply(page: Page, stub_url: str) -> None:
    """A redraw during a turn drops streamed text. The turn's end must restore it."""
    page.goto(f"{stub_url}/")
    slow = page.locator("#session-list li", has_text="Slow reply")
    slow.click()
    page.locator("#composer-input").fill("take your time")
    page.locator("#composer-input").press("Enter")
    expect(page.locator(".bubble.assistant")).to_have_text(["Hello"])

    # Leave and come back: the pane is redrawn from stored rows (none in the stub).
    page.locator("#session-list li", has_text="Stored history").click()
    expect(page.locator(".bubble.user")).to_have_text(["look it up"])
    expect(page.locator("#composer-send")).to_have_text("Send")
    slow.click()
    expect(page.locator(".bubble")).to_have_count(0)
    expect(page.locator("#composer-send")).to_have_text("Stop")


def test_composer_grows_with_its_text(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    composer = page.locator("#composer-input")
    before = composer.bounding_box()
    composer.fill("one\ntwo\nthree\nfour\nfive\nsix")
    after = composer.bounding_box()
    assert before
    assert after
    assert after["height"] > before["height"] + 40


def test_changing_the_hash_opens_that_chat(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()

    page.evaluate(f"() => {{ location.hash = '{HISTORY_SESSION_ID}'; }}")
    expect(page.locator("#session-list li.active")).to_have_text("Stored history")
    expect(page.locator(".bubble.user")).to_have_text(["look it up"])


def test_deleting_a_busy_chat_explains_itself(page: Page, stub_url: str) -> None:
    """The stub has no delete route, like a server that refuses. The user must be told."""
    page.goto(f"{stub_url}/")
    page.locator("#session-list li", has_text="Stored history").click()
    page.locator("#open-palette").click()
    page.locator("#palette-input").fill("delete chat")
    page.keyboard.press("Enter")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")

    expect(page.locator(".notice.error").last).to_contain_text("Could not delete the chat")
    expect(page.locator("#session-list li", has_text="Stored history")).to_have_count(1)


def test_message_sent_while_a_chat_is_still_loading_is_kept(page: Page, stub_url: str) -> None:
    """Click a chat and send at once. The history must not be drawn over the new bubble."""
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()

    # Hold the history response until after the message is sent.
    held: list[Route] = []
    page.route("**/api/sessions/*/messages", lambda route: _hold_get(route, held))
    page.locator("#session-list li", has_text="Stored history").click()
    page.locator("#composer-input").fill("one more thing")
    page.locator("#composer-input").press("Enter")
    page.wait_for_timeout(200)
    for route in held:
        route.continue_()

    expect(page.locator(".bubble.user")).to_have_text(["look it up", "one more thing"])


def _hold_get(route: Route, held: list[Route]) -> None:
    if route.request.method == "GET":
        held.append(route)
    else:
        route.continue_()
