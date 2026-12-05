"""The voice call's page side.

Chromium's fake microphone plays a tone, which the real capture worklet streams to the
stub's audio socket. The stub stands in for the server's hearing: a test makes it "hear"
words. Headless Chromium has no voices, so speech out is a fake.
"""

import json
import time
import urllib.request
from collections.abc import Callable

from playwright.sync_api import Page, expect

# The fake voice speaks for 10 ms, or until `__releaseSpeech()` while `__holdSpeech` is set.
# `__sent` counts the microphone bytes the page has streamed.
_FAKE_SPEECH = """
window.__spoken = [];
window.__unlocks = [];
window.__cancels = 0;
window.__holdSpeech = false;
window.__pending = null;
window.__sent = 0;
const send = WebSocket.prototype.send;
WebSocket.prototype.send = function (data) {
  window.__sent += data.byteLength || 0;
  return send.call(this, data);
};
window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
window.__releaseSpeech = () => { const u = window.__pending; window.__pending = null; u.onend(); };
Object.defineProperty(window, "speechSynthesis", { value: {
  speak(u) {
    // An empty utterance only unlocks speech. iOS Safari needs one inside a tap.
    if (u.text === "") {
      window.__unlocks.push(navigator.userActivation.isActive);
      return;
    }
    window.__spoken.push({ text: u.text });
    window.__pending = u;
    if (window.__holdSpeech) u.onboundary({ charIndex: 6 });
    else setTimeout(window.__releaseSpeech, 10);
  },
  cancel() { window.__cancels += 1; window.__pending = null; },
}});
"""

_HOLD = "() => { window.__holdSpeech = true; }"


def _open(page: Page, stub_url: str) -> None:
    page.add_init_script(_FAKE_SPEECH)
    page.goto(f"{stub_url}/")
    page.locator("#session-list li").first.click()


def _get(stub_url: str, path: str) -> object:
    with urllib.request.urlopen(f"{stub_url}{path}") as response:
        return json.loads(response.read())


