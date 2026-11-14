"""Scenario 1 from the intent doc: "Does this repo have a voice pipeline?"."""

from __future__ import annotations

import asyncio

from .engine import Engine, Event, Msg, Reply, Report, Reporter, Speaker, ToolCall, Trace
from .fakes import RepoTools, ScriptedTextModel, ScriptedVoiceModel, Step

SLUG = "roylance-call-debugger"
TITLE = "Roylance call debugger"
LEDE = (
    "A mocked voice call, replayed one event at a time. The user asks <q>Does this repo have a "
    "voice pipeline?</q> and Roylance answers out loud while text agents dig behind it. "
    "The agents are scripted. The scheduling is a real engine that ran on a virtual clock. "
    "Press Play to hear it, or step."
)
REPO = {
    "repo/pyproject.toml": """\
[project]
name = "assistant"
dependencies = [
    "httpx",
    "openai-whisper",
    "sounddevice",
]
""",
    "repo/text/chat.py": '''\
"""Text chat with the model."""

import httpx


def reply(text: str) -> str:
    response = httpx.post(MODEL_URL, json={"prompt": text})
    return response.json()["text"]
''',
    "repo/text/tools.py": '''\
"""Tools the text chat can call."""


def search(query: str) -> list[str]:
    return []
''',
    "repo/voice/whisper.py": '''\
"""Speech to text."""

import whisper

_model = whisper.load_model("base")


def transcribe(audio) -> str:
    return _model.transcribe(audio)["text"]
''',
    "repo/voice/pipeline.py": '''\
"""Run one voice turn."""

import subprocess

import sounddevice

from text.chat import reply
from voice.whisper import transcribe


def record(seconds: float = 5.0):
    return sounddevice.rec(int(seconds * 16000), samplerate=16000, channels=1)


def speak(text: str) -> None:
    subprocess.run(["say", text], check=True)


def run_turn() -> None:
    speak(reply(transcribe(record())))
''',
}

BASE_CONTEXT = [
    Msg("system", "You are on a voice call about the repo at ./repo."),
    Msg("tool", "ls repo"),
    Msg("result", "pyproject.toml\ntext/\nvoice/"),
]

COMPLETE_REPORT = """\
Report: the voice pipeline in ./repo

Summary. The repo has a working, minimal voice pipeline. It handles one spoken turn at a \
time: it records five seconds from the microphone, transcribes the audio locally, sends the \
text to the same chat function the text interface uses, and reads the reply aloud.

How it fits together. All of it lives in repo/voice, which holds two files. pipeline.py is \
the entry point. Its run_turn() function chains record(), transcribe(), text.chat.reply() \
and speak(). whisper.py loads the openai-whisper "base" model once at import time and \
exposes transcribe(). pyproject.toml declares openai-whisper and sounddevice, so the \
dependencies are accounted for. The only link to the text side is reply() in text/chat.py. \
Voice does not use text/tools.py, so a spoken request cannot trigger a search.

Gaps. Recording is a fixed five seconds, so nothing detects when the user stops talking and \
the user cannot interrupt. Speech output shells out to the macOS `say` command, which fails \
on Linux. Nothing loops: run_turn() handles one exchange and returns. No tests cover \
anything under repo/voice.

Confidence. High. I read every file in repo/voice and repo/text, and pyproject.toml."""

SUMMARY = (
    "Yes, there's a working voice pipeline. pipeline.py records from the microphone, "
    "transcribes with Whisper, asks the chat model, and speaks the reply. "
    "It only uses chat.py from the text side. Two gaps: speech output just shells out "
    "to the system say command, and nothing tests it."
)

# What Roylance says when a report that contains the key arrives.
SPOKEN = {
    "holds 2 Python files": "It has two files.",
    "Files in repo/voice": "It has two files, pipeline.py and whisper.py.",
    "whisper.py imports whisper": "It uses OpenAI Whisper.",
    "pipeline.py defines": "The pipeline records, transcribes, and speaks.",
}


