"""OpenRouter backend: streaming chat completions with in-process tool calls.

See `specs/pluggable-backends/spec.md`. OpenRouter keeps no conversation
state, so every turn replays the stored transcript.
"""

import json
import logging
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypedDict, TypeGuard

import httpx

from app.backends.base import (
    DEFAULT_WEB,
    AssistantText,
    BackendEvent,
    Completed,
    Delta,
    ToolCall,
    ToolResult,
    WebAccess,
)
from app.config import Settings
from app.sqlite_dal import MessageRow, Role, message_text
from app.system_prompt import read_system_prompt
from app.tools._context import ToolContext
from app.tools._openai import FunctionToolset, function_toolset, parse_arguments

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
# Bound replay cost the same way the ally transcript is bounded.
_HISTORY_MESSAGE_CAP = 60
# Replay limits. A block's HTML would otherwise be re-sent on every later turn.
_REPLAY_ARG_CHARS = 2_000
_REPLAY_RESULT_CHARS = 4_000
# Model requests per turn that may run tools.
MAX_TOOL_ROUNDS = 8
TOOL_LIMIT_MESSAGE = (
    f"(Stopped: the tool-call limit of {MAX_TOOL_ROUNDS} rounds for one turn was reached.)"
)


class _ChatMessage(TypedDict):
    role: Role | Literal["system"]
    content: str


class _FunctionCall(TypedDict):
    name: str
    arguments: str


class _ToolCallEntry(TypedDict):
    id: str
    type: Literal["function"]
    function: _FunctionCall


class _AssistantToolCalls(TypedDict):
    role: Literal["assistant"]
    content: str | None
    tool_calls: list[_ToolCallEntry]


class _ToolMessage(TypedDict):
    role: Literal["tool"]
    tool_call_id: str
    content: str


_Message = _ChatMessage | _AssistantToolCalls | _ToolMessage


# ---------------------------------------------------------------------------
# History replay
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _StoredCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class _StoredResult:
    tool_use_id: str
    output: str


