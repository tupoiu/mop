## Project Context

### Steering and specs

Read the README.md for what you're working on.

Roadmap (ROADMAP.md) - Ideas and plans about what to add to the app
**Specs** (`specs/`) - Specification for individual features

For bugfixes, don't create a spec - if there's something unusual, put an entry in `gotchas/{gotcha-title}.md`.

For features, we should have a basic spec or execplan for nontrivial features. This can be very small, a couple of lines, or it can be a full spec fleshed out with implementation details.

### Active Specifications
- Check `specs/` for active specifications
- Read `PYTHON_DEV_GUIDELINES.md` for Python-specific coding standards.

### Before claiming a task done
- Run `uv run poe check`. It must pass.

Import-linter shouldn't be hacked around. Code should only reach persistent data stores through a DAL (Data Access Layer).

### Artifacts

The word "brunty" describes something which puts the brunt of the message first. In terms of e.g. a webpage showing off an important new button, a brunty webpage might have a demo video of the button doing its action, a brief explanation of what the button's for, and then a collapsible section underneath detailing the user flow of the button (with screenshots) and any edge cases.
Review artifacts should be brunty by default.
