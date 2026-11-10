# Marked questions

At a natural pause in a technical chat, mop asks one small question that can be marked.
The user answers in a panel under the reply. The main conversation carries on and never
sees the question. Source: ROADMAP, "Marked questions".

## Flow

1. **Gate.** After a turn completes, the ally analysis has a classification. Continue only
   for `Programming-adjacent` or `Scientific`.
2. **Breakpoint.** The same side-model call also returns `"breakpoint": true|false`: has the
   latest exchange finished a topic or sub-problem? No extra model call. A missing or
   malformed field is `false`.
3. **Pace.** Skip when the chat has an unanswered question, or when fewer than 3 assistant
   text messages came after the last question. The ceremony stays small.
4. **Write.** A background task forks the conversation and asks the chat's own model for
   one question. The turn's `done` event is not delayed by it.
5. **Show.** The question appears as a panel after the reply it follows.
6. **Mark.** The user answers. Multiple choice is marked by comparison. Free text is marked
   by the side model against the stored answer.
7. **Dive in.** A Discuss button puts the question, the user's answer and the marked answer
   in the composer. Nothing enters the main conversation unless the user sends that.

## Writing the question

The fork must not pollute the chat's model session.

- `claude_code`: `resume=<sdk_session_id>, fork_session=True`, no tools, `max_turns=1`.
- `openrouter`: replay the stored transcript plus the prompt. Nothing is stored upstream.

Backends get one new method for this, `ask_fork(settings, *, prompt, history, resume_id) -> str`.

Prompt (keep close to the user's own wording):

> Pause the conversation. Write one specific question about what we just covered that can
> be marked: a verifiable answer, small ceremony. Multiple choice can work. Only ask what
> you are sure you know the answer to. If you are not sure, return `{"question": null}`.
> Reply with strict JSON only:
> `{"question": str, "options": [str, ...] | null, "answer": str, "explanation": str}`.
> For multiple choice, `answer` is exactly one of `options`. `explanation` is one or two sentences.

A null question, bad JSON or a failure stores nothing and logs one line.

## Storage

```
marked_questions(id INTEGER PK AUTOINCREMENT, session_id -> sessions ON DELETE CASCADE,
                 after_ord INTEGER NOT NULL, question TEXT NOT NULL, options_json TEXT NULL,
                 answer TEXT NOT NULL, explanation TEXT NOT NULL,
                 user_answer TEXT NULL, verdict TEXT NULL CHECK (verdict IN ('correct','partly','wrong')),
                 feedback TEXT NULL, created_at TEXT NOT NULL, answered_at TEXT NULL)
```

`after_ord` is the `ord` of the last message of the turn that triggered the question.

## API

- `done` SSE event gains `question_pending: bool`. True when a question is being written.
- `GET /api/sessions/{id}/questions`: every question of the chat, oldest first. `answer` and
  `explanation` are `null` until the question is answered. They never reach the browser early.
- `POST /api/questions/{id}/answer` with `{"answer": str}`: marks it, stores the result and
  returns the full row. A second answer to the same question is 409.

## Marking

- Multiple choice: `correct` when the answer equals the stored one, else `wrong`. No model call.
- Free text: one side-model call (`ALLY_SUMMARY_MODEL`) with the question, the stored answer
  and the user's answer. It returns `{"verdict": "correct"|"partly"|"wrong", "feedback": str}`.
  On failure the verdict is `null` and the stored answer is shown, so the user can self-mark.
- Do not dwell: a correct answer shows a tick and nothing else. Otherwise show the stored
  answer and the explanation.

## Frontend

- When `done` has `question_pending`, poll the questions route every 2 s, for at most 60 s,
  until a new question for this chat appears. Stop when the user leaves the chat.
- Loading a chat fetches its questions and draws each panel after the row with `data-ord == after_ord`.
- Panel: the question, then option buttons or a one-line input. After marking: the verdict,
  and for a miss the answer and explanation. A Discuss button. A dismiss control that hides
  the panel for this page load.

## Config

`MARKED_QUESTIONS`: `off` (default) or `on`. It is off by default because each question
costs one call to the chat's main model. `/api/model` reports the setting.

## Not in V1

- Evaluating or tuning the breakpoint classifier. Each decision is logged for a later eval.
- Web lookups to verify an answer.
- Spaced repetition or a history view of past questions.
