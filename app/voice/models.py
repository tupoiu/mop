"""Real models behind the engine's protocols.

Every fast call is one completion from the fast model: a system prompt and the
agent's chat as a transcript. The slow agent is the chat's own turn.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.voice.engine import Msg, Reply, ToolCall
from app.voice.reports import Completeness, Entry, Report, Supersede

logger = logging.getLogger(__name__)

# One completion from the fast model: (system prompt, prompt) -> reply text.
Ask = Callable[[str, str], Awaitable[str]]
# One turn of the chat's own model on the user's words. It returns the reply text.
RunTurn = Callable[[str], Awaitable[str]]

# About 6,000 tokens of transcript for one fast call. Older entries are left out.
TRANSCRIPT_CHARS = 24_000
# The summary agent reads this much of a report.
SUMMARY_INPUT_CHARS = 12_000
# The reporter reads the newest visible reports, each cut to this length.
REVIEW_REPORTS = 20
REVIEW_CHARS = 2_000
# A chat reply this short, with no Markdown, is spoken as it is.
SPEAKABLE_CHARS = 240

SUMMARY_FAILED = (
    "No spoken summary could be written. Chat's written reply is in your context and on "
    "the user's screen. Say its main point in one or two sentences."
)

CHAT_SILENT = "Chat finished its task and wrote no reply. Any result is on the user's screen."

# Roylance's system prompt. Edit the Markdown file, not this module.
VOICE_SYSTEM = (Path(__file__).parent / "roylance_system.md").read_text(encoding="utf-8")

_TEXT_COMMON = """\
You work behind a voice assistant on a live call inside a chat app.
You cannot speak to the user. You send reports. The voice assistant decides what to say.
Your tools are read-only commands:
{commands}
Your chat so far is shown to you. It starts with the chat the call was started from, and \
it may hold work copied from another agent. Work only on the CURRENT TASK, the last one.

Reply with your next action and nothing else, in one of these three forms.
To run a tool, one line:
TOOL: <one command>
To send a report, a header line, then the report on the lines after it:
REPORT <low|specific>:
<the report>
To stop, one line:
DONE"""

_FAST_SYSTEM = """\
You are a FAST text agent. The user is waiting on the line right now.
{common}

Your job is to hand the voice assistant single facts it can say at once. Stay narrow.
A slower agent, the chat's own model, writes the full answer. If you write it too, the \
voice assistant gets the same answer several times and the user waits while it sorts them out.

- A fact is one thing you read directly in your chat or in a tool result: a name, a number, \
a decision, a line of text.
- One fact per report, in one sentence of at most 20 words, with completeness "specific".
- Report a fact as soon as you have one. Do not save facts up.
- Do not answer the user's question as a whole. Do not conclude, explain or give advice.
- Never report something a report in your chat already says, in your words or anyone else's.
- If your chat already holds the fact the task asks for, report it without running a tool.
- If the task needs no lookup (a greeting, an instruction, an opinion, general knowledge), \
reply DONE at once.
- Each new task gives you a fresh budget of three tool calls. Work copied from another \
agent does not count against it. Stop when you have nothing new: one or two reports is normal.

Examples of good reports, from other calls:
Task "When did I last ask about the boiler?", after a search:
REPORT specific:
The chat "House jobs" has a message about the boiler service from 3 November.

Task "What colour is the header in that page?", after reading a block:
REPORT specific:
The block "Orders page" sets the header background to navy.

A report that is too broad. It concludes, and it packs in several facts:
REPORT specific:
Yes, you discussed the boiler twice. The service is booked, the engineer is Gas Safe \
registered, and you should bleed the radiators first."""

SUMMARY_SYSTEM = """\
You turn a written reply into speech for a voice assistant on a live call.
You are given the last spoken lines of the call and the written reply the user now has on screen.
Write what the voice assistant should say: the answer first, in two or three short spoken \
sentences, about 50 words. Plain sentences only: no markdown, lists, code, links or file paths.
Do not repeat what the last spoken lines already said. If something was built or changed, \
say what it is and that it is on screen.
Reply with the words to say and nothing else. If the last spoken lines already gave the \
whole answer, reply with the single word NOTHING."""

REPORTER_SYSTEM = """\
You curate a store of reports that text agents file during a voice call.
You are told which reports are new, every visible report, and which reports the voice \
assistant has seen. Decide which older reports a newer report makes redundant.
Supersede a report only when the newer one contains everything useful in it.
A report written to be spoken aloud does not supersede a written report, and is not superseded.
Also decide which older reports a newer report shows to be wrong. Contradict a report only \
when the two cannot both be true.

