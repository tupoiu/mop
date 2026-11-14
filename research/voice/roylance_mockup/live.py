"""Real models behind the engine's protocols, with every response recorded.

A model call blocks the event loop, so virtual time stands still while it runs.
The call's measured latency is then slept in virtual time. The engine sees a
model that answered after its real latency, and the run stays on the virtual clock.

Responses are stored in `recordings/`. A second run with the same prompts replays them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .engine import Msg, Reply, Report, ToolCall
from .reports import Entry, Supersede

Call = Callable[[str, str, str], tuple[str, float]]

TOOLS = "ls PATH, cat PATH, head -n N PATH, grep -n PATTERN PATH, wc -l PATH, find PATH"

# Roylance's system prompt. Edit the Markdown file, not this module.
VOICE_SYSTEM = (Path(__file__).parent / "roylance_system.md").read_text()

TEXT_COMMON = f"""\
You work behind a voice assistant on a live call about the code repo at ./repo.
You cannot speak to the user. You send reports. The voice assistant decides what to say.
Your tools are read-only shell commands: {TOOLS}.
Your chat so far is shown to you. It may begin with work copied from another agent.

Reply with your next action and nothing else, in one of these three forms.
To run a tool, one line:
TOOL: <one command>
To send a report, a header line, then the report on the lines after it:
REPORT <low|specific|complete|spoken>:
<the report>
To stop, one line:
DONE
Use "spoken" only when the task asks for something to be said aloud. Such a report is two \
or three short spoken sentences with no markdown, and then you are done."""

FAST_SYSTEM = f"""\
You are a FAST text agent. The user is waiting on the line right now.
{TEXT_COMMON}

Your job is to hand the voice assistant single facts it can say at once. Stay narrow.
A slower agent reads everything and writes the overall answer. If you write it too, the \
voice assistant gets the same answer several times and the user waits while it sorts them out.

- A fact is one thing you read directly in a tool result: a name, a count, a line of code.
- One fact per report, in one sentence of at most 20 words, with completeness "specific".
- Report a fact as soon as a tool result gives you one. Do not save facts up.
- Do not answer the user's question as a whole. Do not conclude, explain or describe how \
parts fit together.
- Never report something that is already in your chat, in your own words or anyone else's.
- If your chat already holds the fact the task asks for, report it without running a tool.
- Each new task gives you a fresh budget of three tool calls. Work copied from another \
agent does not count against it. Stop when you have nothing new: one or two reports is normal.

Examples of good reports, from other calls:
Task "Is this thing containerised?", after ls showed a Dockerfile:
REPORT specific:
There is a Dockerfile at the top level, next to a docker-compose.yml.

Task "What database does it use?", after a grep of settings.py:
REPORT specific:
settings.py sets the database engine to PostgreSQL.

Task "How big is the test suite?", after wc:
REPORT specific:
The tests folder has 14 files and about 2,300 lines.

A report that is too broad. It concludes, and it packs in five facts:
REPORT specific:
Yes, it is containerised. The Dockerfile builds a Python image, compose wires it to \
Postgres and Redis, and the entrypoint runs migrations before it starts the server."""

SLOW_SYSTEM = f"""\
You are a SLOW, thorough text agent. Other agents give the quick answers.
{TEXT_COMMON}

Read everything relevant before you conclude. Once you have a first picture, send one short \
report with completeness "low" that says what you have and what you have not checked. \
Then keep reading. Finish with exactly one report with completeness "complete": a whole \
written report of a few short paragraphs covering what exists, how it fits together, the \
gaps, and your confidence. Then you are done."""

REPORTER_SYSTEM = """\
You curate a store of reports that text agents file during a voice call.
You are told which reports are new, every visible report, and which reports the voice \
assistant has seen. Decide which older reports a newer report makes redundant.
Supersede a report only when the newer one contains everything useful in it.
A report written to be spoken aloud does not supersede a written report, and is not superseded.

Reply with one JSON object and nothing else:
{"supersede": [{"id": <older report id>, "by": <newer report id>, "why": "<one short sentence>"}]}
Use an empty list when nothing is redundant."""


class Recorder:
    """Run a model call once and keep its response and latency on disk."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._saved: dict[str, dict[str, Any]] = (
            json.loads(path.read_text()) if path.exists() else {}
        )
        self.fresh = 0

    def call(self, backend: Call, model: str, system: str, prompt: str) -> tuple[str, float]:
        key = hashlib.sha1(f"{model}\n{system}\n{prompt}".encode()).hexdigest()
        if key not in self._saved:
            text, seconds = backend(model, system, prompt)
            self._saved[key] = {"model": model, "seconds": round(seconds, 3), "text": text}
            self._path.parent.mkdir(exist_ok=True)
            self._path.write_text(json.dumps(self._saved, indent=1))
            self.fresh += 1
        saved = self._saved[key]
        return saved["text"], saved["seconds"]


