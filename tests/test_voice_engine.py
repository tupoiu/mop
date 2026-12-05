"""The voice engine's scheduling patterns, asserted on the trace of a scripted call.

The patterns come from `roadmap/INTENT-interactive-voice-call.md`. Every call runs on a
virtual clock, so the timestamps are exact and a 30 second call takes milliseconds.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from app.voice.engine import (
    CHAT_AGENT,
    FORK_SETTLE,
    MAX_CHAT_AGENTS,
    SHOWN_CHARS,
    SPEECH_TIMEOUT,
    START_TIMEOUT,
    SUMMARY_AGENT,
    Engine,
    Event,
    Msg,
    Reply,
    ToolCall,
    Trace,
)
from app.voice.reports import Entry, Report, ReportStore, Supersede
from tests import voice_scenario as scenario
from tests.voice_scenario import FakeUser, ScriptedReporter, Step, run_virtual


def trace() -> list[Event]:
    return run_virtual(scenario.run())


def reporter_trace() -> list[Event]:
    return run_virtual(scenario.run_with_reporter())


def first(events: list[Event], **want: object) -> Event:
    return next(e for e in events if all(e.get(k) == v for k, v in want.items()))


def test_the_run_is_deterministic() -> None:
    assert trace() == trace()


def test_text_agents_start_before_roylance_asks() -> None:
    events = trace()
    heard = first(events, actor="Roylance", role="user")
    planned = first(events, kind="plan")
    for name in ("TA1(F)", CHAT_AGENT):
        assert heard["t"] == first(events, kind="spawn", actor=name)["t"] < planned["t"]


def test_a_delegated_agent_is_a_fork_that_keeps_its_parents_chat() -> None:
    fork = first(trace(), kind="spawn", actor="TA2(F)")
    assert fork["parent"] == "TA1(F)"
    assert ("result", "pipeline.py\nwhisper.py") in [(m["role"], m["text"]) for m in fork["chat"]]


def test_reports_that_arrive_during_speech_become_one_snippet() -> None:
    events = trace()
    s1_end = first(events, kind="say_end", snippet="S1")["t"]
    reports = [e for e in events if e["actor"] == "Roylance" and e.get("role") == "report"][:3]
    s2 = first(events, kind="plan", snippet="S2")
    assert len({e["t"] for e in reports}) == 1
    assert reports[0]["t"] < s2["t"] < s1_end
    assert first(events, kind="say_start", snippet="S2")["t"] == s1_end


def test_roylance_stays_quiet_on_a_low_completeness_report() -> None:
    events = trace()
    low = first(events, actor="Roylance", completeness="low")
    after = [e for e in events if e["t"] > low["t"] and e["actor"] == "Roylance"]
    assert after[0]["text"] == "Nothing worth saying. Stays quiet."


def test_a_complete_report_is_summarised_for_speech() -> None:
    events = trace()
    complete = first(events, actor="Roylance", completeness="complete")
    assert first(events, actor=SUMMARY_AGENT, state="working")["t"] == complete["t"]
    # Roylance does not speak from the written report. It speaks the summary.
    said = [e for e in events if e["kind"] == "plan" and e["t"] >= complete["t"]]
    assert said[0]["text"] == scenario.SUMMARY
    assert said[0]["t"] > first(events, actor=SUMMARY_AGENT, completeness="spoken")["t"]


def test_the_user_can_cut_roylance_off() -> None:
    events = trace()
    cut = first(events, kind="say_cut", snippet="S3")
    assert cut["t"] == [e for e in events if e["kind"] == "user_start"][1]["t"]
    assert not [e for e in events if e["kind"] == "say_end" and e["snippet"] == "S3"]
    note = next(e for e in events if e["actor"] == "Roylance" and "interrupted" in e["text"])
    assert "The user heard only" in note["text"]
    assert scenario.SUMMARY not in note["text"]


def test_the_second_question_reuses_the_idle_agents() -> None:
    events = trace()
    second = [e for e in events if e.get("role") == "user"][1]
    later = [e for e in events if e["t"] >= second["t"]]
    assert first(later, actor="TA2(F)", role="task")["text"] == "How many files is it?"
    assert first(later, actor=CHAT_AGENT, role="task")["text"] == "How many files is it?"
    assert not [e for e in later if e["kind"] == "spawn"]
    # Roylance answers from its context before any agent reports.
    answer = first(later, kind="say_start")
    assert answer["text"] == "Two: whisper.py and pipeline.py."
    assert answer["t"] < first(later, role="report")["t"]


def test_roylance_hears_when_each_agent_starts_on_work() -> None:
    events = trace()
    notes = [e for e in events if e["actor"] == "Roylance" and e.get("role") == "info"]
    started: dict[str, float] = {}
    for e in notes:
        if "started on" in e["text"]:
            started.setdefault(e["text"], e["t"])
    for name in ("TA1(F)", CHAT_AGENT):
        assert (
            started[f"[{name} started on the user's words.]"]
            == first(events, kind="spawn", actor=name)["t"]
        )
    fork = first(events, kind="spawn", actor="TA2(F)")
    assert (
        started["[TA2(F) started on your request: Check what's in the voice folder.]"] == fork["t"]
    )


def test_work_that_starts_raises_no_alarm() -> None:
    assert not [e for e in trace() if "no text agent has started" in e["text"]]


def test_roylance_is_told_when_no_agent_starts_within_the_timeout() -> None:
    class NoFreeAgents(Engine):
        def _dispatch(self, text: str) -> None:
            self._open(text, "user")

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, engine_class=NoFreeAgents)
        await FakeUser(engine, events).say("What is the weather?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    heard = first(events, actor="Roylance", role="user")
    alarm = first(events, actor="Roylance", role="info")
    assert alarm["text"] == "[After 15 seconds, no text agent has started on the user's words.]"
    assert alarm["t"] == heard["t"] + START_TIMEOUT
    asked = [e for e in events if e["text"] == "Reads its context and decides."]
    assert asked[-1]["t"] == alarm["t"]


# --- The slow chat agent works on one task at a time ---


def test_a_busy_slow_agent_does_not_have_its_turn_interrupted_by_utterances() -> None:
    # Where the new words go instead (a queue, or a fork) is not pinned here.
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        user = FakeUser(engine, events)
        await user.say("Does this repo have a voice pipeline?")
        await asyncio.sleep(1.0)
        await user.say("How many files is it?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    second = [e for e in events if e["actor"] == "Roylance" and e.get("role") == "user"][1]
    task = first(events, actor=CHAT_AGENT, role="task")
    assert task["text"] == "Does this repo have a voice pipeline?"
    # The turn was still running when the user spoke, and it ended with its full reply.
    finished = first(events, actor=CHAT_AGENT, completeness="complete")
    assert finished["t"] > second["t"]
    # Nothing of the new words entered the turn.
    turn = events[events.index(task) : events.index(finished) + 1]
    assert not [e for e in turn if e["actor"] == CHAT_AGENT and "How many files" in e["text"]]
    # A fast agent still starts on the second utterance at once.
    fast = [e for e in events if e.get("role") == "task" and e["text"] == "How many files is it?"]
    assert fast[0]["actor"].endswith("(F)")
    assert fast[0]["t"] == second["t"]


def test_words_for_a_busy_chat_agent_go_to_a_fork_once_the_user_stops() -> None:
    # In a real call, detailed instructions waited 2.5 minutes behind an unrelated turn.
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        user = FakeUser(engine, events)
        await user.say("Does this repo have a voice pipeline?")
        await asyncio.sleep(1.0)
        await user.say("How many files is it?")
        await asyncio.sleep(0.5)
        await user.say("And how many files are tests?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    last = [e for e in events if e["actor"] == "Roylance" and e.get("role") == "user"][-1]
    chat_done = first(events, actor=CHAT_AGENT, completeness="complete")
    slow = [e for e in events if e["kind"] == "spawn" and e.get("tier") == "slow"]
    assert [e["actor"] for e in slow] == [CHAT_AGENT, f"{CHAT_AGENT}2"]
    # One fork takes both utterances, once the user has stopped, while Chat still works.
    [task] = [e for e in events if e["actor"] == f"{CHAT_AGENT}2" and e.get("role") == "task"]
    assert task["text"] == "How many files is it?\nAnd how many files are tests?"
    assert task["t"] == last["t"] + FORK_SETTLE < chat_done["t"]
    assert first(events, actor="Roylance", text=f"[{CHAT_AGENT}2 started on the user's words.]")


# --- Input from the browser ---


def test_noise_that_cut_roylance_off_lets_it_carry_on() -> None:
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        await FakeUser(engine, events).say("Does this repo have a voice pipeline?")
        await events.wait_for(lambda e: e["kind"] == "say_start" and e["snippet"] == "S2")
        await asyncio.sleep(1.0)
        engine.speech_started(heard="It has two files,")
        await asyncio.sleep(0.5)
        engine.speech_abandoned()
        await engine.settle()
        return events.events

    events = run_virtual(call())
    cut = first(events, kind="say_cut", snippet="S2")
    note = first(events, actor="Roylance", role="info", t=cut["t"])
    # The browser knows what was heard. The engine does not guess from the clock.
    assert note["text"] == '[S2 was interrupted. The user heard only: "It has two files,"]'
    carried_on = first(events, text="No words followed. Let Roylance carry on.")
    assert round(carried_on["t"] - cut["t"], 3) == 0.5
    after = [e for e in events if e["t"] >= carried_on["t"] and e["actor"] == "Roylance"]
    assert after[0]["text"] == "Reads its context and decides."


def test_noise_while_roylance_is_silent_costs_no_model_call() -> None:
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine.speech_started()
        await asyncio.sleep(0.5)
        engine.speech_abandoned()
        await engine.settle()
        return events.events

    assert [e["kind"] for e in run_virtual(call())] == ["spawn"]


def test_lost_words_are_told_to_roylance_who_answers() -> None:
    # Server speech recognition can fail. Roylance must say so, not wait in silence.
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine.speech_started()
        await asyncio.sleep(0.5)
        engine.words_lost()
        await engine.settle()
        return events.events

    events = run_virtual(call())
    note = first(events, actor="Roylance", role="info")
    assert "speech recognition failed" in note["text"]
    assert first(events, actor="Roylance", text="Reads its context and decides.")["t"] == note["t"]


def test_speech_the_server_hears_restarts_the_noise_watch() -> None:
    # Space starts the watch. The user may begin talking up to 5 s later. The server's
    # start of speech restarts the watch, so a slow transcript is not taken for noise.
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine.speech_started()
        await asyncio.sleep(4.8)
        engine.speech_continues()
        await asyncio.sleep(29.0)
        engine.speech_abandoned()
        await engine.settle()
        return events.events

    events = run_virtual(call())
    assert not [e for e in events if "Treat it as noise" in e["text"]]


def test_speech_continues_starts_no_watch_when_none_runs() -> None:
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine.speech_continues()
        await asyncio.sleep(40.0)
        await engine.settle()
        return events.events

    assert [e["kind"] for e in run_virtual(call())] == ["spawn"]


def test_an_utterance_with_no_speech_start_still_stops_the_speech() -> None:
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        await FakeUser(engine, events).say("Does this repo have a voice pipeline?")
        await events.wait_for(lambda e: e["kind"] == "say_start")
        await asyncio.sleep(1.0)
        engine.utterance("How many files is it?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    cut = first(events, kind="say_cut", snippet="S1")
    assert (
        first(events, actor="Roylance", role="user", text="How many files is it?")["t"]
        == (cut["t"])
    )


def test_speech_that_never_ends_is_treated_as_noise() -> None:
    """The page's utterance was lost. The call must not stay silent for good."""

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        await FakeUser(engine, events).say("Does this repo have a voice pipeline?")
        await events.wait_for(lambda e: e["kind"] == "say_start" and e["snippet"] == "S2")
        engine.speech_started()
        await engine.settle()
        return events.events

    events = run_virtual(call())
    cut = first(events, kind="say_cut", snippet="S2")
    gave_up = first(events, actor="Engine", sub="cancel", t=round(cut["t"] + SPEECH_TIMEOUT, 3))
    assert "Treat it as noise" in gave_up["text"]
    # Roylance speaks again, and the summary of Chat's reply still arrives.
    said = [e["text"] for e in events if e["kind"] == "say_start" and e["t"] >= gave_up["t"]]
    assert scenario.SUMMARY in said


