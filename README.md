# Claude Agent Webapp

A small web app that exposes an agent (e.g. Claude) with a streaming chat UI.
The server runs on FastAPI, persists conversation history in SQLite, and talks to a model
through a pluggable **backend**: the Claude Code CLI or OpenRouter. Both offer the local tools.

---

## Table of Contents

1. [Local Run](#local-run)
2. [Backends](#backends)
3. [Access Control / Lock-down](#access-control--lock-down)
4. [Environment Variables](#environment-variables)
5. [HTML Blocks](#html-blocks)
6. [Voice Calls](#voice-calls)
7. [How to Add a New Tool](#how-to-add-a-new-tool)

---

## Local Run

### Prerequisites

| Tool | Minimum version | Install reference |
|------|----------------|-------------------|
| Python | 3.13 | <https://www.python.org/downloads/> (the app runs on 3.11, but the uv workspace member `cities-project` needs 3.13 to sync) |
| Node.js | 18 | <https://nodejs.org/> |
| uv | latest | `pip install uv` or <https://docs.astral.sh/uv/getting-started/installation/> |
| Claude Code CLI | latest | `npm install -g @anthropic-ai/claude-code` |

Caddy installed and using the .env file in this repo in its systemd unit.

### 1. Clone and install dependencies

```bash
git clone <repo-url>
cd claude-agent-webapp
uv sync --group dev
```

### 2. Configure environment variables

Copy the example env file and fill in the required values:

```bash
cp .env.example .env
```

Edit `.env` and set at minimum the credential for the backend you are running
(see [Backends](#backends)):

```
ANTHROPIC_API_KEY=<your Anthropic API key>
```

`CONVERSATIONS_DB_PATH` defaults to `./conversations.db` in the project root, which is fine
for local development.

### 3. Start the server

```bash
uv run uvicorn app.main:app --reload
```

Or, using the `poe` task runner (loads `.env` automatically and binds to `127.0.0.1:8000`):

```bash
uv run poe dev
```

The app is now available at <http://127.0.0.1:8000>.

The app itself does not authenticate requests — `/api/*` is open to whatever can reach
the port. Access control is the reverse proxy's job (see
[Access Control](#access-control--lock-down)); bind to localhost or keep the port
firewalled when running it directly.

### 4. Development helpers

Run `poe --help` to see all available commands.
`uv run poe check` runs every lint, type, dependency, import-contract, dead-code and test check.

---

## Backends

`AGENT_BACKEND` picks the model backend at startup. Both speak the same SSE event
contract, so the frontend is identical either way.

| Backend | Tools | Session state | Credential |
|---------|-------|---------------|------------|
| `claude_code` (default) | Local MCP tools + `WebSearch` | Resumed by the CLI via `sdk_session_id` | `ANTHROPIC_API_KEY` |
| `openrouter` | Local MCP tools, as function calls run in-process (no web search) | Stateless; the stored transcript is replayed each turn | `OPENROUTER_API_KEY` |

To run against OpenRouter:

```
AGENT_BACKEND=openrouter
OPENROUTER_API_KEY=<your OpenRouter key>
OPENROUTER_MODEL=anthropic/claude-sonnet-4.5
```

Only the selected backend's credential is required — `ANTHROPIC_API_KEY` can be unset when
running `openrouter`, and vice versa. The ally summary panel's side-model call goes through
the same backend, so `ALLY_SUMMARY_MODEL` defaults per backend
(`claude-haiku-5-5` / `anthropic/claude-haiku-5.5`).

On `openrouter` the tools need a model that supports tool use. A model without it is
retried without tools and answers in plain text. See `specs/pluggable-backends/spec.md`.
Backend code lives in `app/backends/`.

---

## Access Control / Lock-down

### Current posture: the reverse proxy holds the gate

**The app has no authentication of its own.** Every `/api/*` route is served to any
request that reaches the process, so the process must never be directly reachable from
the internet.

The deployed setup puts Caddy in front of it. Caddy asks
[Authelia](https://www.authelia.com/) about every request (`forward_auth`), and
Authelia keeps the login in a session cookie on `mopapp.co.uk`. The cookie also goes
with the voice call's audio socket, so a call needs no second login. See
`specs/authelia-auth/spec.md`.

- Caddy runs the `Caddyfile` in the repo root. Set `SITE_ADDRESS`, `AUTH_ADDRESS` and
  `APP_PORT` in the `.env` file that Caddy's systemd unit reads.
- `installs/authelia.sh <username>` runs Authelia in podman under a systemd Quadlet
  unit, on `127.0.0.1:9091`. It asks for the password the first time and makes the
  secrets in `/etc/authelia/secrets/`. It needs podman 4.4 or later.
- `installs/authelia-add-user.sh <username>` adds a user. It asks for the password and
  restarts Authelia.
- A login lasts 12 hours, or 1 hour idle. With "Remember me", it lasts 14 days.

Bind the app itself to localhost so the only route in is through Caddy. The app does not
read `Remote-User` yet. Caddy replaces any `Remote-User` header a client sends.

For self-hosted deployments, consider using [Tailscale](https://tailscale.com/kb/1223/funnel/) to expose the server securely without opening firewall ports.

---

## Environment Variables

All variables can be placed in a `.env` file (copy from `.env.example`).

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `AGENT_BACKEND` | No | `claude_code` | Model backend: `claude_code` or `openrouter`. |
| `ANTHROPIC_API_KEY` | `claude_code` only | — | Anthropic API key. Server-side only; never sent to the browser. |
| `OPENROUTER_API_KEY` | `openrouter` only | — | OpenRouter API key. Server-side only. |
| `OPENROUTER_MODEL` | No | `anthropic/claude-sonnet-4.5` | OpenRouter model slug. |
| `OPENROUTER_BASE_URL` | No | `https://openrouter.ai/api/v1` | OpenRouter API base URL. |
| `CONVERSATIONS_DB_PATH` | No | `./conversations.db` | Path to the SQLite conversation store. Override to point at a mounted volume in hosted environments. |
| `MODEL_CHOICES` | No | — | Comma-separated model ids offered by `Set Model for This Chat…` in the palette. Any other id can still be typed. |
| `ALLY_CHECKINS` | No | `on` | `on` or `off`. The Ally asks one leading question at certain times of day and blocks Send until it is acknowledged. See `specs/ally-checkins/spec.md`. |
| `BLOCKS_BACKUP_DIR` | No | `./block-backups` | Where every HTML block version is also written as gzip. `scripts/restore_blocks.py` rebuilds the block tables from it. |
| `MARKED_QUESTIONS` | No | `off` | `on`: at a natural pause in a technical chat, ask one small question the user can answer and have marked. Each question costs one call to the chat's model. See `specs/marked-questions/spec.md`. |
| `VOICE_FAST_MODEL` | No | The backend's small model (`claude-haiku-5-5` / `anthropic/claude-haiku-5.5`) | The model for the voice agent and the fast text agents of a voice call. A faster model gives a faster first word. See `specs/voice/spec.md`. |
| `LOG_DIR` | No | `logs` | The server's log as JSON lines in `server.jsonl`, with times and tracebacks. A new file starts each day at midnight UTC, and old ones are kept. Query with `jq`, or DuckDB: `select * from 'logs/server.jsonl*' where level = 'ERROR'`. |
| `VOICE_LOG_DIR` | No | `voice-logs` | Each voice call writes its full record here, one JSONL file per call: the engine's trace, and every model call's prompt and reply. Nothing in the app reads it back. |
| `VOICE_REPORTER` | No | `on` | `on` or `off`. A reporter hides reports that a later report covers or contradicts, during a voice call. Each review is one call to the fast model. |
| `ANTHROPIC_MODEL` | No | SDK default | Claude model identifier, `claude_code` backend only. Leave unset to use the SDK default (e.g. `claude-sonnet-4-6`). |
| `SITE_ADDRESS` | Caddy only | — | Public address Caddy serves, e.g. `mopapp.co.uk`. |
| `AUTH_ADDRESS` | Caddy only | — | Authelia's login page, e.g. `auth.mopapp.co.uk`. |
| `APP_PORT` | Caddy only | `8000` | Port Caddy reverse-proxies to. |

---

## HTML Blocks

The agent can build a self-contained HTML page with the `create_html_block` tool. It runs
inline in the chat inside a sandboxed frame and has a permalink at `/b/{id}`. Every version
is kept, and also written to `BLOCKS_BACKUP_DIR` as gzip. Design and safety model:
`specs/html-blocks/spec.md`. Works on both backends.

To see two demo chats with blocks (no model calls):

```bash
uv run python scripts/seed_demo_blocks.py
```

---

## Voice Calls

`voice` under the composer starts a live call in the open chat. A fast voice agent
(Roylance) answers at once. Behind it, fast text agents look up single facts with
read-only tools, and the chat's own model answers the same words in full on screen.
Roylance then says a short summary of that answer. Space interrupts it.
Needs a browser with speech recognition (Chrome). Design: `specs/voice/spec.md`.

---

## How to Add a New Tool

Tools live in `app/tools/`. Any Python module placed in that directory that exports a
`TOOLS` list is picked up automatically at startup — no server restart configuration needed
beyond restarting the process.

Here is a minimal example. Create `app/tools/greet.py`:

```python
from typing import Any
from pydantic import BaseModel
from claude_agent_sdk import SdkMcpTool
from app.tools._pydantic_tool import TextContent, ToolResult, pydantic_tool

class GreetArgs(BaseModel):
    name: str

@pydantic_tool("greet", "Return a greeting for the given name.", GreetArgs)
async def greet(args: GreetArgs) -> ToolResult:
    return ToolResult(content=[TextContent(text=f"Hello, {args.name}!")])

TOOLS: list[SdkMcpTool[Any]] = [greet]
```

That's all. The next time the server starts, `greet` will appear in the tool list available
to the agent on both backends. (`openrouter` sends the tool's JSON Schema as a function
definition, so give it a Pydantic args model as below.)

**Key points:**

- `@pydantic_tool(name, description, ArgsModel)` wraps your async handler. `claude_code`
  serves it over MCP; `openrouter` calls it in-process (`app/tools/_openai.py`).
- The `ArgsModel` is a Pydantic `BaseModel` — add fields, validators, and defaults as needed.
- Return a `ToolResult` containing one or more `TextContent` items.
- Add the wrapped function to `TOOLS`; the auto-discovery in `app/tools/__init__.py` does
  the rest.
- A tool that must know which chat called it exports `build_tools(ctx: ToolContext)` instead.
  It is called once per turn. See `app/tools/html_blocks.py`.

See `app/tools/echo.py` for a trivial example. `app/tools/read_url.py` makes an outbound HTTP
request: it is built per turn, offered only while the Web Fetch switch is on, and refuses
private addresses.