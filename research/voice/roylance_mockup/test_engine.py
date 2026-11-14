"""The patterns the intent doc asks for, asserted on the scenario's trace.

Run from `research/voice`:  uv run --no-project --with pytest pytest roylance_mockup
"""

from __future__ import annotations

from . import scenario, scenario_supersede, vclock
from .engine import START_TIMEOUT, Engine, Event, Reply, Trace
from .fakes import EstimateSpeaker, RepoTools, ScriptedVoiceModel
from .reports import Entry, Report, ReportStore


def trace() -> list[Event]:
    return vclock.run(scenario.run(EstimateSpeaker()))


def first(events: list[Event], **want: object) -> Event:
    return next(e for e in events if all(e.get(k) == v for k, v in want.items()))


def test_the_run_is_deterministic() -> None:
    assert trace() == trace()


def test_text_agents_start_before_roylance_asks() -> None:
    events = trace()
    heard = first(events, actor="Roylance", role="user")
    planned = first(events, kind="plan")
    for name in ("TA1(F)", "TA2(S)"):
        assert heard["t"] == first(events, kind="spawn", actor=name)["t"] < planned["t"]


def test_a_delegated_agent_is_a_fork_that_keeps_its_parents_chat() -> None:
    fork = first(trace(), kind="spawn", actor="TA3(F)")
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


def test_a_complete_report_goes_to_a_warmed_fork_not_the_live_agent() -> None:
    events = trace()
    assert not [
        e for e in events if e["actor"] == "Roylance" and e.get("completeness") == "complete"
    ]
    assert first(events, actor="Roylance 2", completeness="complete")
    swap = first(events, kind="swap")
    speaking = [e for e in events if e["kind"] in ("say_start", "say_end") and e["t"] <= swap["t"]]
    assert speaking[-1]["kind"] == "say_end"


def test_the_user_can_cut_roylance_off() -> None:
    events = trace()
    cut = first(events, kind="say_cut", snippet="S3")
    assert cut["t"] == [e for e in events if e["kind"] == "user_start"][1]["t"]
    assert not [e for e in events if e["kind"] == "say_end" and e["snippet"] == "S3"]
    note = first(events, actor="Roylance 2", role="info")
    assert "The user heard only" in note["text"]


def test_the_second_question_reuses_an_idle_agent_and_no_slow_agent() -> None:
    events = trace()
    second = [e for e in events if e.get("role") == "user"][1]
    later = [e for e in events if e["t"] >= second["t"]]
    assert not [e for e in later if e["kind"] == "spawn"]
    assert first(later, actor="TA3(F)", role="task")["text"] == "How many files is it?"
    assert first(later, kind="say_start", snippet="S5")["text"].startswith(
        "pipeline.py is 20 lines"
    )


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
    assert [e.id for e in store.shown_but_hidden()] == [wrong.id]
    assert len(store.everything()) == 3


def supersede_trace() -> list[Event]:
    return vclock.run(scenario_supersede.run(EstimateSpeaker()))


def test_a_report_superseded_while_held_never_reaches_roylance() -> None:
    events = supersede_trace()
    count = first(events, actor="TA1(F)", filed=0)
    hidden = first(events, kind="supersede", entry=0)
    delivered = first(events, actor="Roylance", role="report")
    assert count["t"] < hidden["t"] < delivered["t"]
    assert not [e for e in events if e["kind"] != "supersede" and e.get("entry") == 0]
    said = first(events, kind="plan", snippet="S2")["text"]
    assert said.count("two files") == 1


def test_the_fork_is_built_without_the_reports_the_complete_one_covers() -> None:
    events = supersede_trace()
    complete = first(events, completeness="complete")
    covered = [
        e["entry"] for e in events if e["kind"] == "supersede" and e["by"] == complete["filed"]
    ]
    assert covered == [1, 2, 3]
    fork = first(events, kind="spawn", actor="Roylance 2")
    assert not [m for m in fork["chat"] if m["report_id"] is not None]
    assert first(events, actor="Roylance 2", role="report")["entry"] == complete["filed"]


def test_no_report_waits_for_the_reporter() -> None:
    def handovers(events: list[Event]) -> set[float]:
        return {e["t"] for e in events if e["actor"] == "Roylance" and "entry" in e}

    assert handovers(supersede_trace()) == handovers(trace())


def test_roylance_hears_when_each_agent_starts_on_work() -> None:
    events = trace()
    notes = [e for e in events if e["actor"] == "Roylance" and e.get("role") == "info"]
    started = {e["text"]: e["t"] for e in notes if "started on" in e["text"]}
    for name in ("TA1(F)", "TA2(S)"):
        assert (
            started[f"[{name} started on the user's words.]"]
            == (first(events, kind="spawn", actor=name)["t"])
        )
    fork = first(events, kind="spawn", actor="TA3(F)")
    assert (
        started["[TA3(F) started on your request: Check what's in the voice folder.]"]
        == (fork["t"])
    )


def test_work_that_starts_raises_no_alarm() -> None:
    assert not [e for e in trace() if "no text agent has started" in e["text"]]


def test_roylance_is_told_when_no_agent_starts_within_the_timeout() -> None:
    class NoFreeAgents(Engine):
        def _dispatch(self, text: str) -> None:
            self._open(text, "user")

    async def call() -> list[Event]:
        events = Trace()
        speaker = EstimateSpeaker()
        engine = NoFreeAgents(
            events,
            speaker,
            ScriptedVoiceModel(lambda context: Reply(), latency=0.3),
            {},
            RepoTools(scenario.REPO, latency=0.05),
            scenario.BASE_CONTEXT,
        )
        await scenario.FakeUser(engine, events, speaker).say(
            "Does this repo have a voice pipeline?"
        )
        await engine.settle()
        return events.events

    events = vclock.run(call())
    heard = first(events, actor="Roylance", role="user")
    alarm = first(events, actor="Roylance", role="info")
    assert alarm["text"] == "[After 15 seconds, no text agent has started on the user's words.]"
    assert alarm["t"] == heard["t"] + START_TIMEOUT
    asked = [e for e in events if e["text"] == "Reads its context and decides."]
    assert asked[-1]["t"] == alarm["t"]