def test_repeated_speech_starts_keep_a_long_utterance_alive() -> None:
    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine.speech_started()
        for _ in range(5):
            await asyncio.sleep(10)
            engine.speech_started()
        engine.utterance("How many files is it?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    assert not [e for e in events if "Treat it as noise" in e["text"]]
    assert first(events, actor="Roylance", role="user")["t"] == 50.0


def test_an_utterance_during_planning_with_no_speech_start_still_gets_a_reply() -> None:
    quiet: dict[str, list[Step]] = {"hello": [], "voice folder": []}

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, fast_scripts=quiet, slow_scripts=quiet)
        engine.utterance("hello")
        await asyncio.sleep(0.1)
        engine.utterance("Does this repo have a voice pipeline? hello")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    assert first(events, kind="say_start")["text"].startswith("Yep, there's a voice folder.")


def test_a_failed_voice_call_does_not_lose_what_arrived_during_it() -> None:
    class FailsOnce:
        def __init__(self) -> None:
            self.calls = 0

        async def respond(self, context: list[Msg]) -> Reply:
            self.calls += 1
            await asyncio.sleep(1.0)
            if self.calls == 1:
                raise RuntimeError("model down")
            return scenario.roylance(context)

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine._voice_model = FailsOnce()
        await FakeUser(engine, events).say("How many files is it?")
        await asyncio.sleep(60)
        return events.events

    events = run_virtual(call())
    assert first(events, actor="Engine", kind="error")["text"] == "RuntimeError: model down"
    # The fast agent's report came in during the failed call. It is still spoken.
    assert first(events, kind="say_start")["text"].startswith("pipeline.py is 20 lines")


