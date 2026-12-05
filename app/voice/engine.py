"""The voice engine: it schedules one voice agent and many text agents.

The engine owns every scheduling decision. Models, tools and speech are injected,
so the same engine runs against scripted fakes on a virtual clock in the tests.
"""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol, TypeGuard

from app.voice.reports import Entry, Report, ReportStore, Supersede

# The next snippet is planned this long before the current one ends.
PLAN_LEAD = 0.5
# A report is never held longer than this.
MAX_DEBOUNCE = 2.0
# With the voice agent silent, wait this long for reports that arrive together.
SETTLE = 0.2
# Work that no text agent has started on by then is reported to the voice agent.
START_TIMEOUT = 15.0
# Speech with no words and no end after this long is treated as noise.
# The browser repeats its speech_start while it still hears words.
SPEECH_TIMEOUT = 30.0
# A complete report waits this long for the reporter's review of the store.
REVIEW_WAIT = 2.0
# A report longer than this is cut in the voice agent's context.
SHOWN_CHARS = 4000
# The agent that turns a complete report into speech.
SUMMARY_AGENT = "Summary"
# The one slow agent that takes every utterance. It works on one at a time.
CHAT_AGENT = "Chat"
# Words for a busy Chat go to a fork once the user has been quiet this long.
FORK_SETTLE = 3.0
# Chat and its forks together.
MAX_CHAT_AGENTS = 3

Event = dict[str, Any]
Tier = Literal["fast", "slow"]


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
        """Judge newly filed reports. `seen` is the voice agent's context."""


class Summariser(Protocol):
    async def summarise(self, report: str, recent: list[Msg]) -> Report | None:
        """Turn a complete report into a report for speech. `recent` is the last spoken lines."""


class Speaker(Protocol):
    def seconds(self, text: str) -> float:
        """The estimated length of the speech."""

    async def say(self, snippet: str, text: str) -> None:
        """Speak to the user. Return when the speech has ended."""


class Trace:
    """The ordered record of everything that happened, with seconds since the first event."""

    def __init__(self, listener: Callable[[Event], None] | None = None, keep: bool = True) -> None:
        self.events: list[Event] = []
        self._listener = listener
        # A long live call must not store every event. Its listener gets them.
        self._keep = keep
        self._start: float | None = None
        self._waiters: list[tuple[Callable[[Event], bool], asyncio.Future[Event]]] = []

    def emit(self, actor: str, kind: str, text: str = "", **data: Any) -> None:
        clock = asyncio.get_running_loop().time()
        if self._start is None:
            self._start = clock
        event: Event = {
            "t": round(clock - self._start, 3),
            "actor": actor,
            "kind": kind,
            "text": text,
            **data,
        }
        if self._keep:
            self.events.append(event)
        if self._listener is not None:
            self._listener(event)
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
    kind: Literal["voice", "text", "reporter", "summary"]
    tier: Tier
    chat: list[Msg]
    parent: str | None = None
    busy: bool = False


@dataclass(frozen=True)
class Snippet:
    id: str
    text: str
    seconds: float
    # The line in the voice agent's context that planned it.
    msg: Msg


