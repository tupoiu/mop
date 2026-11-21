#!/usr/bin/env python3
"""Record a real voice call in a headless browser, with sound.

Headless Chromium has no speech recognition service and no voices. This script
supplies both, so the app's own page code runs unchanged:

- The "user" is Piper, a local text-to-speech engine. Each utterance is rendered to
  audio, played in the page, and recognised by Whisper (local speech-to-text).
  The page's SpeechRecognition gets Whisper's words, not the script's text.
- Roylance's speechSynthesis is Piper too, in another voice.

The video has no sound of its own. Every clip's start time is logged, the clips are
mixed into one track, and ffmpeg joins the track to the video.

Run it in the browser container, against a running app (the container shares the
host's network):

    scripts/in-browser-container.sh --with piper-tts --with faster-whisper \\
        --with imageio-ffmpeg --with numpy python scripts/record_voice_call.py \\
        --url http://127.0.0.1:8000 --out screenshots/voice_call --web-fetch \\
        "First thing to say." "Second thing to say."

An utterance that starts with "!" interrupts the answer to the one before it: the script
presses Space a few seconds into Roylance's next long speech, then says it.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import subprocess
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import imageio_ffmpeg
import numpy as np
from faster_whisper import WhisperModel
from piper import PiperVoice, SynthesisConfig
from playwright.async_api import Page, async_playwright

VOICES = Path(__file__).resolve().parent.parent / "research/voice/roylance_mockup/voices"
USER_VOICE = "en_US-amy-medium"
ROYLANCE_VOICE = "en_GB-alan-medium"
# Piper's default is about 155 words a minute. 0.75 gives about 195, as people talk.
SPEECH = SynthesisConfig(length_scale=0.75)
SIZE = {"width": 1280, "height": 800}
# The call is quiet when nobody speaks and no agent works for this long.
QUIET_SECONDS = 4.0
# One utterance may take this long to be answered in full.
TURN_TIMEOUT = 120.0
# Nothing on screen changed for this long: the run has gone wrong. Stop it.
STALL_SECONDS = 60
# Exit code for a run that stopped early. The outputs so far are still written.
STOPPED = 3


class Stopped(Exception):
    """The run cannot go on. The message says why."""


# The page's speech APIs, backed by the script. See the module docstring.
SHIM = """
(() => {
  const audio = new AudioContext();
  async function play(b64) {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const buffer = await audio.decodeAudioData(bytes.buffer);
    const source = audio.createBufferSource();
    source.buffer = buffer;
    source.connect(audio.destination);
    return { source, seconds: buffer.duration };
  }

  class Recognition {
    start() {
      this.active = true;
      this.poll();
    }
    async poll() {
      while (this.active) {
        const said = await window.__nextUtterance();
        if (!this.active) return;
        if (said) return this.hear(said);
        await new Promise((r) => setTimeout(r, 200));
      }
    }
    async hear(said) {
      const { source, seconds } = await play(said.audio);
      this.source = source;
      await window.__clipStarted(said.id);
      source.start();
      // Interim words while the audio plays, then the final result.
      const words = said.transcript.split(" ");
      words.forEach((_, i) => {
        setTimeout(() => {
          if (!this.active) return;
          const result = [{ transcript: words.slice(0, i + 1).join(" ") }];
          result.isFinal = false;
          this.onresult({ results: [result] });
        }, (seconds * 1000 * (i + 1)) / (words.length + 1));
      });
      setTimeout(() => {
        if (!this.active) return;
        const result = [{ transcript: said.transcript }];
        result.isFinal = true;
        this.onresult({ results: [result] });
        this.active = false;
        this.onend();
      }, seconds * 1000 + 300);
    }
    abort() {
      if (!this.active) return;
      this.active = false;
      if (this.source) this.source.stop();
      this.onend();
    }
  }
  window.SpeechRecognition = window.webkitSpeechRecognition = Recognition;

  window.SpeechSynthesisUtterance = class {
    constructor(text) { this.text = text; }
  };
  let current = null;
  Object.defineProperty(window, "speechSynthesis", { value: {
    async speak(utterance) {
      const mine = { utterance, timers: [] };
      current = mine;
      const clip = await window.__tts(utterance.text);
      if (current !== mine) return;
      const { source, seconds } = await play(clip.audio);
      if (current !== mine) return;
      mine.source = source;
      mine.id = clip.id;
      await window.__clipStarted(clip.id);
      source.start();
      // Word boundaries, spread evenly over the clip.
      let index = 0;
      const words = utterance.text.split(" ");
      words.forEach((word, i) => {
        const at = index;
        index += word.length + 1;
        mine.timers.push(setTimeout(() => {
          if (current === mine && utterance.onboundary) utterance.onboundary({ charIndex: at });
        }, (seconds * 1000 * i) / words.length));
      });
      source.onended = () => {
        if (current !== mine) return;
        current = null;
        if (utterance.onend) utterance.onend();
      };
    },
    cancel() {
      const cut = current;
      current = null;
      if (!cut) return;
      cut.timers.forEach(clearTimeout);
      if (cut.source) {
        cut.source.stop();
        window.__clipCut(cut.id);
      }
    },
  }});
})();
"""


@dataclass
class Clip:
    id: int
    who: str
    text: str
    path: Path
    seconds: float
    # Seconds after the video began. None until the page plays it.
    start: float | None = None
    # Seconds played before it was cut off. None when it played to its end.
    cut_after: float | None = None


@dataclass
class Recorder:
    out: Path
    user_voice: PiperVoice
    roylance_voice: PiperVoice
    whisper: WhisperModel
    began: float = field(default_factory=time.monotonic)
    clips: list[Clip] = field(default_factory=list)
    # The utterance the page may take now: (clip, recognised words).
    ready: tuple[Clip, str] | None = None
    taken: asyncio.Event = field(default_factory=asyncio.Event)
    turns: list[dict[str, Any]] = field(default_factory=list)

    def now(self) -> float:
        return round(time.monotonic() - self.began, 2)

    def render(self, who: str, text: str) -> Clip:
        voice = self.user_voice if who == "user" else self.roylance_voice
        path = self.out / "clips" / f"{len(self.clips):03d}_{who}.wav"
        with wave.open(str(path), "wb") as wav:
            voice.synthesize_wav(text, wav, syn_config=SPEECH)
        with wave.open(str(path)) as wav:
            seconds = wav.getnframes() / wav.getframerate()
        clip = Clip(len(self.clips), who, text, path, round(seconds, 2))
        self.clips.append(clip)
        return clip

    def recognise(self, clip: Clip) -> str:
        # Whisper wants 16 kHz floats. Piper writes 16-bit samples at its own rate.
        with wave.open(str(clip.path)) as wav:
            rate = wav.getframerate()
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        floats = samples.astype(np.float32) / 32768
        wanted = np.arange(0, len(floats), rate / 16000)
        audio = np.interp(wanted, np.arange(len(floats)), floats).astype(np.float32)
        segments, _ = self.whisper.transcribe(audio, language="en")
        return " ".join(segment.text.strip() for segment in segments).strip()

    def payload(self, clip: Clip) -> dict[str, Any]:
        return {"id": clip.id, "audio": base64.b64encode(clip.path.read_bytes()).decode()}

    # --- Bindings the page calls ---

    async def next_utterance(self) -> dict[str, Any] | None:
        if self.ready is None:
            return None
        clip, heard = self.ready
        self.ready = None
        self.taken.set()
        return {**self.payload(clip), "transcript": heard}

    async def tts(self, text: str) -> dict[str, Any]:
        clip = await asyncio.to_thread(self.render, "roylance", text)
        return self.payload(clip)

    async def clip_started(self, clip_id: int) -> None:
        clip = self.clips[clip_id]
        clip.start = self.now()
        print(f"{clip.start:7.2f}  {clip.who.upper():8} {clip.text}", flush=True)

    async def clip_cut(self, clip_id: int | None) -> None:
        if clip_id is None:
            return
        clip = self.clips[clip_id]
        if clip.start is not None:
            clip.cut_after = round(self.now() - clip.start, 2)
            print(f"{self.now():7.2f}  (cut off after {clip.cut_after} s)", flush=True)

    # --- The sound track ---

    def mix(self, seconds: float) -> Path:
        rate = 22050
        track = np.zeros(int((seconds + 1) * rate), dtype=np.float32)
        for clip in self.clips:
            if clip.start is None:
                continue
            with wave.open(str(clip.path)) as wav:
                assert wav.getframerate() == rate, "the voices must share a sample rate"
                samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
            if clip.cut_after is not None:
                samples = samples[: int(clip.cut_after * rate)]
            at = int(clip.start * rate)
            samples = samples[: max(len(track) - at, 0)]
            track[at : at + len(samples)] += samples.astype(np.float32)
        path = self.out / "audio.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(np.clip(track, -32768, 32767).astype(np.int16).tobytes())
        return path


async def _call_state(page: Page) -> dict[str, Any]:
    state: dict[str, Any] = await page.evaluate(
        """() => ({
            state: document.getElementById("voice-state").textContent,
            working: Array.from(document.querySelectorAll("#voice-agents li"))
                .filter((li) => li.dataset.state === "working").map((li) => li.textContent),
            pending: Boolean(document.querySelector(".bubble.pending")),
            latency: document.getElementById("voice-latency").textContent,
        })"""
    )
    return state


async def _wait_quiet(page: Page, limit: float) -> bool:
    """Wait until nobody speaks and no agent works, for QUIET_SECONDS."""
    deadline = time.monotonic() + limit
    quiet_since: float | None = None
    while time.monotonic() < deadline:
        state = await _call_state(page)
        quiet = state["state"] == "listening" and not state["working"] and not state["pending"]
        if not quiet:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = time.monotonic()
        elif time.monotonic() - quiet_since >= QUIET_SECONDS:
            return True
        await asyncio.sleep(0.25)
    return False


async def _watch(page: Page, recorder: Recorder, stall: float) -> str:
    """Return why the call stopped: it ended early, or nothing changed for `stall` seconds."""
    last: tuple[str, int] | None = None
    since = time.monotonic()
    while True:
        seen = await page.evaluate(
            """() => ({
                ended: document.getElementById("voice-panel").hidden,
                notice: [...document.querySelectorAll(".notice")].map((n) => n.textContent).pop(),
                screen: document.body.innerText.length + ":"
                    + document.querySelectorAll("#voice-log-list li").length,
            })"""
        )
        if seen["ended"]:
            return f"The call ended early. Last notice: {seen['notice'] or 'none'}"
        now = (seen["screen"], sum(c.start is not None for c in recorder.clips))
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since >= stall:
            return f"Nothing changed on screen for {stall:.0f} s."
        await asyncio.sleep(1.0)


async def _say(page: Page, recorder: Recorder, text: str, wait: bool) -> None:
    interrupt = text.startswith("!")
    text = text.lstrip("!").strip()
    clip = await asyncio.to_thread(recorder.render, "user", text)
    heard = await asyncio.to_thread(recorder.recognise, clip)
    print(f"{recorder.now():7.2f}  whisper heard: {heard!r}", flush=True)
    if interrupt:
        # Cut in a few seconds into Roylance's next long speech: the spoken summary.
        await page.wait_for_function(
            """() => document.getElementById("voice-state").textContent === "Roylance is speaking"
                && document.getElementById("voice-caption").textContent.length > 120""",
            timeout=TURN_TIMEOUT * 1000,
        )
        await asyncio.sleep(6.0)
        recorder.ready = (clip, heard)
        await page.keyboard.press("Space")
    else:
        recorder.ready = (clip, heard)
    turn = {"said": text, "heard": heard, "interrupt": interrupt, "at": recorder.now()}
    recorder.turns.append(turn)
    # The page takes the utterance. Then the call works until it is quiet again.
    await recorder.taken.wait()
    recorder.taken.clear()
    await asyncio.sleep(clip.seconds + 1.0)
    if wait and not await _wait_quiet(page, TURN_TIMEOUT):
        raise Stopped(f"{text[:40]!r} was not answered in {TURN_TIMEOUT:.0f} s.")
    turn["first_word"] = (await _call_state(page))["latency"]


async def _limit(seconds: float | None) -> str:
    """Return when the run has used its time."""
    if seconds is None:
        await asyncio.Event().wait()
    else:
        await asyncio.sleep(seconds)
    return f"The run used its {seconds:.0f} s."


async def _run(page: Page, recorder: Recorder, args: argparse.Namespace) -> str | None:
    """Say every utterance. Return why the run stopped early, or None."""

    async def turns() -> None:
        for text, later in zip(args.utterances, [*args.utterances[1:], ""], strict=True):
            # An interruption needs Roylance still speaking, so the call is not left quiet.
            await _say(page, recorder, text, wait=not later.startswith("!"))
        await asyncio.sleep(2.0)

    talking = asyncio.create_task(turns())
    others = [
        asyncio.create_task(_watch(page, recorder, args.stall)),
        asyncio.create_task(_limit(args.deadline)),
    ]
    tasks = [talking, *others]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for task in others:
        if task in done:
            return task.result()
    error = talking.exception()
    if isinstance(error, Stopped):
        return str(error)
    if error is not None:
        return f"Error: {error!r}"
    return None


async def record(args: argparse.Namespace) -> None:
    out: Path = args.out
    (out / "clips").mkdir(parents=True, exist_ok=True)
    recorder = Recorder(
        out,
        PiperVoice.load(str(VOICES / f"{USER_VOICE}.onnx")),
        PiperVoice.load(str(VOICES / f"{ROYLANCE_VOICE}.onnx")),
        WhisperModel(args.whisper, device="cpu", compute_type="int8"),
    )
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        context = await browser.new_context(
            viewport=SIZE,  # type: ignore[arg-type]
            record_video_dir=str(out),
            record_video_size=SIZE,  # type: ignore[arg-type]
        )
        await context.add_init_script(SHIM)
        page = await context.new_page()
        recorder.began = time.monotonic()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        stopped: str | None = None
        try:
            await page.expose_function("__nextUtterance", recorder.next_utterance)
            await page.expose_function("__tts", recorder.tts)
            await page.expose_function("__clipStarted", recorder.clip_started)
            await page.expose_function("__clipCut", recorder.clip_cut)

            await page.goto(args.url)
            await page.locator("#new-chat").click()
            if args.web_fetch:
                await page.keyboard.press("Control+Shift+P")
                await page.locator("#palette-input").fill("Toggle Web Fetch")
                await page.keyboard.press("Enter")
            await page.locator("#voice-toggle").click()
            await page.locator(".voice-log summary").click()
            await page.wait_for_function(
                "() => document.getElementById('voice-state').textContent === 'listening'"
            )
            await asyncio.sleep(1.0)
            stopped = await _run(page, recorder, args)
        except Exception as error:
            stopped = f"Error before the call: {error!r}"
        if stopped is not None:
            print(f"{recorder.now():7.2f}  STOPPED: {stopped}", flush=True)

        # Keep what was recorded, whatever happened. Each step may fail on a broken page.
        log: list[str] = []
        session_id = ""
        with contextlib.suppress(Exception):
            log = await page.locator("#voice-log-list li").all_text_contents()
            session_id = await page.evaluate("() => location.hash.replace(/^#\\/?/, '')")
            await page.screenshot(path=str(out / "end_of_call.png"))
            if await page.locator("#voice-panel").is_visible():
                await page.locator("#voice-toggle").click()
            await asyncio.sleep(1.0)
            await page.screenshot(path=str(out / "after_hang_up.png"), full_page=True)
        seconds = recorder.now()
        video = page.video
        await context.close()
        await browser.close()
        silent = Path(await video.path()) if video else None

    audio = recorder.mix(seconds)
    result = {
        "url": args.url,
        "session": session_id,
        "seconds": seconds,
        "turns": recorder.turns,
        "clips": [{**asdict(c), "path": c.path.name} for c in recorder.clips],
        "page_errors": errors,
        "stopped": stopped,
        "call_log": log,
    }
    (out / "call.json").write_text(json.dumps(result, indent=1))
    if silent is not None:
        final = out / "voice_call.mp4"
        await asyncio.to_thread(
            subprocess.run,
            [
                imageio_ffmpeg.get_ffmpeg_exe(),
                *("-y", "-loglevel", "error", "-i", str(silent), "-i", str(audio)),
                *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(args.crf)),
                *("-r", "12", "-c:a", "aac", "-b:a", "64k", "-shortest", str(final)),
            ],
            check=True,
        )
        silent.unlink()
        print(f"video: {final} ({final.stat().st_size / 1e6:.1f} MB, {seconds:.0f} s)")
    print(f"details: {out / 'call.json'}")
    if stopped is not None:
        raise SystemExit(STOPPED)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", required=True, help="The running app, e.g. http://127.0.0.1:8000")
    parser.add_argument("--out", type=Path, required=True, help="Folder for the video and details")
    parser.add_argument("--web-fetch", action="store_true", help="Turn the Web Fetch switch on")
    parser.add_argument("--whisper", default="base.en", help="The Whisper model size")
    parser.add_argument(
        "--stall",
        type=float,
        default=STALL_SECONDS,
        help="Stop when nothing on screen changes for this many seconds",
    )
    parser.add_argument(
        "--deadline",
        type=float,
        default=None,
        help="Stop when the call has run this many seconds. The outputs are still written",
    )
    parser.add_argument("--crf", type=int, default=30, help="Video quality: lower is better")
    parser.add_argument("utterances", nargs="+", help='What the user says. "!..." interrupts')
    asyncio.run(record(parser.parse_args()))


if __name__ == "__main__":
    main()