def test_verdicts_that_cross_or_point_backwards_hide_nothing_twice() -> None:
    def judge(new: Entry, old: Entry) -> Supersede | None:
        return None

    class Crossed(ScriptedReporter):
        async def review(self, new: list[Entry], store: list[Entry], seen: list[Msg]) -> Any:
            await asyncio.sleep(0.1)
            if len(store) < 2:
                return []
            return [Supersede(0, 1, "a"), Supersede(1, 0, "backwards"), Supersede(0, 99, "none")]

    async def call() -> Engine:
        events = Trace()
        engine = scenario.build(
            events, scenario.FAST_SCRIPTS_TWO_REPORTS, reporter=Crossed(judge, 0.1)
        )
        await FakeUser(engine, events).say("Does this repo have a voice pipeline?")
        await engine.settle()
        return engine

    entries = run_virtual(call()).reports.everything()
    assert entries[0].superseded_by == 1
    assert not entries[1].hidden


def test_roylance_is_told_when_an_agent_looked_and_found_nothing() -> None:
    empty = {"how many files": [Step(0.3, ToolCall("ls repo/voice"))]}

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, fast_scripts=empty)
        await FakeUser(engine, events).say("How many files is it?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    note = first(events, actor="Roylance", text="[TA1(F) finished and found nothing to report.]")
    assert note["t"] == first(events, actor="TA1(F)", kind="state", state="idle")["t"]


# --- Failures do not end the call ---


def test_a_failed_text_agent_goes_idle_and_the_call_goes_on() -> None:
    class Broken:
        async def step(self, chat: list[Msg]) -> None:
            await asyncio.sleep(0.2)
            raise RuntimeError("model down")

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        engine._text_models["fast"] = Broken()
        await FakeUser(engine, events).say("How many files is it?")
        await asyncio.sleep(10)
        return events.events

    events = run_virtual(call())
    error = first(events, actor="Engine", kind="error")
    assert error["text"] == "RuntimeError: model down"
    assert first(events, actor="TA1(F)", kind="state", state="idle")["t"] == error["t"]
    # The slow agent's answer is still spoken.
    assert first(events, kind="say_start")["text"] == "The folder holds two files."


def test_closing_the_call_stops_every_agent() -> None:
    async def call() -> tuple[int, int]:
        events = Trace()
        engine = scenario.build(events)
        await FakeUser(engine, events).say("Does this repo have a voice pipeline?")
        await asyncio.sleep(1.0)
        engine.close()
        count = len(events.events)
        await asyncio.sleep(60)
        return count, len(events.events)

    before, after = run_virtual(call())
    assert before == after


# --- The report store and the reporter ---


def test_the_store_keeps_every_report_and_hands_each_one_over_once() -> None:
    store = ReportStore()
    store.file("TA1(F)", Report("a"), at=1.0)
    store.file("TA2(S)", Report("b", "low"), at=2.0)
    assert [e.report.text for e in store.take()] == ["a", "b"]
    assert store.take() == []
    assert len(store.everything()) == 2
    assert store.everything()[0] == Entry(0, "TA1(F)", 1.0, Report("a"), shown=True)


def test_superseded_and_contradicted_reports_are_hidden_but_kept() -> None:
    store = ReportStore()
    partial = store.file("TA2(S)", Report("partial", "low"), at=1.0)
    wrong = store.file("TA1(F)", Report("there is no voice folder"), at=2.0)
    store.show(wrong.id)
    full = store.file("TA2(S)", Report("full", "complete"), at=3.0)
    store.supersede(partial.id, by=full.id)
    store.contradict(wrong.id, by=full.id)
    assert [e.id for e in store.visible()] == [full.id]
    assert [e.id for e in store.pending()] == [full.id]
    assert len(store.everything()) == 3


def test_a_report_superseded_while_held_never_reaches_roylance() -> None:
    events = reporter_trace()
    count = first(events, actor="TA1(F)", filed=0)
    hidden = first(events, kind="supersede", entry=0)
    delivered = first(events, actor="Roylance", role="report")
    assert count["t"] < hidden["t"] < delivered["t"]
    assert not [e for e in events if e["kind"] != "supersede" and e.get("entry") == 0]
    said = first(events, kind="plan", snippet="S2")["text"]
    assert said.count("two files") == 1


def test_a_complete_report_replaces_the_reports_it_covers_in_roylances_context() -> None:
    events = reporter_trace()
    complete = first(events, completeness="complete")
    covered = [
        e["entry"] for e in events if e["kind"] == "supersede" and e["by"] == complete["filed"]
    ]
    assert covered == [1, 2, 3]
    # The engine gave the reporter time before it rebuilt the context.
    rebuilt = first(events, actor="Roylance", kind="context")
    assert rebuilt["t"] == complete["t"] + 0.5
    assert not [m for m in rebuilt["chat"] if m["report_id"] is not None]
    shown = first(events, actor="Roylance", completeness="complete")
    assert (shown["entry"], shown["t"]) == (complete["filed"], rebuilt["t"])


def test_no_report_waits_for_the_reporter() -> None:
    def handovers(events: list[Event]) -> list[float]:
        return [
            e["t"]
            for e in events
            if e["actor"] == "Roylance" and e.get("completeness") in ("low", "specific")
        ]

    plain = run_virtual(scenario.run(scenario.FAST_SCRIPTS_TWO_REPORTS))
    assert set(handovers(reporter_trace())) <= set(handovers(plain))


def test_roylance_is_told_when_a_report_it_saw_was_wrong() -> None:
    def judge(new: Entry, old: Entry) -> Supersede | None:
        if new.report.completeness == "complete" and "Files in repo/voice" in old.report.text:
            return Supersede(old.id, new.id, "The folder holds three files.", wrong=True)
        return None

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, reporter=ScriptedReporter(judge, latency=0.5))
        await FakeUser(engine, events).say("Does this repo have a voice pipeline?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    verdict = first(events, kind="contradict", entry=0)
    note = first(events, actor="Roylance", role="info", t=verdict["t"])
    assert note["text"].startswith(
        '[The report "Files in repo/voice: pipeline.py, whisper.py." from TA1(F) was wrong. '
        f"{CHAT_AGENT} corrects it: Report: the voice pipeline"
    )
    said = [e["text"] for e in events if e["kind"] == "plan" and e["t"] >= verdict["t"]]
    assert said[0].endswith("Sorry, I had that wrong.")


def test_a_long_report_is_cut_in_roylances_context() -> None:
    long = "word " * 2000
    slow = {**scenario.SLOW_SCRIPTS, "how many files": [Step(1.0, Report(long, "complete"))]}

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, slow_scripts=slow)
        await FakeUser(engine, events).say("How many files is it?")
        await engine.settle()
        return events.events

    shown = first(run_virtual(call()), actor="Roylance", completeness="complete")
    assert len(shown["text"]) < SHOWN_CHARS + 100
    assert shown["text"].endswith(f"[cut: {len(long) - SHOWN_CHARS} more characters]")