def _parse_tool_row(row: MessageRow) -> _StoredCall | _StoredResult | None:
    try:
        payload = json.loads(row.content_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    if row.kind == "tool_call":
        id_, name, input_ = payload.get("id"), payload.get("name"), payload.get("input")
        if isinstance(id_, str) and id_ and isinstance(name, str) and isinstance(input_, dict):
            return _StoredCall(id=id_, name=name, input=input_)
    elif row.kind == "tool_result":
        id_, output = payload.get("tool_use_id"), payload.get("output")
        if isinstance(id_, str) and id_ and isinstance(output, str):
            return _StoredResult(tool_use_id=id_, output=output)
    return None


def _shorten_strings(value: Any) -> Any:
    """Replace every long string inside call arguments with a placeholder."""
    if isinstance(value, str) and len(value) > _REPLAY_ARG_CHARS:
        return f"[{len(value)} characters omitted from history]"
    if isinstance(value, dict):
        return {key: _shorten_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shorten_strings(item) for item in value]
    return value


def _shorten_output(output: str) -> str:
    if len(output) <= _REPLAY_RESULT_CHARS:
        return output
    # A bare "truncated" made the model think it never read the rest. It then took back
    # facts it had quoted correctly.
    return output[:_REPLAY_RESULT_CHARS] + (
        f"\n[Shortened in this replay. The tool returned {len(output):,} characters, "
        "and you read all of them in that turn. Run the tool again to see the rest.]"
    )


def _tool_exchange(
    calls: list[_StoredCall], results: list[_StoredResult], text: str | None
) -> list[_Message]:
    """One assistant ``tool_calls`` message and its ``tool`` messages. Unpaired rows drop."""
    outputs: dict[str, str] = {}
    for result in results:
        outputs.setdefault(result.tool_use_id, result.output)
    paired: list[_StoredCall] = []
    seen: set[str] = set()
    for call in calls:
        if call.id in outputs and call.id not in seen:
            seen.add(call.id)
            paired.append(call)
    if not paired:
        return []
    entries = [
        _ToolCallEntry(
            id=call.id,
            type="function",
            function=_FunctionCall(
                name=call.name, arguments=json.dumps(_shorten_strings(call.input))
            ),
        )
        for call in paired
    ]
    exchange: list[_Message] = [
        _AssistantToolCalls(role="assistant", content=text, tool_calls=entries)
    ]
    exchange.extend(
        _ToolMessage(role="tool", tool_call_id=call.id, content=_shorten_output(outputs[call.id]))
        for call in paired
    )
    return exchange


def _replay_units(history: list[MessageRow], with_tools: bool) -> list[list[_Message]]:
    """Group the transcript into units the history cap must not split."""
    units: list[list[_Message]] = []
    calls: list[_StoredCall] = []
    results: list[_StoredResult] = []

    def flush() -> None:
        if not calls and not results:
            return
        # The assistant text just before the calls belongs to the same message.
        text: str | None = None
        last = units[-1] if units else None
        if last is not None and len(last) == 1 and _is_assistant_text(last[0]):
            text = last[0]["content"]
        exchange = _tool_exchange(calls, results, text)
        if exchange:
            if text is not None:
                units.pop()
            units.append(exchange)
        calls.clear()
        results.clear()

    for row in history:
        if row.kind == "text":
            flush()
            text = message_text(row)
            if text.strip():
                units.append([_ChatMessage(role=row.role, content=text)])
        elif with_tools and row.kind in ("tool_call", "tool_result"):
            item = _parse_tool_row(row)
            if isinstance(item, _StoredCall):
                # A call after a result starts the next model round.
                if results:
                    flush()
                calls.append(item)
            elif isinstance(item, _StoredResult):
                results.append(item)
    flush()
    return units


def _is_assistant_text(message: _Message) -> TypeGuard[_ChatMessage]:
    return message["role"] == "assistant" and "tool_calls" not in message


def build_messages(
    history: list[MessageRow],
    prompt: str,
    *,
    with_tools: bool = False,
    system: str | None = None,
) -> list[_Message]:
    """Replay the stored transcript as OpenAI-style chat messages.

    Tool rows are replayed only ``with_tools``. A request without tool
    definitions must not carry tool messages. Unpaired calls and results drop.
    ``prompt`` is appended only when the history does not already end with it.
    The caller persists the user message before the turn starts.
    """
    kept: list[list[_Message]] = []
    size = 0
    for unit in reversed(_replay_units(history, with_tools)):
        if size + len(unit) > _HISTORY_MESSAGE_CAP:
            break
        kept.append(unit)
        size += len(unit)
    messages = [message for unit in reversed(kept) for message in unit]
    if not messages or messages[-1] != _ChatMessage(role="user", content=prompt):
        messages.append(_ChatMessage(role="user", content=prompt))
    if system:
        # Not part of the stored history. It leads every request.
        messages.insert(0, _ChatMessage(role="system", content=system))
    return messages


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------


def _parse_sse_line(line: str) -> dict[str, Any] | None:
    """Return the JSON payload of a ``data:`` line, or None to skip it."""
    if not line.startswith("data:"):
        return None
    data = line[len("data:") :].strip()
    if not data or data == "[DONE]":
        return None
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError:
        logger.debug("skipping unparseable OpenRouter SSE line: %r", line)
        return None
    return parsed if isinstance(parsed, dict) else None


@dataclass
class _PendingCall:
    """A tool call assembled from streamed fragments."""

    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class _Round:
    """What one model request streamed back."""

    text: list[str] = field(default_factory=list)
    calls: dict[int, _PendingCall] = field(default_factory=dict)
    completion_id: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)

    def add_tool_call_fragment(self, fragment: dict[str, Any]) -> None:
        # Fragments of one call share an index. The id and name arrive once.
        index = fragment.get("index")
        if not isinstance(index, int):
            index = len(self.calls)
        call = self.calls.setdefault(index, _PendingCall())
        if isinstance(fragment.get("id"), str) and not call.id:
            call.id = fragment["id"]
        function = fragment.get("function") or {}
        if isinstance(function.get("name"), str) and not call.name:
            call.name = function["name"]
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            call.arguments += arguments
        elif isinstance(arguments, dict):
            call.arguments += json.dumps(arguments)


