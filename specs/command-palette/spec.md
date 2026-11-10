# Command palette

A VSCode-style palette for quick actions. Opens with Ctrl+Shift+P.

## UI

- Ctrl+Shift+P (Cmd+Shift+P on Mac) toggles a modal. Firefox reserves Ctrl+Shift+P for a private window, so the shortcut does not reach the page there.
- The modal is a filter input over a command list.
- Typing filters by case-insensitive substring. Up/Down move the highlight. Enter runs it. Escape or a backdrop click closes.
- V1 commands:
  - `/ Search chats…`: puts `/` in the input (chat search, below) and stays open.
  - New Chat
  - Toggle Web Search
  - Toggle Web Fetch
  - Toggle Offline: turns both off. If both are already off, it restores the defaults.
- Later commands: Add Random Words, Previous Chat, Next Chat (`specs/conversation-pane/spec.md`).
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

## State

Web access is per page load, held in memory. Defaults: search on, fetch off (the old hardcoded behaviour).
Not persisted: the SPA shell test requires empty browser storage.

## API

`POST /api/sessions/{id}/messages` takes optional `web_search: bool = true`, `web_fetch: bool = false`.
They flow to `Backend.stream(..., web=WebAccess(search, fetch))`.
`claude_code` adds `WebSearch` / `WebFetch` to `allowed_tools` accordingly.
`openrouter` is text-only and ignores it.
