"""Per-chat model choice from the palette, on the real app."""

from collections.abc import Iterator

import pytest
from playwright.sync_api import Page, expect

from tests_e2e.test_real_app import real_app

DEFAULT = "anthropic/claude-sonnet-4.5"


@pytest.fixture(scope="module")
def app_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with real_app(
        tmp_path_factory.mktemp("mop-model"),
        ALLY_CHECKINS="off",
        MODEL_CHOICES="acme/strong-model,acme/quick-model",
    ) as url:
        yield url


def _open_model_picker(page: Page) -> None:
    page.locator("#open-palette").click()
    page.locator("#palette-input").fill("set model")
    page.keyboard.press("Enter")


def test_chat_model_is_set_from_the_shortlist_and_kept(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/")
    line = page.locator("#model-line")
    page.locator("#new-chat").click()
    expect(line).to_contain_text(DEFAULT)

    _open_model_picker(page)
    page.locator("#palette-input").fill("strong")
    expect(page.locator("#palette-list .palette-label")).to_have_text(
        ["Use “strong” for this chat", "acme/strong-model"]
    )
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(line).to_contain_text("openrouter · acme/strong-model")

    # The choice belongs to the chat: it survives a reload, and a new chat has the default.
    page.reload()
    expect(line).to_contain_text("acme/strong-model")
    page.locator("#new-chat").click()
    expect(line).to_contain_text(DEFAULT)


def test_any_model_id_can_be_typed_and_the_default_restored(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/")
    line = page.locator("#model-line")
    page.locator("#new-chat").click()

    _open_model_picker(page)
    page.locator("#palette-input").fill("vendor/some-model:free")
    page.keyboard.press("Enter")
    expect(line).to_contain_text("vendor/some-model:free")

    # The picker opens on the current id. The only other row is the way back.
    _open_model_picker(page)
    expect(page.locator("#palette-input")).to_have_value("vendor/some-model:free")
    expect(page.locator("#palette-list .palette-label")).to_have_text(
        [f"Use the default ({DEFAULT})"]
    )
    page.keyboard.press("Enter")
    expect(line).to_contain_text(DEFAULT)
    expect(line).not_to_contain_text("vendor/some-model")


def test_a_malformed_model_id_is_refused_with_a_notice(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/")
    page.locator("#new-chat").click()
    _open_model_picker(page)
    page.locator("#palette-input").fill("not a model id")
    page.keyboard.press("Enter")

    expect(page.locator(".notice.error")).to_contain_text("Could not set the model")
    expect(page.locator("#model-line")).to_contain_text(DEFAULT)
