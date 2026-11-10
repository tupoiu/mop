"""Voice mode, with the browser's speech APIs replaced by fakes.

Headless Chromium has no microphone and no voices. The fakes let the wiring be
tested: what is sent, what is spoken, and when the microphone reopens.
"""

from playwright.sync_api import Page, expect

# The fake recogniser "hears" the next queued phrase shortly after start().
_FAKE_SPEECH = """
window.__heard = [];
window.__spoken = [];
window.__micStarts = 0;
class FakeRecognition {
  start() {
    window.__micStarts += 1;
    const phrase = window.__heard.shift();
    setTimeout(() => {
      if (phrase !== undefined) {
        const result = [{ transcript: phrase }];
        result.isFinal = true;
        this.onresult({ results: [result] });
      }
      // No phrase queued: the recogniser stays open, as a silent room would leave it.
      if (phrase !== undefined) this.onend();
    }, 20);
  }
  abort() { this.onend(); }
}
window.SpeechRecognition = window.webkitSpeechRecognition = FakeRecognition;
window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
Object.defineProperty(window, "speechSynthesis", { value: {
  speak(u) { window.__spoken.push(u.text); setTimeout(() => u.onend(), 10); },
  cancel() {},
}});
"""


def _open(page: Page, stub_url: str) -> None:
    page.add_init_script(_FAKE_SPEECH)
    page.goto(f"{stub_url}/")
    page.locator("#session-list li").first.click()


def test_spoken_message_is_sent_and_the_reply_is_spoken(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.evaluate("() => window.__heard.push('what is the tide doing')")

    voice = page.locator("#voice-toggle")
    expect(voice).to_have_attribute("aria-pressed", "false")
    voice.click()

    expect(page.locator(".bubble.user")).to_have_text(["what is the tide doing"])
    expect(page.locator(".bubble.assistant")).to_have_text(["Hello", "world"])
    # The stub replies "Hello " then, after a tool call, "world".
    page.wait_for_function("() => window.__spoken.length > 0")
    assert page.evaluate("() => window.__spoken.join(' ')") == "Hello world"

    # After speaking, the microphone opens again and waits.
    page.wait_for_function("() => window.__micStarts === 2")
    expect(voice).to_have_attribute("data-state", "listening")
    expect(page.locator(".bubble.user")).to_have_count(1)


def test_escape_leaves_voice_mode(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    voice = page.locator("#voice-toggle")
    voice.click()
    expect(voice).to_have_attribute("data-state", "listening")

    page.keyboard.press("Escape")
    expect(voice).to_have_attribute("aria-pressed", "false")
    expect(voice).to_have_text("voice")


def test_voice_button_is_hidden_without_speech_recognition(page: Page, stub_url: str) -> None:
    page.add_init_script(
        "delete window.webkitSpeechRecognition; delete window.SpeechRecognition;"
    )
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()
    expect(page.locator("#voice-toggle")).to_be_hidden()


def test_only_the_quick_answer_is_spoken(page: Page, stub_url: str) -> None:
    """Sentence splitting and the three-sentence limit, on the module's own functions."""
    page.goto(f"{stub_url}/")
    result = page.evaluate(
        """async () => {
            const voice = await import("./voice.js");
            const text = voice.speakable(
                "**Pi** is about 3.14. See [the docs](https://example.com/a.b).\\n\\n" +
                "```js\\nlet x = 1.5;\\n```\\n- First point! And a tail"
            );
            return voice.leadingSentences(text);
        }"""
    )
    assert result["sentences"] == [
        "Pi is about 3.14.",
        "See the docs.",
        "First point!",
    ]
