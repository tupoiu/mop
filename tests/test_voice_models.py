"""The model adapters of a voice call: prompts in, engine actions out."""

from __future__ import annotations

from app.voice.engine import Msg, Reply, ToolCall
from app.voice.models import (
    CHAT_SILENT,
    REPORTER_SYSTEM,
    SUMMARY_FAILED,
    SUMMARY_SYSTEM,
    VOICE_SYSTEM,
    ChatTextModel,
    ChatTurnError,
    FastTextModel,
    LiveReporter,
    LiveSummariser,
    LiveVoiceModel,
    fast_system,
    parse_action,
    transcript,
)
from app.voice.reports import Entry, Report, Supersede


class Asked:
    """A fast model that records its calls and replies from a list."""

    def __init__(self, *replies: str) -> None:
        self.calls: list[tuple[str, str]] = []
        self._replies = list(replies)

    async def __call__(self, system: str, prompt: str) -> str:
        self.calls.append((system, prompt))
        return self._replies.pop(0)


# --- The transcript ---


def test_transcript_labels_each_entry() -> None:
    chat = [
        Msg("system", "setup"),
        Msg("chat_user", "[#1] hi"),
        Msg("user", "what time is it"),
        Msg("info", "[Chat started on the user's words.]"),
        Msg("assistant", "Let me check."),
    ]
    assert transcript(chat) == (
        "CALL SETUP: setup\n\n"
        "EARLIER IN THE CHAT, THE USER WROTE: [#1] hi\n\n"
        "USER SAID: what time is it\n\n"
        "ENGINE NOTE: [Chat started on the user's words.]\n\n"
        "YOU SAID: Let me check."
    )


def test_transcript_keeps_the_setup_and_the_newest_entries_that_fit() -> None:
    chat = [Msg("system", "setup"), *(Msg("user", f"{i} " + "x" * 96) for i in range(10))]
    text = transcript(chat, budget=350)
    assert text.startswith("CALL SETUP: setup\n\n[7 earlier entries left out]\n\nUSER SAID: 7 ")
    assert text.count("USER SAID") == 3


def test_transcript_keeps_one_entry_that_is_over_the_budget() -> None:
    assert transcript([Msg("user", "x" * 500)], budget=10) == "USER SAID: " + "x" * 500


# --- The voice model ---


async def test_the_voice_model_reads_say_and_delegate_from_json() -> None:
    ask = Asked('Sure.\n{"say": "Yes, twice.", "delegate": null}', '{"say": "", "delegate": " "}')
    model = LiveVoiceModel(ask)
    assert await model.respond([Msg("user", "hi")]) == Reply(say="Yes, twice.")
    assert await model.respond([Msg("user", "hi")]) == Reply()
    assert ask.calls[0] == (VOICE_SYSTEM, "USER SAID: hi")


async def test_a_reply_that_is_not_json_says_nothing() -> None:
    assert await LiveVoiceModel(Asked("I think so")).respond([]) == Reply()


def test_the_voice_prompt_names_the_engine_notes_it_will_see() -> None:
    assert (
        "[Chat is busy. A second chat agent starts on the user's words once they stop speaking.]"
        in VOICE_SYSTEM
    )
    assert "no text agent has started on the user's words.]" in VOICE_SYSTEM


# --- Fast text agents ---


def test_parse_action_reads_the_three_forms() -> None:
    assert parse_action("TOOL: search boiler") == ToolCall("search boiler")
    assert parse_action("REPORT specific:\nThe service is on 3 November.") == Report(
        "The service is on 3 November."
    )
    assert parse_action("REPORT low: Still looking.") == Report("Still looking.", "low")
    assert parse_action("DONE") is None
    assert parse_action("I am not sure what to do") is None
    assert parse_action("") is None


def test_a_report_that_ends_with_done_is_the_last() -> None:
    # Seen in a recorded call: the agent filed the same fact six times, each ending in DONE.
    assert parse_action("REPORT specific:\nThey live 60 to 70 years.\n\nDONE") == Report(
        "They live 60 to 70 years.", "specific", last=True
    )
    assert parse_action("REPORT specific: Done with the first page.") == Report(
        "Done with the first page."
    )


def test_a_fast_agent_cannot_claim_a_complete_or_spoken_report() -> None:
    assert parse_action("REPORT complete:\nEverything.") == Report("Everything.", "specific")
    assert parse_action("REPORT spoken:\nSay this.") == Report("Say this.", "specific")


async def test_a_fast_agent_stops_at_its_action_limit() -> None:
    ask = Asked("TOOL: blocks")
    model = FastTextModel(ask, fast_system("- blocks: list"), limit=2)
    chat = [Msg("tool", "old work"), Msg("task", "what blocks are there")]
    assert await model.step(chat) == ToolCall("blocks")
    chat += [Msg("tool", "blocks"), Msg("result", "(none)"), Msg("report", "No blocks.")]
    assert await model.step(chat) is None
    assert len(ask.calls) == 1
    assert "- blocks: list" in ask.calls[0][0]


async def test_a_reused_fast_agent_sees_one_open_task() -> None:
    ask = Asked("DONE")
    chat = [Msg("task", "why is the sky blue"), Msg("task", "search for the boiler")]
    await FastTextModel(ask, "system").step(chat)
    assert ask.calls[0][1] == (
        "EARLIER TASK, FINISHED: why is the sky blue\n\nCURRENT TASK: search for the boiler"
    )


