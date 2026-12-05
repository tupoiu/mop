"""The voice call's page side.

Chromium's fake microphone plays a tone, which the real capture worklet streams to the
stub's audio socket. The stub stands in for the server: a test makes it "hear" words,
and it sends speech down the socket as the server does (announcement, PCM, end).
"""

import json
import time
import urllib.request
from collections.abc import Callable

from playwright.sync_api import Page, expect

# `__sent` counts the microphone bytes the page streamed. `__contexts` records whether
# each audio context was made inside a user gesture.
_WATCH = """
window.__sent = 0;
const send = WebSocket.prototype.send;
WebSocket.prototype.send = function (data) {
  window.__sent += data.byteLength || 0;
  return send.call(this, data);
};
window.__contexts = [];
const Context = window.AudioContext;
window.AudioContext = class extends Context {
  constructor(...args) {
    super(...args);
    window.__contexts.push(navigator.userActivation.isActive);
  }
};
"""


def _open(page: Page, stub_url: str) -> None:
    _speech(stub_url, hold=False, fail=False)
    page.add_init_script(_WATCH)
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


def _speech(stub_url: str, **switches: bool) -> None:
    """Hold each snippet's end until released, or fail the next snippet's speech."""
    _post(stub_url, "/api/test/voice-speech", dict(switches))


def _speaking(page: Page) -> None:
    expect(page.locator("#voice-state")).to_have_text("Roylance is speaking")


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

    # Roylance speaks twice: at once, then when the chat's reply is in. The page plays
    # each snippet's audio and reports its end.
    _wait_equal(
        lambda: _inputs(stub_url),
        [
            {"type": "speech_start", "text": None, "snippet": None},
            {"type": "spoken", "text": None, "snippet": "S1"},
            {"type": "spoken", "text": None, "snippet": "S2"},
        ],
    )

    # The chat's own turn is drawn like a typed message.
    expect(page.locator(".bubble.user")).to_have_text(["what is the tide doing"])
    expect(page.locator(".bubble.assistant")).to_have_text(["Hello", "world"])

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
    _speech(stub_url, hold=True)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    _speaking(page)
    assert not _streams(page)
    # S1 ends. The stub answers with S2, which ends too.
    _speech(stub_url, hold=False)
    _wait_equal(lambda: _types(stub_url), ["speech_start", "spoken", "spoken"])
    assert _streams(page, 600)


def test_with_headphones_speech_the_server_hears_cuts_roylance_off(
    page: Page, stub_url: str
) -> None:
    # Headphones are the default.
    _open(page, stub_url)
    _speech(stub_url, hold=True)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    _speaking(page)
    # The microphone streams while Roylance speaks.
    assert _streams(page)

    _hear(stub_url, "stop there")
    expect(page.locator("#voice-state")).not_to_have_text("Roylance is speaking")
    # The server learns how much of the snippet the user heard, by the playback time.
    _wait_equal(lambda: _types(stub_url), ["speech_start", "speech_start"])
    heard = _inputs(stub_url)[1]["text"]
    assert isinstance(heard, str)
    assert "Let me look.".startswith(heard)


def test_space_cuts_roylance_off_and_unmutes_the_microphone(page: Page, stub_url: str) -> None:
    page.add_init_script("localStorage.setItem('mop-voice-duplex', 'off')")
    page.clock.install()
    _open(page, stub_url)
    _speech(stub_url, hold=True)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    _speaking(page)

    # Focus is still on the voice button. Space must interrupt, not press the button.
    expect(page.locator("#voice-toggle")).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator("#voice-toggle")).to_have_text("end call")
    expect(page.locator("#voice-state")).not_to_have_text("Roylance is speaking")
    _wait_equal(lambda: _types(stub_url), ["speech_start", "speech_start"])
    assert _streams(page)

    # Nothing is said: after 5 s Roylance may carry on.
    page.clock.run_for(5000)
    _wait_equal(lambda: _types(stub_url)[2:], ["speech_abandoned"])


def test_after_space_speech_the_server_hears_keeps_the_floor(page: Page, stub_url: str) -> None:
    page.clock.install()
    _open(page, stub_url)
    _speech(stub_url, hold=True)
    _start(page, stub_url)
    _hear(stub_url, "what is the tide doing")
    _speaking(page)
    page.keyboard.press("Space")
    # The server hears the user start. The transcript comes more than 5 s later.
    _post(stub_url, "/api/test/voice-hearing")
    page.wait_for_timeout(300)
    page.clock.run_for(6000)
    page.wait_for_timeout(300)
    assert "speech_abandoned" not in _types(stub_url)


