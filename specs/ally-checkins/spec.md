# Ally check-ins

At certain moments the Ally asks one leading question and makes the user stop for it.
Source: ROADMAP, "Ally summary extensions".

## Principle

The Ally asks. It does not tell. "Are you forgetting something?" leaves the noticing to the
user, so the habit that grows is the user's own, not a dependence on a reminder.
It never records an answer and never repeats a question the same day.

## Behaviour

- After a turn ends, the browser asks the server whether a check-in is due for the open chat.
- If one is due, a strip appears above the composer with the question and one button,
  "I've thought about it". Send is blocked until the button is pressed. That is the stop.
- Pressing it stores an acknowledgement. The same check-in does not come back that day.
- A second button, "mute (5m)", hides the question and frees Send for 5 minutes. Then the question
  comes back, without the mute button. A check-in can be muted once: once per kind, scope and day.
- At most one check-in shows at a time. Priority is the table order.

| Kind | When (UK time) | Question |
|---|---|---|
| `place` | inside `ALLY_LATE_WINDOW` | Are you in the right place? |
| `lunch` | 12:00 to 14:00 | Are you forgetting something? |
| `dinner` | 18:00 to 20:00 | Are you forgetting something? |
| `outside` | Saturday or Sunday, 08:00 to 12:00 | Is there somewhere you meant to be this morning? |
| `drift` | the chat has 40 or more text messages | Is this still the conversation you came for? |

- A day runs from 05:00 to 05:00 UK time, so 23:30 and 01:00 are the same night.
- `drift` is per chat. The others are global.
- No model call. The rules are pure functions of the clock and the chat's message count.

## API

- `GET /api/sessions/{id}/checkin` -> `{"checkin": {"kind", "question", "can_mute"} | null}`.
- `POST /api/sessions/{id}/checkin/{kind}/ack` -> 204.
- `POST /api/sessions/{id}/checkin/{kind}/mute` -> 204. A second mute of the same check-in changes nothing.

## Storage

```
ally_checkins(kind TEXT, scope TEXT, day TEXT, acknowledged_at TEXT NOT NULL,
              PRIMARY KEY (kind, scope, day))
ally_checkin_mutes(kind TEXT, scope TEXT, day TEXT, muted_at TEXT NOT NULL,
                   PRIMARY KEY (kind, scope, day))
```

`scope` is the chat id for `drift` and empty for the rest.

## Config

`ALLY_CHECKINS`: `on` (default) or `off`.

## Not in V1

- Work days other than Monday to Friday. Bank holidays.
- Check-ins that depend on the topic of the chat.
- Editing the rules or the questions from the UI.
