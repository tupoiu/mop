"""Scripted stand-ins for a voice call, and the call from the intent doc.

The engine runs against these on a virtual clock: time stands still while tasks
run, and jumps to the next timer when every task waits.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from app.voice.engine import Engine, Event, Msg, Reply, Reporter, ToolCall, Trace
from app.voice.reports import Entry, Report, Supersede

T = TypeVar("T")
Action = ToolCall | Report


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        super().__init__()
        self._now = 0.0
        real_select = self._selector.select

        def select(timeout: float | None = None) -> Any:
            events = real_select(0)
            if not events and timeout:
                self._now += timeout
            return events

        self._selector.select = select  # type: ignore[method-assign]

    def time(self) -> float:
        return self._now


def run_virtual(main: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine to completion on a fresh virtual-time loop."""
    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        return runner.run(main)


@dataclass(frozen=True)
class Step:
    """One scripted model turn: think for a while, then act."""

    think: float
    action: Action | Callable[[list[Msg]], Action]


class ScriptedVoiceModel:
    def __init__(self, policy: Callable[[list[Msg]], Reply], latency: float) -> None:
        self._policy = policy
        self._latency = latency

    async def respond(self, context: list[Msg]) -> Reply:
        seen = list(context)
        await asyncio.sleep(self._latency)
        return self._policy(seen)


class ScriptedTextModel:
    """The script is chosen by a keyword in the task. The position in it is the
    number of actions the agent has taken since the task arrived."""

    def __init__(self, scripts: dict[str, list[Step]]) -> None:
        self._scripts = scripts

    async def step(self, chat: list[Msg]) -> Action | None:
        task_at = max(i for i, m in enumerate(chat) if m.role == "task")
        task = chat[task_at].text.lower()
        script = next(steps for key, steps in self._scripts.items() if key in task)
        done = sum(1 for m in chat[task_at:] if m.role in ("tool", "report"))
        if done >= len(script):
            return None
        step = script[done]
        await asyncio.sleep(step.think)
        return step.action(chat) if callable(step.action) else step.action


class ScriptedReporter:
    def __init__(self, judge: Callable[[Entry, Entry], Supersede | None], latency: float) -> None:
        self._judge = judge
        self._latency = latency

    async def review(
        self, new: list[Entry], store: list[Entry], seen: list[Msg]
    ) -> list[Supersede]:
        await asyncio.sleep(self._latency)
        return [
            verdict
            for entry in new
            for old in store
            if old.id < entry.id and not old.hidden and (verdict := self._judge(entry, old))
        ]


class ScriptedTools:
    def __init__(self, results: dict[str, str], latency: float) -> None:
        self._results = results
        self._latency = latency

    async def run(self, command: str) -> str:
        await asyncio.sleep(self._latency)
        return self._results.get(command, "error: no such command")


class ClockSpeaker:
    """Speech takes its estimated length, on the loop's clock."""

    def seconds(self, text: str) -> float:
        return round(0.3 + 0.065 * len(text), 3)

    async def say(self, snippet: str, text: str) -> None:
        await asyncio.sleep(self.seconds(text))


class FakeUser:
    """A fake input stream. The user speaks for the length of the words, then they arrive."""

    def __init__(self, engine: Engine, trace: Trace) -> None:
        self._engine = engine
        self._trace = trace

    async def say(self, text: str) -> None:
        self._trace.emit("User", "user_start", text)
        self._engine.speech_started()
        await asyncio.sleep(ClockSpeaker().seconds(text))
        self._trace.emit("User", "user_end", "The user stops speaking.")
        self._engine.utterance(text)


# --- The call: "Does this repo have a voice pipeline?" ---

BASE_CONTEXT = [
    Msg("system", "You are on a voice call about the repo at ./repo."),
    Msg("tool", "ls repo"),
    Msg("result", "pyproject.toml\ntext/\nvoice/"),
]

TOOL_RESULTS = {
    "ls repo/voice": "pipeline.py\nwhisper.py",
    "wc -l repo/voice/pipeline.py repo/voice/whisper.py": (
        "20 repo/voice/pipeline.py\n9 repo/voice/whisper.py"
    ),
}

COMPLETE_REPORT = "Report: the voice pipeline in ./repo\n\n" + "It records, transcribes. " * 20
SUMMARY = (
    "Yes, there's a working voice pipeline. pipeline.py records from the microphone, "
    "transcribes with Whisper, asks the chat model, and speaks the reply. "
    "It only uses chat.py from the text side. Two gaps: speech output just shells out "
    "to the system say command, and nothing tests it."
)
FILES_REPORT = "Report: the voice folder holds two files, pipeline.py and whisper.py."