def test_a_fast_agent_cannot_file_a_complete_report() -> None:
    fast = {"how many files": [Step(0.2, Report("Two files.", "complete"))]}

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, fast_scripts=fast)
        await FakeUser(engine, events).say("How many files is it?")
        await engine.settle()
        return events.events

    filed = first(run_virtual(call()), actor="TA1(F)", role="report")
    assert filed["completeness"] == "specific"


def test_a_fast_agent_stops_after_its_last_report() -> None:
    fast = {
        "how many files": [
            Step(0.2, Report("Two files.", last=True)),
            Step(0.2, Report("Two files, again.")),
        ]
    }

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events, fast_scripts=fast)
        await FakeUser(engine, events).say("How many files is it?")
        await engine.settle()
        return events.events

    filed = [
        e for e in run_virtual(call()) if e.get("actor") == "TA1(F)" and e.get("role") == "report"
    ]
    assert [e["text"] for e in filed] == ["Two files."]


def test_words_that_look_like_an_engine_task_still_reach_the_chat_agent() -> None:
    words = "Summarise your report for speech. How many files is it?"

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(events)
        await FakeUser(engine, events).say(words)
        await engine.settle()
        return events.events

    events = run_virtual(call())
    assert first(events, actor=CHAT_AGENT, role="task")["text"] == words
    assert first(events, actor=CHAT_AGENT, completeness="complete")["text"] == scenario.FILES_REPORT