class Engine:
    def __init__(
        self,
        trace: Trace,
        speaker: Speaker,
        voice_model: VoiceModel,
        text_models: dict[Tier, TextModel],
        tools: Tools,
        base_context: list[Msg],
        reporter: Reporter | None = None,
        summariser: Summariser | None = None,
    ) -> None:
        self._trace = trace
        self._speaker = speaker
        self._voice_model = voice_model
        self._text_models = text_models
        self._tools = tools
        self._base = base_context
        self._reporter = reporter
        self._summariser = summariser

        self.agents: dict[str, Agent] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._failed: list[BaseException] = []
        self._closed = False
        self._absorb_lock = asyncio.Lock()
        self.reports = ReportStore()
        self._to_review: list[Entry] = []
        self._review: asyncio.Task[None] | None = None
        self._queue: list[Snippet] = []
        self._flush: asyncio.Task[None] | None = None
        self._respond: asyncio.Task[None] | None = None
        self._speech: asyncio.Task[None] | None = None
        self._speech_watch: asyncio.Task[None] | None = None
        self._respond_again = False
        self._speech_end = 0.0
        self._user_quiet = asyncio.Event()
        self._user_quiet.set()
        # What the user heard of the snippet they cut off, when the client knows.
        self._heard: str | None = None
        # The user's speech cut something off. Roylance must look again if no words follow.
        self._disturbed = False
        # Chat, then its forks. Each works on one task at a time.
        self._chat_agents: list[Agent] = []
        self._slow_backlog: list[WorkRequest] = []
        self._fork: asyncio.Task[None] | None = None
        self._text_count = 0
        self._snippet_count = 0

        self.va = self._add(
            Agent("Roylance", "voice", "fast", list(base_context)),
            "The voice agent starts with the shared context.",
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

    def speech_started(self, heard: str | None = None) -> None:
        """The user started to speak. Roylance must stop.

        `heard` is the part of the current snippet the user heard, when the client knows it.
        """
        self._user_quiet.clear()
        self._heard = heard
        if _active(self._speech_watch):
            self._speech_watch.cancel()
        self._speech_watch = self._start(self._watch_speech())
        if _active(self._speech):
            self._note("The user started speaking. Cancel Roylance's speech.", "cancel")
            self._speech.cancel()
            self._disturbed = True
        for snippet in self._queue:
            self._chat(
                self.va, "info", f'[{snippet.id} dropped before it was spoken: "{snippet.text}"]'
            )
            self._disturbed = True
        self._queue.clear()
        if _active(self._respond):
            self._note("Cancel the reply Roylance was planning. It is stale.", "cancel")
            self._respond.cancel()
            # A cancelled task is not done until the loop runs. Forget it now.
            self._respond = None
            self._respond_again = False
            self._trace.emit(self.va.name, "state", "Planning cancelled.", state="idle")
            self._disturbed = True
        if _active(self._flush):
            self._flush.cancel()
            self._flush = None
            self._disturbed = True

    def speech_continues(self) -> None:
        """The user is still speaking. Restart the noise watch, if one runs. Nothing else."""
        if _active(self._speech_watch):
            self._speech_watch.cancel()
            self._speech_watch = self._start(self._watch_speech())

    async def _watch_speech(self) -> None:
        await asyncio.sleep(SPEECH_TIMEOUT)
        if self._user_quiet.is_set():
            return
        self._note(
            f"The user's speech gave no words in {SPEECH_TIMEOUT:.0f}s. Treat it as noise.",
            "cancel",
        )
        self._disturbed = True
        self._speech_watch = None
        self.speech_abandoned()

    def utterance(self, text: str) -> None:
        """The user's finished utterance, as text."""
        text = text.strip()
        if not text:
            self.speech_abandoned()
            return
        if self._user_quiet.is_set():
            self.speech_started()
        self._end_speech_watch()
        self._user_quiet.set()
        self._disturbed = False
        self._chat(self.va, "user", text)
        self._deliver_reports()
        self._dispatch(text)
        self._request_response()

    def speech_abandoned(self) -> None:
        """The user's speech gave no words: a cough, or noise."""
        self._end_speech_watch()
        self._user_quiet.set()
        if not self._disturbed:
            return
        self._disturbed = False
        self._note("No words followed. Let Roylance carry on.", "cancel")
        self._deliver_reports()
        self._request_response()

    def words_lost(self) -> None:
        """The user spoke, but speech recognition failed. Roylance tells them."""
        self._end_speech_watch()
        self._user_quiet.set()
        self._disturbed = False
        self._chat(
            self.va,
            "info",
            "[The user spoke, but speech recognition failed. Their words are lost. "
            "Tell them, and ask them to say it again.]",
        )
        self._request_response()

    def _end_speech_watch(self) -> None:
        if _active(self._speech_watch):
            self._speech_watch.cancel()
        self._speech_watch = None

    async def settle(self) -> None:
        """Wait until every agent is idle and nothing is queued. Raise if a task failed."""
        while self._tasks and not self._failed:
            await asyncio.wait(set(self._tasks), return_when=asyncio.FIRST_EXCEPTION)
        if self._failed:
            raise self._failed[0]

    def close(self) -> None:
        """End the call. Every agent stops."""
        self._closed = True
        for task in list(self._tasks):
            task.cancel()

    # --- Utterances ---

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
        self._slow_backlog.append(request)
        if not self._chat_agents or any(not a.busy for a in self._chat_agents):
            self._feed_chat_agent()
            return
        if len(self._chat_agents) < MAX_CHAT_AGENTS:
            # The user may still be giving instructions. Fork once they stop.
            if _active(self._fork):
                self._fork.cancel()
            self._fork = self._start(self._fork_after_quiet())
            self._note(
                f"Every chat agent is busy. Fork one when the user has been quiet "
                f"{FORK_SETTLE:.0f}s.",
                "spawn",
            )
            self._chat(
                self.va,
                "info",
                f"[{CHAT_AGENT} is busy. A second chat agent starts on the user's words "
                "once they stop speaking.]",
            )
        else:
            self._note("Every chat agent is busy. The first to finish gets the utterance.", "spawn")
            self._chat(
                self.va,
                "info",
                "[Every chat agent is busy. The first to finish gets the user's words.]",
            )

    async def _fork_after_quiet(self) -> None:
        await asyncio.sleep(FORK_SETTLE)
        await self._user_quiet.wait()
        self._fork = None
        self._feed_chat_agent()

    def _feed_chat_agent(self) -> None:
        """Give every utterance that waits to an idle chat agent, or to a new fork, as one task."""
        if not self._slow_backlog:
            return
        requests, self._slow_backlog = self._slow_backlog, []
        task = "\n".join(request.task for request in requests)
        idle = [a for a in self._chat_agents if not a.busy]
        if idle:
            agent = idle[0]
            self._note(f"Give {agent.name} the {len(requests)} utterance(s) that waited.", "spawn")
            self._assign(agent, task)
        elif not self._chat_agents:
            self._note("Start the slow chat agent on the utterance.", "spawn")
            agent = self._spawn_text("slow", task, None, name=CHAT_AGENT)
            self._chat_agents.append(agent)
        else:
            name = f"{CHAT_AGENT}{len(self._chat_agents) + 1}"
            self._note(f"Fork {name} from {CHAT_AGENT} for the words that waited.", "fork")
            agent = self._spawn_text("slow", task, self._chat_agents[0], name=name)
            self._chat_agents.append(agent)
        for request in requests:
            self._started(request, agent, tell=request is requests[-1])

    # --- Text agents ---

    def _text_agents(self, tier: Tier) -> list[Agent]:
        return [a for a in self.agents.values() if a.kind == "text" and a.tier == tier]

    def _latest(self, tier: Tier) -> Agent | None:
        agents = self._text_agents(tier)
        return agents[-1] if agents else None

    def _spawn_text(
        self,
        tier: Tier,
        task: str,
        parent: Agent | None,
        request: WorkRequest | None = None,
        name: str | None = None,
    ) -> Agent:
        if name is None:
            self._text_count += 1
            name = f"TA{self._text_count}({'F' if tier == 'fast' else 'S'})"
        chat = list(parent.chat) if parent else list(self._base)
        origin = f"Forked from {parent.name} with its whole chat." if parent else "Fresh agent."
        agent = self._add(Agent(name, "text", tier, chat, parent.name if parent else None), origin)
        self._assign(agent, task, request)
        return agent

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

    def _started(self, request: WorkRequest, agent: Agent, tell: bool = True) -> None:
        request.started.append(agent.name)
        if _active(request.watch):
            request.watch.cancel()
        if tell:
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
        filed = looked = False
        try:
            while (action := await model.step(agent.chat)) is not None:
                if isinstance(action, ToolCall):
                    looked = True
                    self._chat(agent, "tool", action.command)
                    self._chat(agent, "result", await self._tools.run(action.command))
                else:
                    filed = True
                    self._file(agent, action)
                    if action.last:
                        break
            if looked and not filed:
                # It searched and found nothing. The voice agent must not think it still works.
                self._chat(self.va, "info", f"[{agent.name} finished and found nothing to report.]")
        finally:
            agent.busy = False
            if not self._closed:
                self._trace.emit(agent.name, "state", "Task finished. Goes idle.", state="idle")
                if agent in self._chat_agents:
                    self._feed_chat_agent()

    def _file(self, agent: Agent, report: Report) -> None:
        if agent.tier == "fast" and report.completeness == "complete":
            self._note(
                f"{agent.name} marked its report complete. Fast agents report "
                "single facts, so it is filed as specific.",
                "spawn",
            )
            report = Report(report.text, "specific")
        now = asyncio.get_running_loop().time()
        entry = self.reports.file(agent.name, report, now)
        self._chat(agent, "report", report.text, completeness=report.completeness, filed=entry.id)
        self._ask_reporter(entry)
        self._on_report(agent, entry)

    # --- Reports and debouncing ---

    def _on_report(self, agent: Agent, entry: Entry) -> None:
        now = asyncio.get_running_loop().time()
        report = entry.report
        if report.completeness == "complete":
            self.reports.show(entry.id)
            self._start(self._absorb(agent, entry))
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
        count = len(self.reports.pending())
        if not count:
            return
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
            try:
                verdicts = await self._reporter.review(
                    batch, self.reports.everything(), list(self.va.chat)
                )
            finally:
                if not self._closed:
                    self._trace.emit(self._curator.name, "state", "Review over.", state="idle")
            for verdict in verdicts:
                # Each verdict is checked against the store as the earlier ones left it.
                entries = self.reports.everything()
                if not 0 <= verdict.entry_id < verdict.by < len(entries):
                    continue
                old = entries[verdict.entry_id]
                if old.hidden or entries[verdict.by].hidden:
                    continue
                seen_it = "Roylance already saw it." if old.shown else "Roylance never sees it."
                if verdict.wrong:
                    self.reports.contradict(old.id, verdict.by)
                    self._chat(
                        self._curator,
                        "verdict",
                        f"#{old.id} is wrong. #{verdict.by} contradicts it. "
                        f"{verdict.why} {seen_it}",
                        kind="contradict",
                        entry=old.id,
                        by=verdict.by,
                    )
                    if old.shown:
                        self._retract(old, entries[verdict.by])
                    continue
                self.reports.supersede(old.id, verdict.by)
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

    def _retract(self, old: Entry, by: Entry) -> None:
        """Tell the voice agent that a report it saw is wrong. It may have said it aloud."""
        self._chat(
            self.va,
            "info",
            f'[The report "{old.report.text[:200]}" from {old.source} was wrong. '
            f"{by.source} corrects it: {by.report.text[:400]}]",
        )
        if self._user_quiet.is_set():
            self._request_response()

    # --- The voice agent ---

    def _request_response(self) -> None:
        if _active(self._respond):
            self._respond_again = True
            return
        self._respond = self._start(self._respond_loop())

    async def _respond_loop(self) -> None:
        va = self.va
        while True:
            self._respond_again = False
            self._trace.emit(va.name, "state", "Reads its context and decides.", state="working")
            # Lines still in the queue are shown as not yet said. A new line replaces them.
            queued = {id(s.msg) for s in self._queue}
            context = [Msg("queued", m.text) if id(m) in queued else m for m in va.chat]
            try:
                reply = await self._voice_model.respond(context)
            except Exception:
                self._trace.emit(va.name, "state", "The voice model failed.", state="idle")
                if self._respond_again:
                    # More arrived during the failed call. It still needs a reply.
                    self._respond = None
                    self._request_response()
                raise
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
        new_id = f"S{self._snippet_count}"
        now = asyncio.get_running_loop().time()
        # The voice agent saw the queued lines as not yet said. Its new line replaces them.
        for old in self._queue:
            va.chat[:] = [m for m in va.chat if m is not old.msg]
            self._speech_end -= old.seconds
            self._chat(va, "info", f"[{old.id} was replaced by {new_id} before it was spoken.]")
        self._queue.clear()
        self._chat(va, "assistant", text, kind="plan", snippet=new_id, state="idle")
        snippet = Snippet(new_id, text, self._speaker.seconds(text), va.chat[-1])
        self._queue.append(snippet)
        self._speech_end = max(now, self._speech_end) + snippet.seconds
        if not _active(self._speech):
            self._speech = self._start(self._speak())

    async def _speak(self) -> None:
        loop = asyncio.get_running_loop()
        while self._queue:
            await self._user_quiet.wait()
            snippet = self._queue.pop(0)
            name = self.va.name
            started = loop.time()
            waiting = sum(queued.seconds for queued in self._queue)
            self._speech_end = started + snippet.seconds + waiting
            self._trace.emit(
                name, "say_start", snippet.text, snippet=snippet.id, dur=snippet.seconds
            )
            try:
                await self._speaker.say(snippet.id, snippet.text)
            except asyncio.CancelledError:
                at = loop.time() - started
                heard = self._heard
                if heard is None:
                    words = snippet.text.split()
                    heard = " ".join(words[: int(len(words) * min(at / snippet.seconds, 1.0))])
                self._speech_end = loop.time()
                if not self._closed:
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
            self._speech_end = loop.time() + sum(queued.seconds for queued in self._queue)
            self._trace.emit(name, "say_end", f"{snippet.id} finished.", snippet=snippet.id)

    def _delegate(self, task: str) -> None:
        parent = self._latest("fast")
        origin = f"Fork {parent.name}, so the new agent starts with what it saw." if parent else ""
        self._note(f"Roylance asked for a text agent. {origin}", "fork")
        self._spawn_text("fast", task, parent, self._open(task, "voice"))

    # --- Complete reports ---

    async def _absorb(self, source: Agent, entry: Entry) -> None:
        """Put a complete report into the voice agent's context, and ask for a spoken summary.

        The reports it covers leave the context first, so the context holds each fact once.
        """
        async with self._absorb_lock:
            if _active(self._review):
                self._note(
                    f"{source.name} sent a complete report. Give the reporter up to "
                    f"{REVIEW_WAIT:.0f}s to review it first.",
                    "swap",
                )
                await asyncio.wait([self._review], timeout=REVIEW_WAIT)
            va = self.va
            hidden = {e.id for e in self.reports.everything() if e.hidden}
            kept = [m for m in va.chat if m.report_id not in hidden]
            dropped = len(va.chat) - len(kept)
            va.chat[:] = kept
            without = f" Take out the {dropped} report(s) it supersedes." if dropped else ""
            self._note(
                f"{source.name} sent a complete report ({len(entry.report.text)} characters). "
                f"Put it in Roylance's context.{without}",
                "swap",
            )
            self._trace.emit(
                va.name,
                "context",
                f"Context rebuilt without {dropped} superseded report(s).",
                chat=[asdict(m) for m in va.chat],
            )
            self._show(va, entry)
            if self._summariser is not None:
                recent = [m for m in va.chat if m.role in ("user", "assistant")][-3:]
                self._start(self._summarise(entry.report.text, recent))

    async def _summarise(self, report: str, recent: list[Msg]) -> None:
        """Ask for the complete report as speech, and file the answer as a report."""
        assert self._summariser is not None
        agent = self.agents.get(SUMMARY_AGENT) or self._add(
            Agent(SUMMARY_AGENT, "summary", "fast", []),
            "The summary agent turns a complete report into two or three spoken sentences.",
        )
        self._chat(agent, "task", f"Summarise a report of {len(report)} characters.")
        self._trace.emit(agent.name, "state", "Writes the summary.", state="working")
        try:
            summary = await self._summariser.summarise(report, recent)
        finally:
            if not self._closed:
                self._trace.emit(agent.name, "state", "Summary over.", state="idle")
        if summary is not None:
            self._file(agent, summary)

    def spoken_log(self) -> str:
        """What was said on the call, with Roylance's reports and engine notes. For Chat."""
        labels = {
            "user": "USER SAID",
            "assistant": "ROYLANCE SAID",
            "queued": "ROYLANCE PLANNED, NOT YET SAID",
            "report": "REPORT TO ROYLANCE",
            "info": "ENGINE NOTE",
        }
        roylance = self.agents["Roylance"]
        lines = [f"{labels[m.role]}: {m.text}" for m in roylance.chat if m.role in labels]
        return "\n".join(lines) or "Nothing has been said on the call yet."

    # --- Helpers ---

    def _add(self, agent: Agent, text: str) -> Agent:
        self.agents[agent.name] = agent
        self._trace.emit(
            agent.name,
            "spawn",
            text,
            agent_kind=agent.kind,
            tier=agent.tier,
            parent=agent.parent,
            chat=[asdict(m) for m in agent.chat],
            state="idle",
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
        """Put a report from the store into the voice agent's context."""
        report = entry.report
        text = report.text
        if len(text) > SHOWN_CHARS:
            text = f"{text[:SHOWN_CHARS]}\n[cut: {len(report.text) - SHOWN_CHARS} more characters]"
        self._chat(
            va,
            "report",
            f"{entry.source} ({report.completeness}): {text}",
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
            if not self._closed:
                self._trace.emit("Engine", "error", f"{type(error).__name__}: {error}")


def _active(task: asyncio.Task[None] | None) -> TypeGuard[asyncio.Task[None]]:
    return task is not None and not task.done()
