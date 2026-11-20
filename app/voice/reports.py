"""The report store: every report a text agent has made, and what became of it."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

Completeness = Literal["low", "specific", "complete", "spoken"]


@dataclass(frozen=True)
class Report:
    text: str
    completeness: Completeness = "specific"
    # The agent said DONE after it. Its task ends once the report is filed.
    last: bool = False


@dataclass(frozen=True)
class Entry:
    """One filed report. `id` is its position in the store."""

    id: int
    source: str
    at: float
    report: Report
    shown: bool = False
    superseded_by: int | None = None
    contradicted_by: int | None = None

    @property
    def hidden(self) -> bool:
        return self.superseded_by is not None or self.contradicted_by is not None


@dataclass(frozen=True)
class Supersede:
    """A reporter's message: hide `entry_id` because `by` covers it, or says it is wrong."""

    entry_id: int
    by: int
    why: str
    # `by` contradicts the old report. It does not just say more.
    wrong: bool = False


class ReportStore:
    """Keeps every report. Nothing is deleted. Hidden reports stay in `everything()`.

    Callers send the store messages. They do not touch the entries.
    """

    def __init__(self) -> None:
        self._entries: list[Entry] = []

    # --- Messages ---

    def file(self, source: str, report: Report, at: float) -> Entry:
        """Add a new report."""
        entry = Entry(len(self._entries), source, at, report)
        self._entries.append(entry)
        return entry

    def take(self) -> list[Entry]:
        """Hand over the pending reports and mark them as shown to the voice agent."""
        taken = self.pending()
        for entry in taken:
            self.show(entry.id)
        return taken

    def show(self, entry_id: int) -> None:
        """Mark one report as shown to the voice agent."""
        self._entries[entry_id] = replace(self._entries[entry_id], shown=True)

    def supersede(self, entry_id: int, by: int) -> None:
        """Hide a report because a later one says the same and more."""
        self._entries[entry_id] = replace(self._entries[entry_id], superseded_by=by)

    def contradict(self, entry_id: int, by: int) -> None:
        """Hide a report because a later one says it is wrong."""
        self._entries[entry_id] = replace(self._entries[entry_id], contradicted_by=by)

    # --- Questions ---

    def everything(self) -> list[Entry]:
        return list(self._entries)

    def visible(self) -> list[Entry]:
        return [e for e in self._entries if not e.hidden]

    def pending(self) -> list[Entry]:
        """Visible reports the voice agent has not seen yet."""
        return [e for e in self._entries if not e.hidden and not e.shown]
