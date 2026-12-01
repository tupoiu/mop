"""The voice call's page side, with the browser's speech APIs replaced by fakes.

Headless Chromium has no microphone and no voices. The stub backend runs a scripted
call. The fakes let the wiring be tested: what is posted, what is spoken, and when
the microphone is open.
"""

import json
import time
import urllib.request
from collections.abc import Callable

from playwright.sync_api import Page, expect

# The fake recogniser "hears" the next queued phrase shortly after start().
# The fake voice speaks for 10 ms, or until `__releaseSpeech()` while `__holdSpeech` is set.
_FAKE_SPEECH = """
window.__heard = [];
window.__spoken = [];
window.__unlocks = [];
window.__micStarts = 0;
window.__micOpen = false;
window.__cancels = 0;
window.__holdSpeech = false;
window.__pending = null;
class FakeRecognition {
  start() {
    window.__micStarts += 1;
    window.__micOpen = true;
    window.__mic = this;
    const phrase = window.__heard.shift();
    if (phrase === undefined) return;
    // A queued {error} fails this recogniser, as Chrome does.
    if (phrase.error) {
      setTimeout(() => {
        window.__micOpen = false;
        this.onerror({ error: phrase.error });
        this.onend();
      }, 20);
      return;
    }
    // A silent room leaves the recogniser open. A phrase ends it.
    setTimeout(() => {
      const result = [{ transcript: phrase }];
      result.isFinal = true;
      this.onresult({ results: [result] });
      window.__micOpen = false;
      this.onend();
    }, 20);
  }
  abort() { window.__micOpen = false; this.onend(); }
}
window.SpeechRecognition = window.webkitSpeechRecognition = FakeRecognition;
window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
window.__releaseSpeech = () => { const u = window.__pending; window.__pending = null; u.onend(); };
Object.defineProperty(window, "speechSynthesis", { value: {
  speak(u) {
    // An empty utterance only unlocks speech. iOS Safari needs one inside a tap.
    if (u.text === "") {
      window.__unlocks.push(navigator.userActivation.isActive);
      return;
    }
    window.__spoken.push({ text: u.text, micOpen: window.__micOpen });
    window.__pending = u;
    if (window.__holdSpeech) u.onboundary({ charIndex: 6 });
    else setTimeout(window.__releaseSpeech, 10);
  },
  cancel() { window.__cancels += 1; window.__pending = null; },
}});
"""


def _open(page: Page, stub_url: str) -> None:
    page.add_init_script(_FAKE_SPEECH)
    page.goto(f"{stub_url}/")
    page.locator("#session-list li").first.click()


def _inputs(stub_url: str) -> list[dict[str, object]]:
    with urllib.request.urlopen(f"{stub_url}/api/test/voice-inputs") as response:
        return list(json.loads(response.read()))


def _wait_equal(read: Callable[[], object], want: object) -> None:
    """Poll until the server has what the page posted."""
    deadline = time.monotonic() + 5.0
    while read() != want and time.monotonic() < deadline:
        time.sleep(0.05)
    assert read() == want


def _types(stub_url: str) -> list[object]:
    return [body["type"] for body in _inputs(stub_url)]


def test_a_spoken_question_is_answered_aloud_and_on_screen(page: Page, stub_url: str) -> None:
    # On speakers: the microphone is closed while Roylance speaks.
    page.add_init_script("localStorage.setItem('mop-voice-duplex', 'off')")
    _open(page, stub_url)
    page.evaluate("() => window.__heard.push('what is the tide doing')")

    voice = page.locator("#voice-toggle")
    expect(voice).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#voice-panel")).to_be_hidden()
    voice.click()
    expect(voice).to_have_text("end call")
    expect(page.locator("#voice-panel")).to_be_visible()

    # Roylance speaks twice: at once, then when the chat's reply is in.
    page.wait_for_function("() => window.__spoken.length === 2")
    spoken = page.evaluate("() => window.__spoken")
    # Markdown marks are not read aloud. The microphone is closed during speech.
    assert [s["text"] for s in spoken] == ["Let me look.", "Hello world. The rest is on screen."]
    assert [s["micOpen"] for s in spoken] == [False, False]

    # The chat's own turn is drawn like a typed message.
    expect(page.locator(".bubble.user")).to_have_text(["what is the tide doing"])
    expect(page.locator(".bubble.assistant")).to_have_text(["Hello", "world"])

    # What the page heard and said reaches the server, in order.
    page.wait_for_function("() => window.__micOpen")
    assert _inputs(stub_url) == [
        {"type": "speech_start", "text": None, "snippet": None},
        {"type": "utterance", "text": "what is the tide doing", "snippet": None},
        {"type": "spoken", "text": None, "snippet": "S1"},
        {"type": "spoken", "text": None, "snippet": "S2"},
    ]

    # The panel shows the call: state, caption, the agents still on it, the log.
    expect(page.locator("#voice-state")).to_have_text("listening")
    expect(page.locator("#voice-caption")).to_have_text("Hello world. The rest is on screen.")
    expect(page.locator("#voice-latency")).to_have_text("first word 0.4 s")
    expect(page.locator("#voice-agents li")).to_have_text(["Roylance", "TA1(F)", "Chat", "Summary"])
    expect(page.locator("#voice-log-list li")).to_have_count(7)


