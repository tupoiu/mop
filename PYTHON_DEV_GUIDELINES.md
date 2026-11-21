# Python Development Guidelines

## Sensible well defined interfaces

Prefer `TypedDict`over untyped `dict[str, Any]` or `dict[str, str]` where the row structure is known.

## Working with voice

Voice conversations are non-linear - when you see timestamps, and it says something took 10 seconds, that isn't necessarily a problem if it happened as a background thread.
