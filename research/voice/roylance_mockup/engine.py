"""The voice engine: it schedules one voice agent and many text agents.

The engine owns every scheduling decision. Models, tools and speech are injected,
so the same engine runs against scripted fakes on a virtual clock.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from .reports import Entry, Report, ReportStore, Supersede

# The next snippet is planned this long before the current one ends.
PLAN_LEAD = 0.5
# A report is never held longer than this.
MAX_DEBOUNCE = 2.0
# With the voice agent silent, wait this long for reports that arrive together.
SETTLE = 0.2
# Time to warm a fork of the voice agent.
WARM = 0.4
# Delay between the user's last word and the final transcript.
STT_LAG = 0.1
# Work that no text agent has started on by then is reported to the voice agent.
START_TIMEOUT = 15.0

Event = dict[str, Any]


@dataclass(frozen=True)
class Msg:
    role: str
    text: str
    # Set when the message is a report from the store.
    report_id: int | None = None


@dataclass
class WorkRequest:
    """Work for the text agents: the user's words, or a task the voice agent delegated."""

    task: str
    origin: Literal["user", "voice"]
    started: list[str] = field(default_factory=list)
    watch: asyncio.Task[None] | None = None

    def describe(self) -> str:
        return "the user's words" if self.origin == "user" else f'your request "{self.task}"'

    def note(self, what: str) -> str:
        """An engine note for the voice agent's context, with the task last."""
        if self.origin == "user":
            return f"[{what} the user's words.]"
        return f"[{what} your request: {self.task}]"


@dataclass(frozen=True)
class Reply:
    """What the voice model wants: something to say, and work to hand off."""

    say: str | None = None
    delegate: str | None = None


@dataclass(frozen=True)
class ToolCall:
    command: str


@dataclass(frozen=True)
class Clip:
    id: str
    seconds: float


class VoiceModel(Protocol):
    async def respond(self, context: list[Msg]) -> Reply: ...


class TextModel(Protocol):
    async def step(self, chat: list[Msg]) -> ToolCall | Report | None:
        """Return the next action. None means the task is finished."""


class Tools(Protocol):
    async def run(self, command: str) -> str: ...


class Reporter(Protocol):
    async def review(
        self, new: list[Entry], store: list[Entry], seen: list[Msg]
    ) -> list[Supersede]:
        """Judge newly filed reports. `seen` is the live voice agent's context."""


class Speaker(Protocol):
    def clip(self, voice: str, text: str) -> Clip: ...