class _ToolsUnsupportedError(RuntimeError):
    """The model has no endpoint that supports tool use."""


def _sum_usage(total: dict[str, Any], add: dict[str, Any]) -> dict[str, Any]:
    """Add numeric usage fields. Other fields take the latest value."""
    merged = dict(total)
    for key, value in add.items():
        old = merged.get(key)
        if _is_number(value) and _is_number(old):
            merged[key] = old + value
        elif isinstance(value, dict) and isinstance(old, dict):
            merged[key] = _sum_usage(old, value)
        else:
            merged[key] = value
    return merged


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


class OpenRouterBackend:
    name = "openrouter"
    # OpenRouter's web plugin is paid per result. It is not offered.
    web_search = False

    def __init__(self) -> None:
        # Model slugs that rejected tools. Later turns skip tools for them.
        self._no_tool_models: set[str] = set()

    def get_model(self, settings: Settings) -> str:
        return settings.openrouter_model

    def with_model(self, settings: Settings, model: str) -> Settings:
        return replace(settings, openrouter_model=model)

    def _headers(self, settings: Settings) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {settings.openrouter_api_key}",
            "Content-Type": "application/json",
        }

    async def _stream_round(
        self, client: httpx.AsyncClient, settings: Settings, body: dict[str, Any], round_: _Round
    ) -> AsyncGenerator[Delta, None]:
        """Stream one request. Text goes out as deltas. Everything is collected in ``round_``."""
        async with client.stream(
            "POST",
            f"{settings.openrouter_base_url}/chat/completions",
            headers=self._headers(settings),
            json=body,
        ) as response:
            if response.status_code >= 400:
                detail = (await response.aread()).decode(errors="replace")[:500]
                message = f"OpenRouter returned {response.status_code}: {detail}"
                tools_rejected = response.status_code in (400, 404) and "tool" in detail.lower()
                if "tools" in body and tools_rejected:
                    raise _ToolsUnsupportedError(message)
                raise RuntimeError(message)
            async for line in response.aiter_lines():
                payload = _parse_sse_line(line)
                if payload is None:
                    continue
                if isinstance(payload.get("id"), str):
                    round_.completion_id = payload["id"]
                if isinstance(payload.get("usage"), dict):
                    round_.usage = payload["usage"]
                for choice in payload.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        round_.text.append(text)
                        yield Delta(text=text)
                    for fragment in delta.get("tool_calls") or []:
                        if isinstance(fragment, dict):
                            round_.add_tool_call_fragment(fragment)

    async def stream(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
        web: WebAccess = DEFAULT_WEB,
        tool_context: ToolContext | None = None,
    ) -> AsyncGenerator[BackendEvent, None]:
        # ``web`` is ignored: OpenRouter's web plugin is paid and not offered.
        model = settings.openrouter_model
        toolset = function_toolset(tool_context)
        use_tools = bool(toolset.definitions) and model not in self._no_tool_models
        system = read_system_prompt(settings.system_prompt_file)
        messages = build_messages(history, prompt, with_tools=use_tools, system=system)
        completion_id = resume_id or ""
        usage: dict[str, Any] = {}

        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
            for round_no in range(1, MAX_TOOL_ROUNDS + 2):
                body: dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                if use_tools:
                    body["tools"] = toolset.definitions
                round_ = _Round()
                try:
                    async for delta in self._stream_round(client, settings, body, round_):
                        yield delta
                except _ToolsUnsupportedError:
                    if round_no > 1:
                        raise
                    logger.warning("model %s does not support tools; retrying without", model)
                    self._no_tool_models.add(model)
                    use_tools = False
                    messages = build_messages(history, prompt, system=system)
                    body.pop("tools")
                    body["messages"] = messages
                    round_ = _Round()
                    async for delta in self._stream_round(client, settings, body, round_):
                        yield delta

                completion_id = round_.completion_id or completion_id
                usage = _sum_usage(usage, round_.usage)
                text = "".join(round_.text)
                if text:
                    yield AssistantText(text=text)
                # Calls are ignored when no tools were offered.
                if not round_.calls or not use_tools:
                    break
                if round_no > MAX_TOOL_ROUNDS:
                    logger.warning(
                        "tool-call limit of %d rounds reached with model %s", MAX_TOOL_ROUNDS, model
                    )
                    yield Delta(text=f"\n\n{TOOL_LIMIT_MESSAGE}" if text else TOOL_LIMIT_MESSAGE)
                    yield AssistantText(text=TOOL_LIMIT_MESSAGE)
                    break
                async for event in self._run_calls(round_, round_no, text, toolset, messages):
                    yield event

        yield Completed(session_id=completion_id, usage=usage, is_error=False)

    async def _run_calls(
        self,
        round_: _Round,
        round_no: int,
        text: str,
        toolset: FunctionToolset,
        messages: list[_Message],
    ) -> AsyncGenerator[BackendEvent, None]:
        """Report and run one round's calls. Append the exchange to ``messages``."""
        calls = [round_.calls[index] for index in sorted(round_.calls)]
        entries: list[_ToolCallEntry] = []
        for position, call in enumerate(calls):
            call.id = call.id or f"call_{round_no}_{position}"
            parsed = parse_arguments(call.arguments)
            yield ToolCall(id=call.id, name=call.name, input=parsed or {})
            # Invalid arguments go back as {}. Providers may reject invalid JSON.
            arguments = json.dumps(parsed or {})
            entries.append(
                _ToolCallEntry(
                    id=call.id,
                    type="function",
                    function=_FunctionCall(name=call.name, arguments=arguments),
                )
            )
        messages.append(
            _AssistantToolCalls(role="assistant", content=text or None, tool_calls=entries)
        )
        for call in calls:
            output, is_error = await toolset.call(call.name, call.arguments)
            yield ToolResult(tool_use_id=call.id, output=output, is_error=is_error)
            messages.append(_ToolMessage(role="tool", tool_call_id=call.id, content=output))

    async def complete(
        self, settings: Settings, *, prompt: str, model: str, system: str | None = None
    ) -> str:
        messages = [_ChatMessage(role="user", content=prompt)]
        if system:
            messages.insert(0, _ChatMessage(role="system", content=system))
        return await self._reply_text(settings, model, messages)

    async def ask_fork(
        self,
        settings: Settings,
        *,
        prompt: str,
        history: list[MessageRow],
        resume_id: str | None,
    ) -> str:
        # Stateless: the fork is the replayed transcript plus the prompt.
        system = read_system_prompt(settings.system_prompt_file)
        return await self._reply_text(
            settings, settings.openrouter_model, build_messages(history, prompt, system=system)
        )

    async def _reply_text(
        self, settings: Settings, model: str, messages: Sequence[_Message]
    ) -> str:
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
            response = await client.post(
                f"{settings.openrouter_base_url}/chat/completions",
                headers=self._headers(settings),
                json={"model": model, "messages": list(messages)},
            )
            if response.status_code >= 400:
                # The body says why: a guardrail, a bad model slug, no credit.
                raise RuntimeError(
                    f"OpenRouter returned {response.status_code}: {response.text[:500]}"
                )
            payload = response.json()
        choices = payload.get("choices") or []
        if not choices:
            return ""
        content = (choices[0].get("message") or {}).get("content")
        return content if isinstance(content, str) else ""