def _post(stub_url: str, path: str, body: dict[str, object] | None = None) -> None:
    request = urllib.request.Request(
        f"{stub_url}{path}",
        data=json.dumps(body or {"type": "test"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(request).close()


def _hear(stub_url: str, text: str) -> None:
    """The server hears the user say `text`."""
    _post(stub_url, "/api/test/voice-hear", {"type": "test", "text": text})


def _inputs(stub_url: str) -> list[dict[str, object]]:
    return list(_get(stub_url, "/api/test/voice-inputs"))  # type: ignore[call-overload]


def _wait_equal(read: Callable[[], object], want: object) -> None:
    """Poll until the server has what the page posted."""
    deadline = time.monotonic() + 5.0
    while read() != want and time.monotonic() < deadline:
        time.sleep(0.05)
    assert read() == want


def _types(stub_url: str) -> list[object]:
    return [body["type"] for body in _inputs(stub_url)]


def _start(page: Page, stub_url: str) -> None:
    """Start a call, and wait until the microphone streams to the server."""
    page.locator("#voice-toggle").click()
    expect(page.locator("#voice-state")).to_have_text("listening")
    deadline = time.monotonic() + 5.0
    while _get(stub_url, "/api/test/voice-audio") == 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _get(stub_url, "/api/test/voice-audio") != 0


def _streams(page: Page, during_ms: int = 300) -> bool:
    """Whether the page sends microphone audio over the next moment."""
    before = page.evaluate("() => window.__sent")
    page.wait_for_timeout(during_ms)
    return bool(page.evaluate("() => window.__sent") > before)


def test_a_spoken_question_is_answered_aloud_and_on_screen(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    voice = page.locator("#voice-toggle")
    expect(voice).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#voice-panel")).to_be_hidden()
    _start(page, stub_url)
    expect(voice).to_have_text("end call")

    # The microphone streams in 512-sample frames of 16-bit audio.
    assert page.evaluate("() => window.__sent") % 1024 == 0
    _hear(stub_url, "what is the tide doing")

    # Roylance speaks twice: at once, then when the chat's reply is in.
    page.wait_for_function("() => window.__spoken.length === 2")
    spoken = page.evaluate("() => window.__spoken")
    # Markdown marks are not read aloud.
    assert [s["text"] for s in spoken] == ["Let me look.", "Hello world. The rest is on screen."]

    # The chat's own turn is drawn like a typed message.
    expect(page.locator(".bubble.user")).to_have_text(["what is the tide doing"])
    expect(page.locator(".bubble.assistant")).to_have_text(["Hello", "world"])

    # The page tells the server when the user took the floor, and what it said.
    _wait_equal(
        lambda: _inputs(stub_url),
        [
            {"type": "speech_start", "text": None, "snippet": None},
            {"type": "spoken", "text": None, "snippet": "S1"},
            {"type": "spoken", "text": None, "snippet": "S2"},
        ],
    )

    # The panel shows the call: state, caption, the agents still on it, the log.
    expect(page.locator("#voice-state")).to_have_text("listening")
    expect(page.locator("#voice-caption")).to_have_text("Hello world. The rest is on screen.")
    expect(page.locator("#voice-latency")).to_have_text("first word 0.4 s")
    expect(page.locator("#voice-agents li")).to_have_text(["Roylance", "TA1(F)", "Chat", "Summary"])
    expect(page.locator("#voice-log-list li")).to_have_count(7)


def test_without_headphones_the_microphone_is_muted_while_roylance_speaks(
    page: Page, stub_url: str
) -> None:
    page.add_init_script("localStorage.setItem('mop-voice-duplex', 'off')")
    _open(page, stub_url)
    page.evaluate(_HOLD)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    page.wait_for_function("() => window.__spoken.length === 1")
    assert not _streams(page)
    # The stub answers S1's end with S2. Let both finish.
    page.evaluate("() => { window.__holdSpeech = false; window.__releaseSpeech(); }")
    page.wait_for_function("() => window.__spoken.length === 2")
    assert _streams(page, 600)


def test_with_headphones_speech_the_server_hears_cuts_roylance_off(
    page: Page, stub_url: str
) -> None:
    # Headphones are the default.
    _open(page, stub_url)
    page.evaluate(_HOLD)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    page.wait_for_function("() => window.__spoken.length === 1")
    # The microphone streams while Roylance speaks.
    assert _streams(page)

    _hear(stub_url, "stop there")
    page.wait_for_function("() => window.__cancels === 1")
    # The server learns what the user heard of the snippet they cut off.
    _wait_equal(
        lambda: _inputs(stub_url)[1:],
        [{"type": "speech_start", "text": "Let me", "snippet": None}],
    )


def test_space_cuts_roylance_off_and_unmutes_the_microphone(page: Page, stub_url: str) -> None:
    page.add_init_script("localStorage.setItem('mop-voice-duplex', 'off')")
    page.clock.install()
    _open(page, stub_url)
    page.evaluate(_HOLD)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    page.wait_for_function("() => window.__spoken.length === 1")
    expect(page.locator("#voice-state")).to_have_text("Roylance is speaking")

    # Focus is still on the voice button. Space must interrupt, not press the button.
    expect(page.locator("#voice-toggle")).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator("#voice-toggle")).to_have_text("end call")
    page.wait_for_function("() => window.__cancels === 1")
    _wait_equal(
        lambda: _inputs(stub_url)[1:],
        [{"type": "speech_start", "text": "Let me", "snippet": None}],
    )
    page.clock.run_for(1000)
    assert _streams(page)

    # Nothing is said: after 5 s Roylance may carry on.
    page.clock.run_for(5000)
    _wait_equal(lambda: _types(stub_url)[2:], ["speech_abandoned"])


def test_escape_hangs_up(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    voice = page.locator("#voice-toggle")
    _start(page, stub_url)

    page.keyboard.press("Escape")
    expect(voice).to_have_attribute("aria-pressed", "false")
    expect(voice).to_have_text("voice")
    expect(page.locator("#voice-panel")).to_be_hidden()
    _wait_equal(lambda: _types(stub_url), ["hangup"])
    assert _inputs(stub_url)[0]["text"] == "The user pressed Escape."
    # The microphone is closed.
    assert not _streams(page)


def test_a_lost_audio_stream_ends_the_call(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    _start(page, stub_url)
    _post(stub_url, "/api/test/voice-drop-audio")
    expect(page.locator("#voice-panel")).to_be_hidden()
    expect(page.locator(".notice.error").last).to_have_text(
        "Voice call ended: the microphone's audio stream closed."
    )


def test_a_refused_microphone_ends_the_call_with_a_notice(page: Page, stub_url: str) -> None:
    page.add_init_script(
        """navigator.mediaDevices.getUserMedia = () =>
            Promise.reject(new DOMException("denied", "NotAllowedError"));"""
    )
    _open(page, stub_url)
    page.locator("#voice-toggle").click()
    expect(page.locator(".notice.error").last).to_have_text(
        "Voice call ended: the microphone is not allowed."
    )
    expect(page.locator("#voice-toggle")).to_have_text("voice")


def test_a_checkin_ends_the_call_only_if_unanswered_for_two_minutes(
    page: Page, stub_url: str
) -> None:
    page.clock.install()
    _open(page, stub_url)
    panel = page.locator("#voice-panel")

    # Answered in time: the call goes on.
    _start(page, stub_url)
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


def test_a_voice_that_never_ends_its_speech_does_not_hang_the_call(
    page: Page, stub_url: str
) -> None:
    _open(page, stub_url)
    # The fake voice holds its speech and never reports the end.
    page.evaluate(_HOLD)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    page.wait_for_function("() => window.__spoken.length === 1")
    # The page gives up on the stalled voice, reports the snippet, and the call goes on.
    page.wait_for_function("() => window.__spoken.length === 2", timeout=15_000)
    assert _types(stub_url)[:2] == ["speech_start", "spoken"]
    assert page.evaluate("() => window.__cancels") >= 1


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
    _start(page, stub_url)
    page.locator("#session-list li").nth(1).click()
    expect(voice).to_have_text("voice")
    _wait_equal(lambda: _types(stub_url), ["hangup"])


def test_voice_button_is_hidden_without_audio_worklets(page: Page, stub_url: str) -> None:
    page.add_init_script("delete window.AudioWorkletNode;")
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