def test_the_voice_model_decides_alone_when_it_has_nothing_to_delegate() -> None:
    assert scenario.roylance([Msg("user", "hello")]) == Reply()


# --- Random calls: the rules hold whatever the user does ---


def _random_call(seed: int) -> list[Event]:
    """A user who talks, coughs and cuts in at random moments, then goes quiet."""
    rng = random.Random(seed)
    phrases = ["Does this repo have a voice pipeline?", "How many files is it?"]

    async def call() -> list[Event]:
        events = Trace()
        engine = scenario.build(
            events,
            scenario.FAST_SCRIPTS_TWO_REPORTS,
            reporter=ScriptedReporter(scenario.covers, latency=rng.choice([0.1, 0.5, 3.0])),
        )
        for _ in range(rng.randint(1, 6)):
            await asyncio.sleep(rng.choice([0.0, 0.1, 0.4, 1.0, 2.5, 6.0, 20.0]))
            action = rng.random()
            if action < 0.5:
                engine.speech_started(heard=rng.choice([None, "It has"]))
                await asyncio.sleep(rng.choice([0.0, 0.3, 2.0]))
                engine.utterance(rng.choice(phrases))
            elif action < 0.7:
                engine.utterance(rng.choice(phrases))
            elif action < 0.9:
                engine.speech_started()
                await asyncio.sleep(rng.choice([0.0, 0.5]))
                engine.speech_abandoned()
            else:
                engine.speech_abandoned()
        await engine.settle()
        assert not engine._queue
        assert not engine.reports.pending()
        assert not engine._slow_backlog
        assert all(not agent.busy for agent in engine.agents.values())
        return events.events

    return run_virtual(call())


