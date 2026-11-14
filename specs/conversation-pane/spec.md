# Conversation pane

How messages are drawn, live and from history. Code: `frontend/transcript.js`,
`frontend/markdown.js`, `frontend/stream.js`.

## One render path

- Stored history and a live stream call the same functions. A reloaded chat looks as it did while it streamed.
- Rows are drawn by `kind` first, then `role`. A `tool_result` row has role `user` and is a tool block, not a user bubble.
- Assistant text fills the open bubble. A tool block closes it. Text after a tool call starts a new bubble below the tool blocks.
- `error` rows and client-side errors are a red notice line. A stopped turn is a grey "Stopped." line.
- A waiting bubble ("…") shows from Send until the first event.

## Markdown

- Assistant text is Markdown: `marked` parses, `DOMPurify` sanitises, then `innerHTML`. Both are vendored in `frontend/vendor/` (versions and hashes in its README). There is no build step.
- User text stays plain text.
- Links get `target="_blank" rel="noopener noreferrer"`.
- No tag that loads a remote resource by itself: `img`, `video`, `audio`, `iframe`, `style` and form controls are removed. A Markdown image becomes a link.
  Reason: the model reads untrusted web pages. An image URL is the standard way to leak a chat out of a prompt-injected model.
- Code blocks get a Copy button.
- While streaming, the open bubble is re-parsed at most once per animation frame.

## Turns

- While the active chat is answering, Send is a Stop button. Stop aborts the request. The server ends the turn when it sees the disconnect.
  Text that had streamed but whose block was not finished is stored as its own row (`"partial": true`). After a reload it is followed by a grey "Stopped." line. The same happens when a turn fails mid-reply.
- A turn keeps running if the user switches chat. It paints only while its chat is on screen. When it ends and the chat is on screen again, the history is reloaded.
- HTTP 409 (the chat is already answering) shows a notice instead of a raw status code.

## Open chat in the URL

- The hash is the open chat id: `/#<session id>`. A reload or a pasted link reopens it.
- Browser storage stays empty (the SPA shell test checks this).

## Keys and composer tools

- Alt+Up / Alt+Down: the chat above / below in the sidebar. No wrap at the ends.
- Ctrl+PageUp / Ctrl+PageDown do the same where the browser passes them on. Chrome and Firefox keep them for their own tabs.
- `+ random words` under the composer adds one word per press. The first press adds a line `a`. Each later press extends it: `a, b`. An edit to the message ends the list. The list is `frontend/words.js`.
- Both are also palette commands.
