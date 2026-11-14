"""Scripted stand-ins for the models, the tools and the speech clock."""

from __future__ import annotations

import asyncio
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass

from .engine import Clip, Msg, Reply, Report, ToolCall
from .reports import Entry, Supersede

Action = ToolCall | Report


@dataclass(frozen=True)
class Step:
    """One scripted model turn: think for a while, then act."""

    think: float
    action: Action | Callable[[list[Msg]], Action]


class ScriptedVoiceModel:
    """A voice model whose replies come from a rule function."""

    def __init__(self, policy: Callable[[list[Msg]], Reply], latency: float) -> None:
        self._policy = policy
        self._latency = latency

    async def respond(self, context: list[Msg]) -> Reply:
        seen = list(context)
        await asyncio.sleep(self._latency)
        return self._policy(seen)


class ScriptedTextModel:
    """A text model that follows a fixed script for each kind of task.

    The script is chosen by a keyword in the task. The position in the script is the
    number of actions the agent has taken since the task arrived.
    """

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
    """A reporter that hides an old report when a rule says a new one covers it."""

    def __init__(self, covers: Callable[[Entry, Entry], str | None], latency: float) -> None:
        self._covers = covers
        self._latency = latency

    async def review(
        self, new: list[Entry], store: list[Entry], seen: list[Msg]
    ) -> list[Supersede]:
        await asyncio.sleep(self._latency)
        return [
            Supersede(old.id, entry.id, why)
            for entry in new
            for old in store
            if old.id < entry.id and not old.hidden and (why := self._covers(entry, old))
        ]


class RepoTools:
    """Read-only shell tools over an in-memory repo."""

    COMMANDS = "ls PATH, cat PATH, head -n N PATH, grep -n PATTERN PATH, wc -l PATH, find PATH"

    def __init__(self, files: dict[str, str], latency: float) -> None:
        self._files = files
        self._latency = latency

    async def run(self, command: str) -> str:
        await asyncio.sleep(self._latency)
        try:
            name, *args = shlex.split(command)
            if {"|", "||", "&&", ";", ">", ">>", "<"} & set(args):
                return "error: one plain command only, no pipes or redirects"
            handler = getattr(self, f"_{name}", None)
            if handler is None:
                return f"error: {name} is not available. Use: {self.COMMANDS}"
            paths = [a.removeprefix("./").rstrip("/") for a in args if not a.startswith("-")]
            return str(handler(paths, args))
        except (KeyError, ValueError, IndexError):
            return f"error: no such file, or bad arguments. Use: {self.COMMANDS}"

    def _under(self, path: str) -> list[str]:
        prefix = "" if path in ("", ".") else path + "/"
        return [p for p in self._files if p == path or p.startswith(prefix)]

    def _ls(self, paths: list[str], _args: list[str]) -> str:
        path = paths[0] if paths else "."
        if path in self._files:
            return path
        prefix = "" if path == "." else path + "/"
        children = {p[len(prefix) :].split("/")[0] for p in self._under(path)}
        if not children:
            raise KeyError(path)
        return "\n".join(sorted(c if prefix + c in self._files else c + "/" for c in children))

    def _find(self, paths: list[str], _args: list[str]) -> str:
        return "\n".join(sorted(self._under(paths[0] if paths else ".")))

    def _cat(self, paths: list[str], _args: list[str]) -> str:
        return "\n".join(self._files[p].rstrip("\n") for p in paths)

    def _head(self, paths: list[str], args: list[str]) -> str:
        counts = [a.lstrip("-") for a in args if a.lstrip("-").isdigit()]
        count = int(counts[0]) if counts else 10
        return "\n".join(self._files[paths[-1]].splitlines()[:count])

    def _grep(self, paths: list[str], _args: list[str]) -> str:
        pattern, *targets = paths
        pattern = pattern.replace("\\|", "|")
        hits = [
            f"{path}:{number}:{line}"
            for target in targets or ["."]
            for path in self._under(target)
            for number, line in enumerate(self._files[path].splitlines(), 1)
            if re.search(pattern, line)
        ]
        return "\n".join(hits) or "(no matches)"

    def _wc(self, paths: list[str], _args: list[str]) -> str:
        return "\n".join(f"{len(self._files[p].splitlines())} {p}" for p in paths)


class EstimateSpeaker:
    """Guess a clip's length from its text. Used when no audio is needed."""

    def clip(self, voice: str, text: str) -> Clip:
        return Clip(f"{voice}-{abs(hash(text)) % 10**8}", round(0.3 + 0.065 * len(text), 3))
