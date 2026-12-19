# Roadmap Archive

Done items moved out of `ROADMAP.md`. Their titles stay there, crossed out.

## Backend / AI

- ~~**Auto-generated session titles**~~: Done — the ally analysis topic is written as the session title via `db.update_session_title` (`app/agent.py`).

## Frontend

- ~~**Markdown rendering in messages**~~: Done — `frontend/markdown.js`, `specs/conversation-pane/spec.md`. Images are shown as links, not loaded (prompt-injection leak path). Original note: Message content is currently rendered as plain text via `textContent`, so Claude's Markdown output (headings, lists, code blocks, bold, links) shows as literal characters. Render it as Markdown instead — `marked` for parsing plus `DOMPurify` to sanitize the HTML before insertion. This makes URLs clickable for free via autolinking; just post-process anchors to add `target="_blank"` and `rel="noopener noreferrer"`.

- ~~Model version statusline~~: Done. Display the active Claude model version and effort level (e.g. `claude-sonnet-4-6 · effort: high`) in a small statusline element in the UI — footer or sidebar — so the user can always see which model and effort setting is backing the current session. Read both values from env vars already used by `agent.py` and expose them via a `/api/config` endpoint; the frontend fetches it once on load. Note: with a model router, values reflect configured alias and client-side effort — routers don't return effort and typically echo the alias, not the resolved version.

## Uncategorised

- ~~**Command palette**~~: Done — Ctrl+Shift+P opens it with New Chat and the web search/fetch/offline toggles (`specs/command-palette/spec.md`). The Random words item can add its command here.