def roylance(context: list[Msg]) -> Reply:
    """The scripted voice model. It answers from what is new since it last spoke."""
    spoke_at = max((i for i, m in enumerate(context) if m.role == "assistant"), default=-1)
    new = context[spoke_at + 1 :]
    known = " ".join(m.text for m in context)
    for msg in new:
        if msg.role != "user":
            continue
        question = msg.text.lower()
        if "voice pipeline" in question and "voice/" in known:
            return Reply(
                say="Yep, there's a voice folder. Checking what's in it.",
                delegate="Check what's in the voice folder.",
            )
        if "how many files" in question and "Report: the voice pipeline" in known:
            return Reply(say="Two: whisper.py and pipeline.py.")
    reports = [m.text for m in new if m.role == "report"]
    parts = [line for key, line in SPOKEN.items() if any(key in r for r in reports)]
    parts += [r.split("To say: ", 1)[1] for r in reports if "To say: " in r]
    return Reply(say=" ".join(parts) or None)


def _line_counts(chat: list[Msg]) -> Report:
    counts = [line.split() for line in chat[-1].text.splitlines()]
    spoken = " and ".join(f"{path.rsplit('/', 1)[1]} is {count} lines" for count, path in counts)
    return Report(f"To say: {spoken}.", "spoken")


FAST_SCRIPTS = {
    "voice pipeline": [
        Step(0.2, ToolCall("ls repo/voice")),
        Step(0.25, Report("Files in repo/voice: pipeline.py, whisper.py.")),
        Step(0.25, ToolCall("head -n 3 repo/voice/pipeline.py")),
        Step(0.3, ToolCall("head -n 3 repo/voice/whisper.py")),
        Step(0.25, Report("whisper.py imports whisper. That is the openai-whisper package.")),
    ],
    "voice folder": [
        Step(0.3, ToolCall('grep -n "^def " repo/voice/pipeline.py')),
        Step(0.3, Report("pipeline.py defines record(), speak() and run_turn().")),
    ],
    "how many files": [
        Step(0.3, ToolCall("wc -l repo/voice/pipeline.py repo/voice/whisper.py")),
        Step(0.25, _line_counts),
    ],
}

SLOW_SCRIPTS = {
    "summarise": [Step(2.6, Report(f"To say: {SUMMARY}", "spoken"))],
    "voice pipeline": [
        Step(1.5, ToolCall("cat repo/pyproject.toml")),
        Step(1.5, ToolCall("ls repo/voice")),
        Step(1.5, ToolCall("cat repo/voice/pipeline.py")),
        Step(
            1.2,
            Report(
                "Partial. There is a voice package and pyproject.toml declares openai-whisper. "
                "I have not traced how it connects to the chat code. Completeness: low.",
                "low",
            ),
        ),
        Step(1.5, ToolCall("cat repo/voice/whisper.py")),
        Step(1.5, ToolCall("cat repo/text/chat.py")),
        Step(1.5, ToolCall("grep -n voice repo/text")),
        Step(2.0, Report(COMPLETE_REPORT, "complete")),
    ],
}


class FakeUser:
    """A fake input stream. It streams an utterance into the engine word by word."""

    def __init__(self, engine: Engine, trace: Trace, speaker: Speaker) -> None:
        self._engine = engine
        self._trace = trace
        self._speaker = speaker

    async def say(self, text: str) -> None:
        clip = self._speaker.clip("user", text)
        words = text.split()
        self._trace.emit("User", "user_start", text, clip=clip.id, dur=clip.seconds)
        self._engine.speech_started()
        for word in words:
            await asyncio.sleep(clip.seconds / len(words))
            self._engine.word(word)
        self._trace.emit("User", "user_end", "The user stops speaking.")
        self._engine.utterance_end()


async def run(
    speaker: Speaker,
    fast_scripts: dict[str, list[Step]] = FAST_SCRIPTS,
    reporter: Reporter | None = None,
) -> list[Event]:
    trace = Trace()
    engine = Engine(
        trace,
        speaker,
        ScriptedVoiceModel(roylance, latency=0.3),
        {"fast": ScriptedTextModel(fast_scripts), "slow": ScriptedTextModel(SLOW_SCRIPTS)},
        RepoTools(REPO, latency=0.05),
        BASE_CONTEXT,
        reporter,
    )
    user = FakeUser(engine, trace, speaker)

    await user.say("Does this repo have a voice pipeline?")
    # The user interrupts the long summary a few seconds in.
    await trace.wait_for(lambda e: e["kind"] == "say_start" and e["snippet"] == "S3")
    await asyncio.sleep(3.2)
    await user.say("How many files is it?")
    await engine.settle()
    return trace.events