class Trace:
    """The ordered record of everything that happened, with virtual timestamps."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self._waiters: list[tuple[Callable[[Event], bool], asyncio.Future[Event]]] = []

    def emit(self, actor: str, kind: str, text: str = "", **data: Any) -> None:
        now = round(asyncio.get_running_loop().time(), 3)
        event: Event = {"t": now, "actor": actor, "kind": kind, "text": text, **data}
        self.events.append(event)
        for waiter in list(self._waiters):
            matches, future = waiter
            if future.done():
                self._waiters.remove(waiter)
            elif matches(event):
                future.set_result(event)
                self._waiters.remove(waiter)

    async def wait_for(self, matches: Callable[[Event], bool]) -> Event:
        future: asyncio.Future[Event] = asyncio.get_running_loop().create_future()
        self._waiters.append((matches, future))
        return await future


@dataclass
class Agent:
    name: str
    kind: Literal["voice", "text", "reporter"]
    tier: Literal["fast", "slow"]
    chat: list[Msg]
    parent: str | None = None
    busy: bool = False


@dataclass(frozen=True)
class Snippet:
    id: str
    text: str
    clip: Clip


class Engine:
    def __init__(
        self,
        trace: Trace,
        speaker: Speaker,
        voice_model: VoiceModel,
        text_models: dict[str, TextModel],
        tools: Tools,
        base_context: list[Msg],
        reporter: Reporter | None = None,
    ) -> None:
        self._trace = trace
        self._speaker = speaker
        self._voice_model = voice_model
        self._text_models = text_models
        self._tools = tools
        self._base = base_context
        self._reporter = reporter

        self.agents: dict[str, Agent] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._failed: list[BaseException] = []
        self._swap_lock = asyncio.Lock()
        self.reports = ReportStore()
        self._to_review: list[Entry] = []
        self._review: asyncio.Task[None] | None = None
        self._queue: list[Snippet] = []
        self._flush: asyncio.Task[None] | None = None
        self._respond: asyncio.Task[None] | None = None
        self._speech: asyncio.Task[None] | None = None
        self._respond_again = False
        self._speech_end = 0.0
        self._user_quiet = asyncio.Event()
        self._user_quiet.set()
        # The user stopped speaking and the transcript has not reached the voice agent yet.
        self._transcribing = 0
        self._words: list[str] = []
        self._text_count = 0
        self._voice_count = 1
        self._snippet_count = 0

        self.va = self._add(
            Agent("Roylance", "voice", "fast", list(base_context)),
            "The voice agent starts with the shared context.",
            state="idle",
        )

        self._curator = (
            self._add(
                Agent("Reporter", "reporter", "fast", []),
                "The reporter curates the report store. It runs beside the call, not in its path.",
            )
            if reporter
            else None
        )

    # --- Input from the speech-to-text stream ---

    def speech_started(self) -> None:
        """The user started to speak. Roylance must stop."""
        self._user_quiet.clear()
        self._words = []
        if _active(self._speech):
            self._note("The user started speaking. Cancel Roylance's speech.", "cancel")
            self._speech.cancel()
        for snippet in self._queue:
            self._chat(
                self.va, "info", f'[{snippet.id} dropped before it was spoken: "{snippet.text}"]'
            )
        self._queue.clear()
        if _active(self._respond):
            self._note("Cancel the reply Roylance was planning. It is stale.", "cancel")
            self._respond.cancel()
            self._trace.emit(self.va.name, "state", "Planning cancelled.", state="idle")
        if _active(self._flush):
            self._flush.cancel()

    def word(self, word: str) -> None:
        self._words.append(word)

    def utterance_end(self) -> None:
        self._user_quiet.set()
        self._transcribing += 1
        self._start(self._on_utterance(" ".join(self._words)))

    async def settle(self) -> None:
        """Wait until every agent is idle and nothing is queued. Raise if a task failed."""
        while self._tasks and not self._failed:
            await asyncio.wait(set(self._tasks), return_when=asyncio.FIRST_EXCEPTION)
        if self._failed:
            raise self._failed[0]

    # --- Utterances ---

    async def _on_utterance(self, text: str) -> None:
        await asyncio.sleep(STT_LAG)
        self._transcribing -= 1
        self._chat(self.va, "user", text)
        self._deliver_reports()
        self._dispatch(text)
        self._request_response()

    def _dispatch(self, text: str) -> None:
        """Start text agents on the utterance before the voice agent asks."""
        request = self._open(text, "user")
        idle = [a for a in self._text_agents("fast") if not a.busy]
        if idle:
            agent = idle[-1]
            self._note(f"Show the utterance to {agent.name}. It is idle and has context.", "spawn")
            self._assign(agent, text, request)
        else:
            self._note("Start a fast text agent on the utterance.", "spawn")
            self._spawn_text("fast", text, self._latest("fast"), request)
        if any(e.report.completeness == "complete" for e in self.reports.visible()):
            self._note(
                "No slow agent this time. Roylance already holds a complete report.", "spawn"
            )
        else:
            self._note("Start a slow text agent on the utterance.", "spawn")
            self._spawn_text("slow", text, self._latest("slow"), request)

    # --- Text agents ---

    def _text_agents(self, tier: str) -> list[Agent]:
        return [a for a in self.agents.values() if a.kind == "text" and a.tier == tier]

    def _latest(self, tier: str) -> Agent | None:
        agents = self._text_agents(tier)
        return agents[-1] if agents else None

    def _spawn_text(
        self,
        tier: Literal["fast", "slow"],
        task: str,
        parent: Agent | None,
        request: WorkRequest | None = None,
    ) -> None:
        self._text_count += 1
        name = f"TA{self._text_count}({'F' if tier == 'fast' else 'S'})"
        chat = list(parent.chat) if parent else list(self._base)
        origin = f"Forked from {parent.name} with its whole chat." if parent else "Fresh agent."
        agent = self._add(Agent(name, "text", tier, chat, parent.name if parent else None), origin)
        self._assign(agent, task, request)

    def _assign(self, agent: Agent, task: str, request: WorkRequest | None = None) -> None:
        agent.busy = True
        self._chat(agent, "task", task, state="working")
        self._start(self._run_text(agent))
        if request is not None:
            self._started(request, agent)

    # --- Work requests: the voice agent learns when work starts, or that it has not ---

    def _open(self, task: str, origin: Literal["user", "voice"]) -> WorkRequest:
        request = WorkRequest(task, origin)
        request.watch = self._start(self._watch(request))
        return request

    def _started(self, request: WorkRequest, agent: Agent) -> None:
        request.started.append(agent.name)
        if _active(request.watch):
            assert request.watch is not None
            request.watch.cancel()
        self._chat(self.va, "info", request.note(f"{agent.name} started on"))

    async def _watch(self, request: WorkRequest) -> None:
        await asyncio.sleep(START_TIMEOUT)
        if request.started:
            return
        self._note(
            f"No text agent started on {request.describe()} in {START_TIMEOUT:.0f}s. "
            "Tell Roylance.",
            "spawn",
        )
        self._chat(
            self.va,
            "info",
            request.note(f"After {START_TIMEOUT:.0f} seconds, no text agent has started on"),
        )
        self._request_response()

    async def _run_text(self, agent: Agent) -> None:
        model = self._text_models[agent.tier]
        while (action := await model.step(agent.chat)) is not None:
            if isinstance(action, ToolCall):
                self._chat(agent, "tool", action.command)
                self._chat(agent, "result", await self._tools.run(action.command))
            else:
                if agent.tier == "fast" and action.completeness == "complete":
                    self._note(
                        f"{agent.name} marked its report complete. Fast agents report "
                        "single facts, so it is filed as specific.",
                        "spawn",
                    )
                    action = Report(action.text, "specific")
                now = asyncio.get_running_loop().time()
                entry = self.reports.file(agent.name, action, now)
                self._chat(
                    agent, "report", action.text, completeness=action.completeness, filed=entry.id
                )
                self._ask_reporter(entry)
                self._on_report(agent, entry)
        agent.busy = False
        self._trace.emit(agent.name, "state", "Task finished. Goes idle.", state="idle")

    # --- Reports and debouncing ---

    def _on_report(self, agent: Agent, entry: Entry) -> None:
        now = asyncio.get_running_loop().time()
        report = entry.report
        if report.completeness == "complete":
            self.reports.show(entry.id)
            self._start(self._hot_swap(agent, entry))
            return
        if _active(self._flush):
            count = len(self.reports.pending())
            self._note(f"{agent.name}'s report joins the held batch ({count} waiting).", "debounce")
            return
        if _active(self._speech):
            until_plan = max(self._speech_end - PLAN_LEAD - now, 0.0)
            wait = min(until_plan, MAX_DEBOUNCE)
            why = (
                "That is the longest a report may wait."
                if until_plan > MAX_DEBOUNCE
                else "The next snippet is then planned once, just before this one ends."
            )
            self._note(
                f"Roylance is speaking. Hold {agent.name}'s report for {wait:.1f}s. {why}",
                "debounce",
            )
        else:
            wait = SETTLE
            self._note(
                f"Hold {agent.name}'s report for {wait:.1f}s in case more arrive together.",
                "debounce",
            )
        self._flush = self._start(self._flush_after(wait))

    async def _flush_after(self, wait: float) -> None:
        await asyncio.sleep(wait)
        await self._user_quiet.wait()
        if self._transcribing:
            self._note("Leave the held reports for after the user's words.", "debounce")
            return
        count = len(self.reports.pending())
        self._note(f"Debounce over. Give Roylance {count} report(s) in one batch.", "debounce")
        self._deliver_reports()
        self._request_response()

    def _deliver_reports(self) -> None:
        for entry in self.reports.take():
            self._show(self.va, entry)

    # --- The reporter ---

    def _ask_reporter(self, entry: Entry) -> None:
        if self._reporter is None:
            return
        self._to_review.append(entry)
        if not _active(self._review):
            self._review = self._start(self._review_loop())

    async def _review_loop(self) -> None:
        """Review filed reports one batch at a time. The call does not wait for this."""
        assert self._reporter is not None
        assert self._curator is not None
        while self._to_review:
            batch, self._to_review = self._to_review, []
            ids = ", ".join(f"#{e.id}" for e in batch)
            seen = ", ".join(f"#{m.report_id}" for m in self.va.chat if m.report_id is not None)
            self._chat(
                self._curator,
                "task",
                f"Review {ids}. {self.va.name} has seen: {seen or 'no reports'}.",
                state="working",
            )
            verdicts = await self._reporter.review(
                batch, self.reports.everything(), list(self.va.chat)
            )
            entries = self.reports.everything()
            for verdict in verdicts:
                old = entries[verdict.entry_id]
                if old.hidden:
                    continue
                self.reports.supersede(old.id, verdict.by)
                seen_it = "Roylance already saw it." if old.shown else "Roylance never sees it."
                self._chat(
                    self._curator,
                    "verdict",
                    f"Supersede #{old.id} with #{verdict.by}. {verdict.why} {seen_it}",
                    kind="supersede",
                    entry=old.id,
                    by=verdict.by,
                )
            if not verdicts:
                self._chat(self._curator, "verdict", f"Keep {ids} as filed.")
            self._trace.emit(self._curator.name, "state", "Review finished.", state="idle")

    # --- The voice agent ---

    def _request_response(self) -> None:
        if _active(self._respond):
            self._respond_again = True
            return
        self._respond = self._start(self._respond_loop())

    async def _respond_loop(self) -> None:
        while True:
            self._respond_again = False
            va = self.va
            self._trace.emit(va.name, "state", "Reads its context and decides.", state="working")
            reply = await self._voice_model.respond(va.chat)
            if reply.say:
                self._plan(va, reply.say)
            else:
                self._trace.emit(
                    va.name, "state", "Nothing worth saying. Stays quiet.", state="idle"
                )
            if reply.delegate:
                self._delegate(reply.delegate)
            if not self._respond_again:
                return

    def _plan(self, va: Agent, text: str) -> None:
        self._snippet_count += 1
        snippet = Snippet(f"S{self._snippet_count}", text, self._speaker.clip("roylance", text))
        self._queue.append(snippet)
        now = asyncio.get_running_loop().time()
        self._speech_end = max(now, self._speech_end) + snippet.clip.seconds
        self._chat(va, "assistant", text, kind="plan", snippet=snippet.id, state="idle")
        if not _active(self._speech):
            self._speech = self._start(self._speak())

    async def _speak(self) -> None:
        loop = asyncio.get_running_loop()
        while self._queue:
            await self._user_quiet.wait()
            snippet = self._queue.pop(0)
            name = self.va.name
            started = loop.time()
            seconds = snippet.clip.seconds
            self._trace.emit(
                name,
                "say_start",
                snippet.text,
                snippet=snippet.id,
                clip=snippet.clip.id,
                dur=seconds,
            )
            try:
                await asyncio.sleep(seconds)
            except asyncio.CancelledError:
                at = loop.time() - started
                words = snippet.text.split()
                heard = " ".join(words[: int(len(words) * at / seconds)])
                self._speech_end = loop.time()
                self._trace.emit(
                    name,
                    "say_cut",
                    f"{snippet.id} cut off after {at:.1f}s.",
                    snippet=snippet.id,
                    at=at,
                )
                self._chat(
                    self.va,
                    "info",
                    f'[{snippet.id} was interrupted. The user heard only: "{heard}"]',
                )
                raise
            self._trace.emit(name, "say_end", f"{snippet.id} finished.", snippet=snippet.id)

    def _delegate(self, task: str) -> None:
        parent = self._latest("fast")
        origin = f"Fork {parent.name}, so the new agent starts with what it saw." if parent else ""
        self._note(f"Roylance asked for a text agent. {origin}", "fork")
        self._spawn_text("fast", task, parent, self._open(task, "voice"))

    # --- Hot swap ---

    async def _hot_swap(self, source: Agent, entry: Entry) -> None:
        """Bring a large report into the conversation without stalling the live voice agent."""
        async with self._swap_lock:
            await self._swap(source, entry)

    async def _swap(self, source: Agent, entry: Entry) -> None:
        if _active(self._review):
            self._note(
                f"{source.name} sent a complete report. "
                "Let the reporter review it before the fork is built.",
                "swap",
            )
            await asyncio.wait([self._review])
        old = self.va
        self._voice_count += 1
        self._note(
            f"{source.name} sent a complete report ({len(entry.report.text)} characters). "
            "Warm a fork of Roylance that holds it.",
            "swap",
        )
        forked_at = len(old.chat)
        hidden = {e.id for e in self.reports.everything() if e.hidden}
        kept = [m for m in old.chat if m.report_id not in hidden]
        dropped = len(old.chat) - len(kept)
        without = f" It leaves out {dropped} superseded report(s)." if dropped else ""
        new = self._add(
            Agent(f"Roylance {self._voice_count}", "voice", "fast", kept, old.name),
            f"Forked from {old.name} to take the complete report.{without} Warming.",
            state="warming",
        )
        self._show(new, entry)
        spoken = [m for m in old.chat if m.role in ("user", "assistant")][-3:]
        recent = "\n".join(
            f"{'User' if m.role == 'user' else 'Roylance'}: {m.text}" for m in spoken
        )
        self._note(f"Fork {source.name} to write a spoken summary of its report.", "fork")
        self._spawn_text(
            "slow", f"Summarise your report for speech. Last 3 spoken messages:\n{recent}", source
        )

        await asyncio.sleep(WARM)
        while active := [t for t in (self._speech, self._respond) if _active(t)]:
            await asyncio.wait(active)
        for msg in old.chat[forked_at:]:
            self._chat(new, msg.role, msg.text, report_id=msg.report_id)
        self.va = new
        self._trace.emit(old.name, "state", "Retired.", state="retired")
        self._trace.emit(
            new.name,
            "swap",
            f"{new.name} is warm and takes over the call.",
            old=old.name,
            state="idle",
        )

    # --- Helpers ---

    def _add(self, agent: Agent, text: str, state: str = "idle") -> Agent:
        self.agents[agent.name] = agent
        self._trace.emit(
            agent.name,
            "spawn",
            text,
            agent_kind=agent.kind,
            tier=agent.tier,
            parent=agent.parent,
            chat=[asdict(m) for m in agent.chat],
            state=state,
        )
        return agent

    def _chat(
        self,
        agent: Agent,
        role: str,
        text: str,
        kind: str = "chat",
        report_id: int | None = None,
        **data: Any,
    ) -> None:
        agent.chat.append(Msg(role, text, report_id))
        if report_id is not None:
            data["entry"] = report_id
        self._trace.emit(agent.name, kind, text, role=role, **data)

    def _show(self, va: Agent, entry: Entry) -> None:
        """Put a report from the store into a voice agent's context."""
        report = entry.report
        self._chat(
            va,
            "report",
            f"{entry.source} ({report.completeness}): {report.text}",
            report_id=entry.id,
            completeness=report.completeness,
        )

    def _note(self, text: str, sub: str) -> None:
        self._trace.emit("Engine", "engine", text, sub=sub)

    def _start(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            self._failed.append(error)


def _active(task: asyncio.Task[None] | None) -> bool:
    return task is not None and not task.done()
