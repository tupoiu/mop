# Command palette

A VSCode-style palette for quick actions. Opens with Ctrl+Shift+P.

## UI

- Ctrl+Shift+P (Cmd+Shift+P on Mac) toggles a modal. Firefox reserves Ctrl+Shift+P for a private window, so the shortcut does not reach the page there.
- The modal is a filter input over a command list.
- Typing filters by case-insensitive substring. Up/Down move the highlight. Enter runs it. Escape or a backdrop click closes.
- V1 commands:
  - `/ Search chats…`: puts `/` in the input (chat search, below) and stays open.
  - `// Search in chats…`: puts `//` in the input (text search, below) and stays open.
  - New Chat
  - Toggle Web Search
  - Toggle Web Fetch
  - Toggle Offline: turns both off. If both are already off, it restores the defaults.
- Later commands: Add Random Words, Previous Chat, Next Chat (`specs/conversation-pane/spec.md`),
  `# Blocks…`, Rename Chat…, Delete Chat… (below).
- The `commands` button under the composer opens the palette. A phone has no Ctrl+Shift+P.
- A command may show a faint hint on the far right, e.g. its key.
- Toggle labels show the current state and the next one, e.g. `Toggle Web Search (on -> off)`.
- The composer statusline shows web access: `web: search`, `web: search+fetch`, `web: fetch` or `offline`.

## Chat search

Input starting with `/` searches chat titles instead of commands. Enter opens the chat.

- Exact (green): the title contains the query, case-insensitive.
- Close (amber), otherwise:
  - every query word starts a title word, in order, gaps allowed (`/ai in` -> "AI if we're in trouble"), or
  - a title window is within a typo budget of the query (`/ai in` -> "AI if we stop now"). Budget: 0 under 4 chars, 1 from 4, 2 from 8.
- Only the matched parts are coloured.
- Order: exact first, then close. Each group is newest `updated_at` first.
- Each result shows its last-modified time on the far right, in faint text and local time: `09:17` today, `yesterday`, `N days ago` up to 30 days, then `28 Aug`, with the year added for other years.
- Untitled chats are excluded. A bare `/` lists every chat, untitled included, newest first.

## Text search

Input starting with `//` searches the text of messages. It is checked before `/`. Code: `frontend/text-search.js`, `app/snippet.py`.

- Only `text` rows (user and assistant). Tool calls, tool results and errors are not searched.
- Case-insensitive substring. `%`, `_` and `\` match literally. Case folding is ASCII-only, as SQLite `LIKE` is.
- Under 2 characters: a hint row, `Type at least 2 characters`. No request is made.
- Requests are debounced 150 ms. A response for an older query is dropped.
- Each result: a snippet, about 40 characters before the first match and 80 after, whitespace collapsed, `…` on a cut side. The match is green.
- On the far right: the chat title (short id when untitled) and the message time, in the chat search format.
- Order: newest message first. One result per message, up to 50.
- No hits: `No matching messages`. A failed request: `Search failed`.
- Enter or a click opens the chat, scrolls the message to the centre and outlines it for 2 s. The outline fades, except under `prefers-reduced-motion`.
- History rows carry `data-ord` for this.
- The snippet is the stored text. Markdown is not rendered.

## State

Web access is per page load, held in memory. Defaults: search on, fetch off (the old hardcoded behaviour).
Not persisted: the SPA shell test requires empty browser storage.

## API

`POST /api/sessions/{id}/messages` takes optional `web_search: bool = true`, `web_fetch: bool = false`.
They flow to `Backend.stream(..., web=WebAccess(search, fetch))`.
`claude_code` adds `WebSearch` / `WebFetch` to `allowed_tools` accordingly.
`openrouter` has no web search. `GET /api/model` says so (`web_search: false`), and the
palette then hides Toggle Web Search and the statusline never shows `search`.

Web Fetch also governs the local `read_url` tool, on both backends: it is offered only
while fetch is on. `read_url` refuses private, loopback and link-local addresses on every
hop, so a hostile page cannot send the model to mop's own API or the local network.

`GET /api/search?q=...&limit=50` returns `{"results": [hit, ...]}`.
A hit is `{session_id, session_title, ord, role, created_at, snippet, match_start, match_end}`.
`q` is trimmed. Under 2 characters returns no results, not an error. `limit` is clamped to 1..100.
`match_start` / `match_end` count code points in `snippet`. The frontend converts them to UTF-16 offsets.
No index or FTS table: it is a `LIKE` scan over `json_extract(content_json, '$.text')`.

## Views

A command can take over the input and the list until it is done. Escape leaves.

- Rename Chat…: the input starts with the current title. Enter saves. `PATCH /api/sessions/{id}`
  with `{"title"}`; 1 to 120 characters after trimming. A renamed chat keeps its title: the
  ally topic only names untitled chats.
- Delete Chat…: two rows, Cancel first, so a stray Enter does not delete.
  `DELETE /api/sessions/{id}` removes the chat and its messages. It is refused with 409 while
  the chat is answering. Blocks made in the chat stay, with their permalinks.
- Set Model for This Chat…: the input starts with the chat's model id. Rows, in order: the
  typed id, the `MODEL_CHOICES` shortlist filtered by the typed text, and "Use the default"
  when the chat has its own model. The statusline shows the open chat's model.
- All three are listed only when a chat is open.

## Blocks list

Input starting with `#` lists HTML blocks, newest first, filtered by title. Each row shows
a star when starred, the latest version and its age. Enter opens the permalink in a new tab.
