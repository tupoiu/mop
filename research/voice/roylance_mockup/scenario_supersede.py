"""Scenario 2: the same call, with a reporter that supersedes reports in the store."""

from __future__ import annotations

from . import scenario
from .engine import Event, Report, Speaker, ToolCall
from .fakes import ScriptedReporter, Step
from .reports import Entry

SLUG = "roylance-report-store"
TITLE = "Roylance report store"
LEDE = (
    "The same mocked call, now with a report store and a reporter. Every report a text agent "
    "makes is filed in the store. The reporter runs beside the call and hides reports that a "
    "later one covers. Watch one report get hidden before Roylance ever sees it, and three "
    "more left out when the engine builds Roylance 2. Press Play to hear it, or step."
)
# TA1(F) now reports twice: a quick count, then the named files with the Whisper import.
FAST_SCRIPTS = {
    **scenario.FAST_SCRIPTS,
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


def covers(new: Entry, old: Entry) -> str | None:
    """The scripted reporter's rules. Return why `new` makes `old` redundant."""
    if new.report.completeness == "complete" and old.report.completeness in ("low", "specific"):
        return "The complete report covers it."
    if "Files in repo/voice:" in new.report.text and "holds 2 Python files" in old.report.text:
        return "The new report names the files. The old one only counts them."
    return None


async def run(speaker: Speaker) -> list[Event]:
    return await scenario.run(speaker, FAST_SCRIPTS, ScriptedReporter(covers, latency=0.5))