Reply with one JSON object and nothing else:
{"supersede": [{"id": <older report id>, "by": <newer report id>, "why": "<one short sentence>"}],
 "contradict": [{"id": <wrong report id>, "by": <newer report id>, "why": "<one short sentence>"}]}
Use empty lists when nothing is redundant or wrong."""

LABELS = {
    "system": "CALL SETUP",
    "chat_user": "EARLIER IN THE CHAT, THE USER WROTE",
    "chat_assistant": "EARLIER IN THE CHAT, THE CHAT MODEL WROTE",
    "user": "USER SAID",
    "assistant": "YOU SAID",
    "queued": "YOU PLANNED, NOT YET SAID",
    "report": "REPORT",
    "info": "ENGINE NOTE",
    "task": "CURRENT TASK",
    "old_task": "EARLIER TASK, FINISHED",
    "tool": "YOU RAN",
    "result": "RESULT",
}


def fast_system(commands: str) -> str:
    """The fast text agent's system prompt, with the tools it may run."""
    return _FAST_SYSTEM.format(common=_TEXT_COMMON.format(commands=commands))


def transcript(chat: list[Msg], budget: int = TRANSCRIPT_CHARS) -> str:
    """The chat as labelled entries. The newest entries that fit the budget are kept."""
    entries = [f"{LABELS.get(m.role, m.role.upper())}: {m.text}" for m in chat]
    head = entries[:1] if chat and chat[0].role == "system" else []
    rest = entries[len(head) :]
    kept: list[str] = []
    size = 0
    for entry in reversed(rest):
        if kept and size + len(entry) > budget:
            break
        kept.append(entry)
        size += len(entry)
    omitted = len(rest) - len(kept)
    note = [f"[{omitted} earlier entries left out]"] if omitted else []
    return "\n\n".join([*head, *note, *reversed(kept)])