def test_escape_hangs_up(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    voice = page.locator("#voice-toggle")
    voice.click()
    expect(page.locator("#voice-state")).to_have_text("listening")

    page.keyboard.press("Escape")
    expect(voice).to_have_attribute("aria-pressed", "false")
    expect(voice).to_have_text("voice")
    expect(page.locator("#voice-panel")).to_be_hidden()
    page.wait_for_function("() => !window.__micOpen")
    _wait_equal(lambda: _types(stub_url), ["hangup"])
    assert _inputs(stub_url)[0]["text"] == "The user pressed Escape."


def test_a_checkin_ends_the_call_only_if_unanswered_for_two_minutes(
    page: Page, stub_url: str
) -> None:
    page.clock.install()
    _open(page, stub_url)
    voice = page.locator("#voice-toggle")
    panel = page.locator("#voice-panel")

    # Answered in time: the call goes on.
    voice.click()
    expect(page.locator("#voice-state")).to_have_text("listening")
    page.evaluate("() => document.dispatchEvent(new CustomEvent('mop:checkin-open'))")
    page.clock.run_for("01:00")
    expect(panel).to_be_visible()
    page.evaluate("() => document.dispatchEvent(new CustomEvent('mop:checkin-close'))")
    page.clock.run_for("02:00")
    expect(panel).to_be_visible()

    # Unanswered: after 2 minutes the call ends with an error.
    page.evaluate("() => document.dispatchEvent(new CustomEvent('mop:checkin-open'))")
    page.clock.run_for("01:59")
    expect(panel).to_be_visible()
    page.clock.run_for("00:02")
    expect(panel).to_be_hidden()
    expect(page.locator(".notice.error").last).to_have_text(
        "Voice call ended: the check-in was not answered in 2 minutes."
    )


def test_space_cuts_roylance_off_and_opens_the_microphone(page: Page, stub_url: str) -> None:
    page.add_init_script("localStorage.setItem('mop-voice-duplex', 'off')")
    _open(page, stub_url)
    page.evaluate(
        "() => { window.__heard.push('what is the tide doing'); window.__holdSpeech = true; }"
    )
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__spoken.length === 1")
    expect(page.locator("#voice-state")).to_have_text("Roylance is speaking")
    assert page.evaluate("() => window.__micOpen") is False
    starts = page.evaluate("() => window.__micStarts")

    # Focus is still on the voice button. Space must interrupt, not press the button.
    page.evaluate("() => window.__heard.push('never mind')")
    expect(page.locator("#voice-toggle")).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator("#voice-toggle")).to_have_text("end call")

    page.wait_for_function("() => window.__cancels === 1")
    page.wait_for_function(f"() => window.__micStarts === {starts + 1}")
    # The server learns what the user heard, then what they said. S1 never ended.
    _wait_equal(
        lambda: _inputs(stub_url)[2:],
        [
            {"type": "speech_start", "text": "Let me", "snippet": None},
            {"type": "utterance", "text": "never mind", "snippet": None},
        ],
    )


def test_with_headphones_talking_cuts_roylance_off(page: Page, stub_url: str) -> None:
    # Headphones are the default.
    _open(page, stub_url)
    page.evaluate(
        "() => { window.__heard.push('what is the tide doing'); window.__holdSpeech = true; }"
    )
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__spoken.length === 1")
    # The microphone stays open while Roylance speaks.
    assert page.evaluate("() => window.__spoken[0].micOpen") is True

    # The user talks over it: the open recogniser hears words.
    page.evaluate(
        """() => {
            const result = [{ transcript: "stop there" }];
            result.isFinal = true;
            window.__mic.onresult({ results: [result] });
            window.__micOpen = false;
            window.__mic.onend();
        }"""
    )
    page.wait_for_function("() => window.__cancels === 1")
    _wait_equal(
        lambda: _inputs(stub_url)[2:],
        [
            {"type": "speech_start", "text": "Let me", "snippet": None},
            {"type": "utterance", "text": "stop there", "snippet": None},
        ],
    )


