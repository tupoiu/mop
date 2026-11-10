"""SSE consumer end-to-end tests.

Drives the SPA against the stub backend that emits a recorded SSE sequence and
verifies that the frontend renders correctly: text deltas accumulate in an
assistant bubble, tool events render as collapsible <details> blocks, text after
a tool call starts a new bubble below it, and no further content appears after
the `done` event.

Covers requirements 8.3, 8.4.
"""

from playwright.sync_api import Page, expect


def test_sse_consumer_renders_assistant_bubble_and_tool_blocks(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")

    # Sidebar should list the stub session after load
    sidebar_entry = page.locator("#session-list li").first
    expect(sidebar_entry).to_be_visible()

    # Select the session so the composer is active
    sidebar_entry.click()

    # Submit a user message
    page.locator("#composer-input").fill("say hi")
    page.locator("#composer button[type=submit]").click()

    conv = page.locator("#conversation")

    # Text before the tool call and text after it are separate bubbles.
    expect(conv.locator(".bubble.assistant")).to_have_text(["Hello", "world"], timeout=5000)

    # tool_call and tool_result render as <details class="tool-block">
    tool_details = conv.locator("details.tool-block")
    expect(tool_details).to_have_count(2)

    # The pane reads top to bottom in the order the events arrived.
    order = conv.evaluate("el => [...el.children].map(c => c.className)")
    assert order == [
        "bubble user",
        "bubble assistant",
        "tool-block",
        "tool-block",
        "bubble assistant",
    ]

    # First block is the tool call — summary names the tool
    expect(tool_details.first.locator("summary")).to_have_text("Tool: echo")

    # After done, no additional content is appended
    bubble_count = conv.locator(".bubble").count()
    page.wait_for_timeout(300)
    assert conv.locator(".bubble").count() == bubble_count, (
        "content continued to be appended after the done event"
    )