# --- The slow chat agent ---


async def test_a_long_chat_reply_is_the_complete_report() -> None:
    reply = "## The tide\n\n- It turns at **14:10**.\n- High water is 4.2 m."
    turns: list[str] = []

    async def run_turn(task: str) -> str:
        turns.append(task)
        return reply

    model = ChatTextModel(run_turn)
    chat = [Msg("task", "What is the tide doing?")]
    assert await model.step(chat) == Report(reply, "complete")
    assert turns == ["What is the tide doing?"]
    assert await model.step([*chat, Msg("report", reply)]) is None


async def test_a_short_plain_chat_reply_is_spoken_as_it_is() -> None:
    async def run_turn(task: str) -> str:
        return " You're welcome. \n"

    model = ChatTextModel(run_turn)
    assert await model.step([Msg("task", "thanks")]) == Report("You're welcome.", "spoken")


async def test_a_failed_chat_turn_is_reported_to_the_voice_agent() -> None:
    async def run_turn(task: str) -> str:
        raise ChatTurnError("model overloaded")

    report = await ChatTextModel(run_turn).step([Msg("task", "hi")])
    assert report == Report("Chat could not answer. The error: model overloaded", "specific")


async def test_a_chat_turn_with_no_text_still_tells_the_voice_agent_it_ended() -> None:
    async def run_turn(task: str) -> str:
        return "  "

    report = await ChatTextModel(run_turn).step([Msg("task", "make the header blue")])
    assert report == Report(CHAT_SILENT, "specific")


async def test_the_summary_is_one_fast_call_with_the_reply_and_the_last_spoken_lines() -> None:
    ask = Asked("It turns at ten past two.")
    recent = [Msg("user", "What is the tide doing?"), Msg("assistant", "Let me look.")]
    report = await LiveSummariser(ask).summarise("## The tide\n\nIt turns at 14:10.", recent)
    assert report == Report("It turns at ten past two.", "spoken")
    system, prompt = ask.calls[0]
    assert system == SUMMARY_SYSTEM
    assert "- The user said: What is the tide doing?" in prompt
    assert "- The voice assistant said: Let me look." in prompt
    assert prompt.endswith("The written reply:\n## The tide\n\nIt turns at 14:10.")
    # No line starts like a chat role. The provider's guardrail rejects those.
    assert not [line for line in prompt.splitlines() if line.startswith(("User:", "Assistant:"))]


async def test_a_failed_summary_tells_the_voice_agent_to_say_the_gist() -> None:
    async def ask(system: str, prompt: str) -> str:
        raise RuntimeError("guardrail")

    assert await LiveSummariser(ask).summarise("long reply", []) == Report(
        SUMMARY_FAILED, "specific"
    )


async def test_no_summary_is_filed_when_the_answer_was_already_spoken() -> None:
    assert await LiveSummariser(Asked("Nothing.")).summarise("It is 391.", []) is None


async def test_an_empty_summary_tells_the_voice_agent_to_say_the_gist() -> None:
    assert await LiveSummariser(Asked("  ")).summarise("long reply", []) == Report(
        SUMMARY_FAILED, "specific"
    )


# --- The reporter ---


def _entry(id_: int, text: str, completeness: str = "specific", **flags: object) -> Entry:
    return Entry(id_, "TA1(F)", 1.0, Report(text, completeness), **flags)  # type: ignore[arg-type]


async def test_the_reporter_returns_verdicts_for_visible_reports_only() -> None:
    ask = Asked(
        '{"supersede": [{"id": 2, "by": 3, "why": "Covered."}, {"id": 1, "by": 3}, '
        '{"id": 3, "by": 3}, {"id": 9, "by": 3}, "junk"], '
        '"contradict": [{"id": 0, "by": 3, "why": "It is two, not three."}]}'
    )
    store = [
        _entry(0, "three files", shown=True),
        _entry(1, "hidden already", superseded_by=0),
        _entry(2, "two files"),
        _entry(3, "files: a, b"),
    ]
    verdicts = await LiveReporter(ask).review([store[3]], store, [Msg("report", "x", 0)])
    assert verdicts == [
        Supersede(0, 3, "It is two, not three.", wrong=True),
        Supersede(2, 3, "Covered."),
    ]
    system, prompt = ask.calls[0]
    assert system == REPORTER_SYSTEM
    assert prompt.startswith("New reports: #3\nThe voice assistant has seen: #0\n\n#0 from TA1(F)")
    assert "hidden already" not in prompt


async def test_the_reporter_cannot_replace_a_report_with_an_earlier_one() -> None:
    ask = Asked(
        '{"supersede": [{"id": 1, "by": 0, "why": "backwards"}, {"id": 0.0, "by": 1}, '
        '{"id": true, "by": 1}, {"id": 0, "by": 1, "why": "fine"}]}'
    )
    store = [_entry(0, "two files"), _entry(1, "files: a, b")]
    assert await LiveReporter(ask).review([store[1]], store, []) == [Supersede(0, 1, "fine")]


async def test_the_reporter_is_not_asked_about_a_single_report() -> None:
    ask = Asked()
    store = [_entry(0, "only one")]
    assert await LiveReporter(ask).review(store, store, []) == []
    assert ask.calls == []