def test_a_voice_that_never_ends_its_speech_does_not_hang_the_call(
    page: Page, stub_url: str
) -> None:
    _open(page, stub_url)
    # The fake voice holds its speech and never reports the end.
    page.evaluate(
        "() => { window.__heard.push('what is the tide doing'); window.__holdSpeech = true; }"
    )
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__spoken.length === 1")
    # The page gives up on the stalled voice, reports the snippet, and the call goes on.
    page.wait_for_function("() => window.__spoken.length === 2", timeout=15_000)
    assert _types(stub_url)[:3] == ["speech_start", "utterance", "spoken"]
    assert page.evaluate("() => window.__cancels") >= 1


def test_three_network_errors_in_a_row_end_the_call(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    page.evaluate("() => window.__heard.push(...Array(3).fill({ error: 'network' }))")
    page.locator("#voice-toggle").click()
    expect(page.locator(".notice.error").last).to_have_text(
        "Voice call ended: speech recognition failed (network)."
    )
    _wait_equal(lambda: _types(stub_url), ["hangup"])


def test_a_speech_recognition_network_error_does_not_end_the_call(
    page: Page, stub_url: str
) -> None:
    # Chrome's recogniser sends its audio to a server. One failed request ended a real call.
    _open(page, stub_url)
    page.evaluate("() => window.__heard.push({ error: 'network' }, 'what is the tide doing')")
    page.locator("#voice-toggle").click()

    # The microphone opens again and the next words are heard.
    _wait_equal(lambda: _types(stub_url)[:2], ["speech_start", "utterance"])
    expect(page.locator("#voice-toggle")).to_have_text("end call")
    expect(page.locator(".notice.error")).to_have_count(0)


def test_a_speech_recognition_audio_capture_error_does_not_end_the_call(
    page: Page, stub_url: str
) -> None:
    # Two real calls on 2026-12-01 ended on one audio-capture error, with the user silent.
    _open(page, stub_url)
    page.evaluate(
        "() => window.__heard.push({ error: 'audio-capture' }, 'what is the tide doing')"
    )
    page.locator("#voice-toggle").click()

    _wait_equal(lambda: _types(stub_url)[:2], ["speech_start", "utterance"])
    expect(page.locator("#voice-toggle")).to_have_text("end call")
    expect(page.locator(".notice.error")).to_have_count(0)


def test_starting_a_call_unlocks_speech_inside_the_tap(page: Page, stub_url: str) -> None:
    # iOS Safari plays speech only after the page speaks inside a tap.
    # A real call on 2026-12-01 was silent on an iPhone.
    _open(page, stub_url)
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__unlocks.length > 0")
    assert page.evaluate("() => window.__unlocks") == [True]


def test_leaving_the_chat_ends_the_call(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    voice = page.locator("#voice-toggle")
    voice.click()
    expect(page.locator("#voice-state")).to_have_text("listening")
    page.locator("#session-list li").nth(1).click()
    expect(voice).to_have_text("voice")
    _wait_equal(lambda: _types(stub_url), ["hangup"])


def test_voice_button_is_hidden_without_speech_recognition(page: Page, stub_url: str) -> None:
    page.add_init_script("delete window.webkitSpeechRecognition; delete window.SpeechRecognition;")
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()
    expect(page.locator("#voice-toggle")).to_be_hidden()


def test_markdown_is_not_read_aloud(page: Page, stub_url: str) -> None:
    page.goto(f"{stub_url}/")
    result = page.evaluate(
        """async () => {
            const voice = await import("./voice.js");
            return voice.speakable(
                "**Pi** is about 3.14. See [the docs](https://example.com/a.b).\\n\\n" +
                "```js\\nlet x = 1.5;\\n```\\n- First point!"
            );
        }"""
    )
    assert result.startswith("Pi is about 3.14. See the docs.")
    assert result.endswith("First point!")
    assert not set("*`[]#") & set(result)
    assert "let x" not in result