def test_speech_that_failed_on_the_server_is_shown_as_a_caption(page: Page, stub_url: str) -> None:
    _open(page, stub_url)
    _start(page, stub_url)
    _speech(stub_url, fail=True)
    _hear(stub_url, "what is the tide doing")
    expect(page.locator("#voice-caption")).to_have_text("Let me look.")
    expect(page.locator("#voice-log-list li").last).to_contain_text(
        "Speech  error: S1: HTTPStatusError: 503"
    )
    expect(page.locator("#voice-state")).not_to_have_text("Roylance is speaking")
    # The server does not wait for a snippet it could not voice.
    page.wait_for_timeout(300)
    assert _types(stub_url) == ["speech_start"]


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


def test_the_hang_up_reaches_the_server_before_the_audio_socket_closes(
    page: Page, stub_url: str
) -> None:
    # A live call ended by the button was logged as "the audio stream closed".
    _open(page, stub_url)
    _start(page, stub_url)
    page.locator("#voice-toggle").click()
    _wait_equal(lambda: _get(stub_url, "/api/test/voice-order")[-2:], ["hangup", "audio closed"])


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


def test_the_audio_context_is_made_inside_the_tap(page: Page, stub_url: str) -> None:
    # iOS plays audio only from a context started in a tap.
    # A real call on 2026-12-01 was silent on an iPhone.
    _open(page, stub_url)
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__contexts.length > 0")
    assert page.evaluate("() => window.__contexts") == [True]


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


def test_the_capture_worklet_resamples_to_16_khz_without_folding_high_sound(
    page: Page, stub_url: str
) -> None:
    page.goto(f"{stub_url}/")
    rms = page.evaluate(
        """async () => {
            async function run(hz) {
                const ctx = new OfflineAudioContext(1, 48000, 48000);
                await ctx.audioWorklet.addModule("/voice-capture.js");
                const node = new AudioWorkletNode(ctx, "voice-capture");
                const frames = [];
                node.port.onmessage = (e) => frames.push(new Int16Array(e.data));
                const tone = ctx.createOscillator();
                tone.frequency.value = hz;
                tone.connect(node).connect(ctx.destination);
                tone.start();
                await ctx.startRendering();
                await new Promise((r) => setTimeout(r, 200));
                const samples = frames.flatMap((f) => Array.from(f));
                const power = samples.reduce((a, s) => a + (s / 32768) ** 2, 0);
                const rms = Math.sqrt(power / samples.length);
                return { count: samples.length, rms };
            }
            return {
                low: await run(1000),
                high: await run(12000),
            };
        }"""
    )
    # One second at 48 kHz gives 16,000 samples, sent in whole frames of 512.
    assert rms["low"]["count"] == 31 * 512
    # A 1 kHz tone passes. A 12 kHz tone cannot be held at 16 kHz: it is damped, not aliased.
    assert rms["low"]["rms"] > 0.6
    assert rms["high"]["rms"] < 0.35


def test_the_capture_worklet_upsamples_a_narrow_microphone(page: Page, stub_url: str) -> None:
    # A Bluetooth headset in call mode can run the audio context at 8 kHz.
    page.goto(f"{stub_url}/")
    count = page.evaluate(
        """async () => {
            const ctx = new OfflineAudioContext(1, 8000, 8000);
            await ctx.audioWorklet.addModule("/voice-capture.js");
            const node = new AudioWorkletNode(ctx, "voice-capture");
            let count = 0;
            node.port.onmessage = (e) => { count += new Int16Array(e.data).length; };
            const tone = ctx.createOscillator();
            tone.connect(node).connect(ctx.destination);
            tone.start();
            await ctx.startRendering();
            await new Promise((r) => setTimeout(r, 200));
            return count;
        }"""
    )
    # One second of audio is 16,000 samples at 16 kHz, in whole frames of 512.
    assert count == 31 * 512


def test_a_start_that_fails_while_the_mic_prompt_is_open_turns_the_mic_off(
    page: Page, stub_url: str
) -> None:
    # The microphone is granted after the chat could not be created.
    page.add_init_script(
        """window.__streams = [];
        const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
        navigator.mediaDevices.getUserMedia = (c) => new Promise((resolve, reject) =>
            setTimeout(() => real(c).then((s) => { window.__streams.push(s); resolve(s); }, reject),
                       500));"""
    )
    page.route(
        "**/api/sessions",
        lambda route: (
            route.fulfill(status=500) if route.request.method == "POST" else route.continue_()
        ),
    )
    page.goto(f"{stub_url}/")
    expect(page.locator("#session-list li").first).to_be_visible()
    page.evaluate("() => { location.hash = ''; }")
    page.locator("#new-chat").click()
    page.locator("#voice-toggle").click()
    page.wait_for_function("() => window.__streams.length === 1")
    page.wait_for_timeout(300)
    states = page.evaluate("() => window.__streams[0].getTracks().map((t) => t.readyState)")
    assert states == ["ended"]