def _json(text: str) -> dict[str, Any]:
    """The first JSON object in a model's reply. Empty when there is none."""
    found = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        parsed = json.loads(found.group(0)) if found else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _str_or_none(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


_COMPLETENESS: dict[str, Completeness] = {"low": "low", "specific": "specific"}


def parse_action(text: str) -> ToolCall | Report | None:
    """Read a fast text agent's reply. Anything unreadable ends the task."""
    lines = [line for line in text.strip().splitlines() if not line.startswith("```")]
    head = lines[0].strip() if lines else ""
    if head.upper().startswith("TOOL:"):
        return ToolCall(head[5:].strip())
    report = re.match(r"REPORT\s+(\w+)\s*:\s*(.*)", head, re.IGNORECASE)
    body = "\n".join([report.group(2), *lines[1:]]).strip() if report else ""
    # A report may end with the DONE line. That ends the task.
    last = re.search(r"\n\s*DONE\s*$", body) is not None
    body = re.sub(r"\n\s*DONE\s*$", "", body).strip()
    if report and body:
        # A fast agent has no other level to claim.
        return Report(body, _COMPLETENESS.get(report.group(1).lower(), "specific"), last)
    return None


def _task_at(chat: list[Msg]) -> int:
    return max(i for i, m in enumerate(chat) if m.role == "task")


def _one_task(chat: list[Msg]) -> list[Msg]:
    """The chat with only its last task open. An agent that is reused has finished the others."""
    last = _task_at(chat)
    return [
        Msg("old_task", m.text) if m.role == "task" and i != last else m for i, m in enumerate(chat)
    ]


class LiveVoiceModel:
    def __init__(self, ask: Ask) -> None:
        self._ask = ask

    async def respond(self, context: list[Msg]) -> Reply:
        reply = _json(await self._ask(VOICE_SYSTEM, transcript(context)))
        return Reply(_str_or_none(reply.get("say")), _str_or_none(reply.get("delegate")))


class FastTextModel:
    """A fast text agent. It stops after `limit` actions on one task."""

    def __init__(self, ask: Ask, system: str, limit: int = 7) -> None:
        self._ask = ask
        self._system = system
        self._limit = limit

    async def step(self, chat: list[Msg]) -> ToolCall | Report | None:
        done = sum(1 for m in chat[_task_at(chat) :] if m.role in ("tool", "report"))
        if done >= self._limit:
            return None
        return parse_action(await self._ask(self._system, transcript(_one_task(chat))))


def _speakable(text: str) -> bool:
    return len(text) <= SPEAKABLE_CHARS and not re.search(r"[`*#|\[\]]|\n\s*\n|^\s*[-\d]", text)


class ChatTurnError(RuntimeError):
    """The chat's turn ended in an error."""


class ChatTextModel:
    """The slow text agent: one turn of the chat's own model for each task.

    Its reply is on screen and in the stored chat. Here it becomes the complete report.
    """

    def __init__(self, run_turn: RunTurn) -> None:
        self._run_turn = run_turn

    async def step(self, chat: list[Msg]) -> ToolCall | Report | None:
        task_at = _task_at(chat)
        if any(m.role == "report" for m in chat[task_at:]):
            return None
        try:
            reply = (await self._run_turn(chat[task_at].text)).strip()
        except ChatTurnError as error:
            return Report(f"Chat could not answer. The error: {error}", "specific")
        if not reply:
            # A turn of tool calls only. The voice agent must still hear that it ended.
            return Report(CHAT_SILENT, "specific")
        return Report(reply, "spoken" if _speakable(reply) else "complete")


class LiveSummariser:
    """One fast call that turns Chat's written reply into speech."""

    def __init__(self, ask: Ask) -> None:
        self._ask = ask

    async def summarise(self, report: str, recent: list[Msg]) -> Report | None:
        spoken_lines = "\n".join(
            f"- {'The user' if m.role == 'user' else 'The voice assistant'} said: {m.text}"
            for m in recent
        )
        prompt = (
            f"The last spoken lines:\n{spoken_lines}\n\n"
            f"The written reply:\n{report[:SUMMARY_INPUT_CHARS]}"
        )
        try:
            spoken = (await self._ask(SUMMARY_SYSTEM, prompt)).strip()
        except Exception as error:
            logger.warning("voice summary failed: %s", error)
            # The voice agent holds the written reply. It can say the gist itself.
            return Report(SUMMARY_FAILED, "specific")
        if spoken.strip(" .").upper() == "NOTHING":
            return None
        return Report(spoken, "spoken") if spoken else Report(SUMMARY_FAILED, "specific")


class LiveReporter:
    def __init__(self, ask: Ask) -> None:
        self._ask = ask

    async def review(
        self, new: list[Entry], store: list[Entry], seen: list[Msg]
    ) -> list[Supersede]:
        visible = [e for e in store if not e.hidden][-REVIEW_REPORTS:]
        if len(visible) < 2:
            return []
        shown = sorted(m.report_id for m in seen if m.report_id is not None)
        prompt = (
            f"New reports: {', '.join(f'#{e.id}' for e in new)}\n"
            f"The voice assistant has seen: {', '.join(f'#{i}' for i in shown) or 'none'}\n\n"
            + "\n\n".join(
                f"#{e.id} from {e.source}, completeness {e.report.completeness}:\n"
                f"{e.report.text[:REVIEW_CHARS]}"
                for e in visible
            )
        )
        ids = {e.id for e in visible}
        reply = _json(await self._ask(REPORTER_SYSTEM, prompt))
        return [
            Supersede(v["id"], v["by"], str(v.get("why", "")), wrong=key == "contradict")
            for key in ("contradict", "supersede")
            for v in _list(reply.get(key))
            if isinstance(v, dict)
            and type(v.get("id")) is int
            and type(v.get("by")) is int
            and v["id"] in ids
            and v["by"] in ids
            # Only a later report can replace an earlier one.
            and v["id"] < v["by"]
        ]
