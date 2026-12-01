# OpenRouter account guardrails reject some voice prompts

The OpenRouter account has guardrails that answer 403 before the model sees the request.
Two have hit the voice call:

- `prompt injection patterns detected`, pattern `role_delimiter_injection`. Lines that
  look like chat roles trigger it: `User: ...` at the start of a line. Roylance's
  system prompt had examples in that form, and every call of the voice model failed.
  The examples and the summary task now say `The user said: ...`.
  Keep `User:`, `Assistant:` and `System:` line starts out of every prompt.
- `PII detected (LOCATION)`. Some text with place names triggers it, in the chat's own
  turn too. "What's the tallest mountain in Africa, and how tall is it?" was blocked.
  "What's the tallest mountain in Africa?" was not. Nothing in mop can prevent it.
  It is a setting of the account.
- PII redaction of person names. It does not block. It replaces each name with
  `[PERSON_NAME]` before the model sees it. On 2026-12-01 the user said "do you know
  Ross". Chat answered that the message held `[PERSON_NAME]` twice. Roylance's own name
  is in its system prompt. Roylance introduced itself as "[PERSON_NAME]". mop's logs
  show the text before redaction, so only the model's reply shows it. Turn the
  redaction off in the account's guardrail settings.

A blocked fast call shows in the call panel and the server log with OpenRouter's reason.
The call goes on. If the spoken summary is blocked, Roylance is told to say the gist of
the written reply itself.
