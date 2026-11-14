# Contraptions page

Draft. Design notes only, nothing is built.

A separate page that lists every HTML block (`specs/html-blocks/spec.md`) and says which chats use it.

Mock-up v1: https://claude.ai/artifact/JCYJGSr7FexgpSocLb8UKT

## Review notes on mock-up v1 (2026-11-14)

Keep:

- The search box ("Search by title or chat").
- The sidebar setup: a "Contraptions" entry next to "Chats".

Change:

- The "Chats" and "Contraptions" sidebar buttons are too tall. Make them slimmer.
- Each contraption gets a one-sentence description. It is editable on this page, through a small grey pencil icon.
- Remove the "Run" button. Embed the block's HTML directly, live. The exception is a heavy block.
- Remove the "Open" button. The live embed replaces it.
- Make the versions link less prominent.

## Decisions (2026-11-14)

- A heavy block does not start by itself. Its frame shows the clickable text "Load" in the middle.
  The "Load" text has no border of its own inside the frame.
- V0: the description is blank until the user sets it with the pencil. Nothing fills it in automatically.
- The description is a new column on the `blocks` table in the database, with a route to set it.
- "Uses" means the chat that made the block plus every chat with a grant.
- There is no measured definition of "heavy". Each block carries a "load by default" flag, true or false.
  True: the block embeds live. False: the frame shows "Load".
- Entries load lazily. A block's frame starts only when its card comes on screen, so a long list does not lag.

## Open questions

- The "load by default" flag: its value for a new block, and whether this page has a toggle for it.
  The agent that makes a block should also be able to set it. That is not part of this page (ROADMAP, "Claude's entries").
