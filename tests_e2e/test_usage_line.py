"""The statusline shows the last turn's token use (specs/model-statusline/spec.md)."""

from playwright.sync_api import Page, expect

_SUMMARIES = """async () => {
    const { usageSummary } = await import("./ally.js");
    return [
        usageSummary({ prompt_tokens: 3210, completion_tokens: 410, cost: 0.00042 }),
        usageSummary({ input_tokens: 12, cache_read_input_tokens: 9000, output_tokens: 87 }),
        usageSummary({ total_tokens: 42 }),
        usageSummary(null),
    ];
}"""


def test_usage_summary_reads_both_backends_shapes(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    assert page.evaluate(_SUMMARIES) == [
        "3.2k in / 410 out $0.0004",
        "9.0k in / 87 out",
        "",
        "",
    ]


def test_usage_shows_after_a_turn_and_clears_on_chat_switch(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    line = page.locator("#model-line")
    page.locator("#session-list li").first.click()
    expect(line).not_to_contain_text(" in / ")

    # Give the turn's done event real numbers. The stub sends an empty usage.
    def with_usage(route) -> None:  # type: ignore[no-untyped-def]
        response = route.fetch()
        body = response.text().replace(
            '"usage": {}', '"usage": {"prompt_tokens": 1500, "completion_tokens": 20}'
        )
        route.fulfill(response=response, body=body)

    page.route("**/api/sessions/*/messages", with_usage)
    page.locator("#composer-input").fill("say hi")
    page.locator("#composer-input").press("Enter")
    expect(line).to_contain_text("1.5k in / 20 out")

    page.keyboard.press("Alt+ArrowDown")
    expect(line).not_to_contain_text(" in / ")
