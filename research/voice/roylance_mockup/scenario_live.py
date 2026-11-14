"""Scenario 3: the same call with real models. Nothing the agents do is scripted."""

from __future__ import annotations

import asyncio
from pathlib import Path

from . import scenario
from .engine import Engine, Event, Speaker, Trace
from .fakes import RepoTools
from .live import (
    FAST_SYSTEM,
    REPORTER_SYSTEM,
    SLOW_SYSTEM,
    VOICE_SYSTEM,
    LiveReporter,
    LiveTextModel,
    LiveVoiceModel,
    Recorder,
    claude_cli,
)

SLUG = "roylance-live-models"
TITLE = "Roylance live models"
LEDE = (
    "The same engine and the same call, but every agent is a real model. Roylance, the "
    "reporter and the fast text agents are Claude Haiku. The slow text agent is Claude Opus. "
    "Each model's real latency is replayed on the virtual clock. Only the user and the "
    "five-file repo are scripted. Press Play to hear it, or step."
)

RECORDINGS = Path(__file__).parent / "recordings" / "scenario_live.json"


async def run(speaker: Speaker) -> list[Event]:
    recorder = Recorder(RECORDINGS)
    trace = Trace()
    engine = Engine(
        trace,
        speaker,
        LiveVoiceModel(recorder, claude_cli, "haiku", VOICE_SYSTEM),
        {
            "fast": LiveTextModel(recorder, claude_cli, "haiku", FAST_SYSTEM, limit=7),
            "slow": LiveTextModel(recorder, claude_cli, "opus", SLOW_SYSTEM, limit=14),
        },
        RepoTools(scenario.REPO, latency=0.05),
        scenario.BASE_CONTEXT,
        LiveReporter(recorder, claude_cli, "haiku", REPORTER_SYSTEM),
    )
    user = scenario.FakeUser(engine, trace, speaker)

    await user.say("Does this repo have a voice pipeline?")

    # The user cuts in on the first thing Roylance says after the complete report is filed.
    async def next_speech_after_the_complete_report() -> float:
        await trace.wait_for(lambda e: e.get("completeness") == "complete" and "filed" in e)
        started = await trace.wait_for(lambda e: e["kind"] == "say_start")
        return float(started["dur"])

    speech = asyncio.ensure_future(next_speech_after_the_complete_report())
    settled = asyncio.ensure_future(engine.settle())
    await asyncio.wait([speech, settled], return_when=asyncio.FIRST_COMPLETED)
    if speech.done():
        settled.cancel()
        await asyncio.sleep(min(3.2, speech.result() / 2))
    else:
        speech.cancel()
    await user.say("How many files is it?")
    await engine.settle()
    return trace.events