def claude_cli(model: str, system: str, prompt: str) -> tuple[str, float]:
    """One response from the `claude` command, with tools and project settings off."""
    with tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(
            [
                *("claude", "-p", "--model", model, "--system-prompt", system, "--tools", ""),
                *("--strict-mcp-config", "--setting-sources", "", "--output-format", "json"),
            ],
            input=prompt.encode(),
            cwd=empty,
            check=True,
            capture_output=True,
        )
    result = json.loads(done.stdout)
    return result["result"], result["duration_api_ms"] / 1000


def openrouter(model: str, system: str, prompt: str) -> tuple[str, float]:
    """One response from OpenRouter. The latency is the whole request."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    request = urllib.request.Request(
        os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1") + "/chat/completions",
        data=json.dumps({"model": model, "messages": messages}).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
            "Content-Type": "application/json",
        },
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:400]
        raise RuntimeError(f"OpenRouter refused the request: {error.code} {detail}") from error
    return body["choices"][0]["message"]["content"] or "", time.perf_counter() - started


def _json(text: str) -> dict[str, Any]:
    """The first JSON object in a model's reply. Empty when there is none."""
    found = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        parsed = json.loads(found.group(0)) if found else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _action(text: str) -> ToolCall | Report | None:
    """Read a text agent's reply. Anything unreadable ends the task."""
    lines = [line for line in text.strip().splitlines() if not line.startswith("```")]
    head = lines[0].strip() if lines else ""
    if head.upper().startswith("TOOL:"):
        return ToolCall(head[5:].strip())
    report = re.match(r"REPORT\s+(low|specific|complete|spoken)\s*:\s*(.*)", head, re.IGNORECASE)
    body = "\n".join([report.group(2), *lines[1:]]).strip() if report else ""
    if report and body:
        return Report(body, report.group(1).lower())  # type: ignore[arg-type]
    return None


LABELS = {
    "system": "CALL SETUP",
    "user": "USER SAID",
    "assistant": "YOU SAID",
    "report": "REPORT",
    "info": "ENGINE NOTE",
    "task": "TASK",
    "tool": "YOU RAN",
    "result": "RESULT",
}


def _transcript(chat: list[Msg]) -> str:
    return "\n\n".join(f"{LABELS.get(m.role, m.role.upper())}: {m.text}" for m in chat)


class LiveModel:
    def __init__(self, recorder: Recorder, backend: Call, model: str, system: str) -> None:
        self._recorder = recorder
        self._backend = backend
        self.model = model
        self._system = system

    async def ask(self, prompt: str) -> dict[str, Any]:
        text, seconds = self._recorder.call(self._backend, self.model, self._system, prompt)
        await asyncio.sleep(seconds)
        return _json(text)


class LiveVoiceModel(LiveModel):
    async def respond(self, context: list[Msg]) -> Reply:
        reply = await self.ask(_transcript(context))
        return Reply(reply.get("say") or None, reply.get("delegate") or None)


class LiveTextModel(LiveModel):
    """A text agent. It stops after `limit` actions on one task."""

    def __init__(
        self, recorder: Recorder, backend: Call, model: str, system: str, limit: int
    ) -> None:
        super().__init__(recorder, backend, model, system)
        self._limit = limit

    async def step(self, chat: list[Msg]) -> ToolCall | Report | None:
        task_at = max(i for i, m in enumerate(chat) if m.role == "task")
        if sum(1 for m in chat[task_at:] if m.role in ("tool", "report")) >= self._limit:
            return None
        text, seconds = self._recorder.call(
            self._backend, self.model, self._system, _transcript(chat)
        )
        await asyncio.sleep(seconds)
        return _action(text)


class LiveReporter(LiveModel):
    async def review(
        self, new: list[Entry], store: list[Entry], seen: list[Msg]
    ) -> list[Supersede]:
        visible = [e for e in store if not e.hidden]
        shown = sorted(m.report_id for m in seen if m.report_id is not None)
        prompt = (
            f"New reports: {', '.join(f'#{e.id}' for e in new)}\n"
            f"The voice assistant has seen: {', '.join(f'#{i}' for i in shown) or 'none'}\n\n"
            + "\n\n".join(
                f"#{e.id} from {e.source}, completeness {e.report.completeness}:\n{e.report.text}"
                for e in visible
            )
        )
        ids = {e.id for e in visible}
        verdicts = (await self.ask(prompt)).get("supersede") or []
        return [
            Supersede(v["id"], v["by"], str(v.get("why", "")))
            for v in verdicts
            if isinstance(v, dict)
            and v.get("id") in ids
            and v.get("by") in ids
            and v["id"] != v["by"]
        ]