@pytest.mark.parametrize("seed", range(150))
def test_any_call_settles_with_nothing_left_over(seed: int) -> None:
    events = _random_call(seed)
    assert not [e for e in events if e["kind"] == "error"]

    # Roylance says one snippet at a time, and never while the user speaks.
    speaking: str | None = None
    for event in events:
        if event["kind"] == "say_start":
            assert speaking is None, f"{event['snippet']} started over {speaking}"
            speaking = event["snippet"]
        elif event["kind"] in ("say_end", "say_cut"):
            assert speaking == event["snippet"]
            speaking = None
    assert speaking is None

    # Every utterance reaches a chat agent (Chat or a fork) exactly once, in order.
    chats = {e["actor"] for e in events if e["kind"] == "spawn" and e.get("tier") == "slow"}
    assert len(chats) <= MAX_CHAT_AGENTS
    heard = [e["text"] for e in events if e["actor"] == "Roylance" and e.get("role") == "user"]
    tasks = [e["text"] for e in events if e["actor"] in chats and e.get("role") == "task"]
    assert "\n".join(tasks).split("\n") == heard if heard else not tasks

    # A chat agent never has two tasks at once.
    busy: set[str] = set()
    for event in events:
        if event["actor"] not in chats:
            continue
        if event.get("role") == "task":
            assert event["actor"] not in busy
            busy.add(event["actor"])
        elif event["kind"] == "state" and event.get("state") == "idle":
            busy.discard(event["actor"])

    # A report hidden before Roylance saw it is never shown to it.
    shown = {e["entry"] for e in events if e["actor"] == "Roylance" and e.get("role") == "report"}
    for verdict in (e for e in events if e["kind"] in ("supersede", "contradict")):
        if "Roylance never sees it." in verdict["text"]:
            assert verdict["entry"] not in shown