# What Roylance says when a report that contains the key arrives.
SPOKEN = {
    "holds 2 Python files": "It has two files.",
    "Files in repo/voice": "It has two files, pipeline.py and whisper.py.",
    "whisper.py imports whisper": "It uses OpenAI Whisper.",
    "pipeline.py defines": "The pipeline records, transcribes, and speaks.",
    "was wrong": "Sorry, I had that wrong.",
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
    heard = [m.text for m in new if m.role in ("report", "info")]
    parts = [line for key, line in SPOKEN.items() if any(key in r for r in heard)]
    parts += [r.split("To say: ", 1)[1] for r in heard if "To say: " in r]
    return Reply(say=" ".join(parts) or None)


def _line_counts(chat: list[Msg]) -> Report:
    counts = [line.split() for line in chat[-1].text.splitlines()]
    spoken = " and ".join(f"{path.rsplit('/', 1)[1]} is {count} lines" for count, path in counts)
    return Report(f"To say: {spoken}.", "spoken")


class ScriptedSummariser:
    def __init__(self, latency: float) -> None:
        self._latency = latency

    async def summarise(self, report: str, recent: list[Msg]) -> Report | None:
        await asyncio.sleep(self._latency)
        spoken = SUMMARY if report == COMPLETE_REPORT else "The folder holds two files."
        return Report(f"To say: {spoken}", "spoken")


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

# TA1(F) reports twice: a quick count, then the named files with the Whisper import.
FAST_SCRIPTS_TWO_REPORTS = {
    **FAST_SCRIPTS,
    "voice pipeline": [
        Step(0.2, ToolCall("ls repo/voice")),
        Step(0.25, Report("repo/voice holds 2 Python files.")),
        Step(0.25, ToolCall("head -n 3 repo/voice/pipeline.py")),
        Step(0.3, ToolCall("head -n 3 repo/voice/whisper.py")),
        Step(
            0.25,
            Report(
                "Files in repo/voice: pipeline.py, whisper.py. "
                "whisper.py imports whisper, the openai-whisper package."
            ),
        ),
    ],
}

SLOW_SCRIPTS = {
    "voice pipeline": [
        Step(1.5, ToolCall("cat repo/pyproject.toml")),
        Step(1.5, ToolCall("ls repo/voice")),
        Step(1.5, ToolCall("cat repo/voice/pipeline.py")),
        Step(1.2, Report("Partial. There is a voice package. Completeness: low.", "low")),
        Step(1.5, ToolCall("cat repo/voice/whisper.py")),
        Step(1.5, ToolCall("cat repo/text/chat.py")),
        Step(1.5, ToolCall("grep -n voice repo/text")),
        Step(2.0, Report(COMPLETE_REPORT, "complete")),
    ],
    "how many files": [Step(2.0, Report(FILES_REPORT, "complete"))],
}


def covers(new: Entry, old: Entry) -> Supersede | None:
    """The scripted reporter's rules."""
    why = None
    if new.report.completeness == "complete" and old.report.completeness in ("low", "specific"):
        why = "The complete report covers it."
    if "Files in repo/voice:" in new.report.text and "holds 2 Python files" in old.report.text:
        why = "The new report names the files. The old one only counts them."
    return Supersede(old.id, new.id, why) if why else None


def build(
    trace: Trace,
    fast_scripts: dict[str, list[Step]] = FAST_SCRIPTS,
    slow_scripts: dict[str, list[Step]] = SLOW_SCRIPTS,
    reporter: Reporter | None = None,
    engine_class: type[Engine] = Engine,
) -> Engine:
    return engine_class(
        trace,
        ClockSpeaker(),
        ScriptedVoiceModel(roylance, latency=0.3),
        {"fast": ScriptedTextModel(fast_scripts), "slow": ScriptedTextModel(slow_scripts)},
        ScriptedTools(TOOL_RESULTS, latency=0.05),
        BASE_CONTEXT,
        reporter,
        ScriptedSummariser(latency=2.6),
    )


async def run(
    fast_scripts: dict[str, list[Step]] = FAST_SCRIPTS, reporter: Reporter | None = None
) -> list[Event]:
    """The whole call. The user cuts in on the long summary a few seconds in."""
    trace = Trace()
    engine = build(trace, fast_scripts, reporter=reporter)
    user = FakeUser(engine, trace)

    await user.say("Does this repo have a voice pipeline?")
    await trace.wait_for(lambda e: e["kind"] == "say_start" and e["text"].startswith("Yes, there"))
    await asyncio.sleep(3.2)
    await user.say("How many files is it?")
    await engine.settle()
    return trace.events


async def run_with_reporter() -> list[Event]:
    return await run(FAST_SCRIPTS_TWO_REPORTS, ScriptedReporter(covers, latency=0.5))