def test_a_new_line_replaces_lines_still_waiting_to_be_spoken() -> None:
    # Seen in a recorded call: three lines queued behind a long one each said the same facts.
    contexts: list[list[Msg]] = []

    def policy(context: list[Msg]) -> Reply:
        contexts.append(list(context))
        last = context[-1]
        if not any(m.role in ("assistant", "queued") for m in context):
            return Reply("Looking that up. " + "This first line is long. " * 6)
        if last.role == "report":
            return Reply("Heard: " + last.text.rsplit(": ", 1)[-1])
        return Reply(None)

    fast = {
        "how many files": [
            Step(0.5, Report("Two files.")),
            Step(3.0, Report("Both are Python.")),
        ]
    }

    async def call() -> list[Event]:
        events = Trace()
        engine = Engine(
            events,
            scenario.ClockSpeaker(),
            scenario.ScriptedVoiceModel(policy, latency=0.3),
            {
                "fast": scenario.ScriptedTextModel(fast),
                "slow": scenario.ScriptedTextModel(scenario.SLOW_SCRIPTS),
            },
            scenario.ScriptedTools(scenario.TOOL_RESULTS, latency=0.05),
            scenario.BASE_CONTEXT,
            None,
            scenario.ScriptedSummariser(latency=2.6),
        )
        await FakeUser(engine, events).say("How many files is it?")
        await engine.settle()
        return events.events

    events = run_virtual(call())
    spoken = [e["text"] for e in events if e.get("kind") == "say_start"]
    assert "Heard: Two files." not in spoken
    notes = [e["text"] for e in events if e.get("role") == "info"]
    assert any(n.startswith("[S2 was replaced by S3") for n in notes)
    # The second report's decision saw the first line as queued, not as said.
    second = next(c for c in contexts if any(m.text.endswith("Both are Python.") for m in c))
    assert [m.text for m in second if m.role == "queued"] == ["Heard: Two files."]
