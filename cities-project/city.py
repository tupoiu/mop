#!/usr/bin/env python3
"""Continual Maker — first City implementation.

Protocol: basic-log (see versions/protocols/basic-log.md)
Work variant: sentence (versions/work-variants/sentence.md)
Taste metric: overflow / age (versions/taste-metrics/age.md)

A City is a folder:

    city/
      log/         every work ever, append-only, permanent
      zeitgeist/   hard links to log entries — the Author's working memory
      archive/     symlinks to evicted works
      workbench/   where a work lands before being committed; wiped after
      city.json    config
      city.jsonl   ledger (commits, evictions), maintained only by this script

Usage:
    python city.py init cities/newfoundland --total-works 50 --max-num-works 15
    python city.py run cities/newfoundland
    python city.py step cities/newfoundland      # one cycle only
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict

import typer

DEFAULT_CHARTER = (
    "You are the Author of this City. Below is the zeitgeist — everything the "
    "City currently remembers, oldest first. Read what remains, and write the "
    "next work: a single sentence of fewer than 100 words. Your reply is the "
    "work itself: the sentence only — no preamble, no quotation marks."
)

DEFAULT_AUTHOR_CMD = [
    "claude", "-p", "--model", "claude-opus-5", "--effort", "low",
    # The Author is a text function: prompt in, sentence out. With no tools it
    # cannot attempt a file write, so there is no permission denial for it to
    # narrate into the work. Sessions aren't persisted — each work is stateless.
    "--tools", "",
    "--no-session-persistence",
]


DEFAULT_ARCHIVIST_CHARTER = (
    "You are the Archivist of this City. Below is your index of the archive — "
    "works the City has forgotten, oldest first. Choose exactly one to return to "
    "the zeitgeist for the Author to read again. Reply with its id alone, for "
    "example w0007 — nothing else."
)

DEFAULT_RECALL_EVERY = 10

VALIDATORS_DIR = Path(__file__).resolve().parent / "validators"

# How long a validator gets before it is treated as a failure. Generous, because a
# validator may have to execute the work it is judging.
VALIDATOR_TIMEOUT = 120


def sentence_validator_cmd(max_words: int) -> list[str]:
    """The default validator for a sentence city: enforce the word budget.

    Absolute paths and the running interpreter, because a validator is invoked from a
    neutral temporary directory and so cannot depend on the caller's cwd.
    """
    return [sys.executable, str(VALIDATORS_DIR / "max_words.py"),
            "--max-words", str(max_words)]


class CityConfig(TypedDict, total=False):
    charter: str
    author_cmd: list[str]
    max_num_works: int
    total_works: int
    # Optional — cities written before the Archivist existed omit these.
    archivist_charter: str
    archivist_cmd: list[str]
    recall_every: int  # 0 disables the Archivist
    # Optional — omit (or leave empty) to accept every work unjudged. The work's
    # path is appended to this command; exit 0 means valid.
    validator_cmd: list[str]


class CommitEntry(TypedDict):
    event: str  # "commit"
    work_id: str
    words: int
    created: str


class EvictEntry(TypedDict):
    event: str  # "evict"
    work_id: str
    evicted: str


class RecallEntry(TypedDict):
    event: str  # "recall"
    work_id: str
    recalled: str


class RejectEntry(TypedDict):
    event: str  # "reject"
    work_id: str
    reason: str
    rejected: str


class City:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.log = self.path / "log"
        self.zeitgeist = self.path / "zeitgeist"
        self.archive = self.path / "archive"
        self.workbench = self.path / "workbench"
        self.config_file = self.path / "city.json"
        self.ledger_file = self.path / "city.jsonl"

    # -- setup ---------------------------------------------------------------

    @classmethod
    def init(cls, path: Path, config: CityConfig) -> "City":
        city = cls(path)
        for d in (city.log, city.zeitgeist, city.archive, city.workbench):
            d.mkdir(parents=True, exist_ok=True)
        city.config_file.write_text(json.dumps(config, indent=2) + "\n")
        city.ledger_file.touch()
        return city

    @property
    def config(self) -> CityConfig:
        return json.loads(self.config_file.read_text())

    # -- state ---------------------------------------------------------------

    def log_works(self) -> list[Path]:
        return sorted(self.log.glob("w*.md"))

    def zeitgeist_works(self) -> list[Path]:
        return sorted(self.zeitgeist.glob("w*.md"))

    def next_work_id(self) -> str:
        works = self.log_works()
        n = int(works[-1].stem[1:]) + 1 if works else 1
        return f"w{n:04d}"

    def ledger(self) -> list[dict[str, Any]]:
        if not self.ledger_file.exists():
            return []
        return [
            json.loads(line)
            for line in self.ledger_file.read_text().splitlines()
            if line.strip()
        ]

    def zeitgeist_by_entry(self) -> list[Path]:
        """Zeitgeist works, least-recently-entered first.

        Eviction can't use id order once the Archivist exists: a recalled work
        has the lowest id in the zeitgeist and would be evicted again the moment
        it returned. What ages a work is how long it has been *remembered*, so
        order by its latest commit or recall.
        """
        entered: dict[str, str] = {}
        for entry in self.ledger():
            if entry["event"] in ("commit", "recall"):
                entered[entry["work_id"]] = entry.get("created") or entry["recalled"]
        return sorted(self.zeitgeist_works(), key=lambda p: (entered.get(p.stem, ""), p.stem))

    def ledger_append(
        self, entry: CommitEntry | EvictEntry | RecallEntry | RejectEntry
    ) -> None:
        with self.ledger_file.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    # -- the write path ------------------------------------------------------

    def build_prompt(self) -> str:
        sentences = [p.read_text().strip() for p in self.zeitgeist_works()]
        body = "\n\n".join(sentences) if sentences else "(the zeitgeist is empty)"
        return f"{self.config['charter']}\n\n{body}\n"

    def run_agent(self, who: str, cmd: list[str], prompt: str) -> str:
        # cwd is a neutral temp dir so the subprocess picks up no project
        # context (CLAUDE.md discovery walks up from cwd).
        with tempfile.TemporaryDirectory() as neutral:
            result = subprocess.run(
                cmd, input=prompt, capture_output=True, text=True, cwd=neutral, timeout=600
            )
        if result.returncode != 0:
            # The CLI reports some failures (spend limits, auth) on stdout, so a
            # bare stderr would make the run die with an empty explanation.
            why = result.stderr.strip() or result.stdout.strip() or "no output"
            raise RuntimeError(f"{who} command failed ({result.returncode}): {why}")
        text = result.stdout.strip()
        if not text:
            raise RuntimeError(f"{who} produced no output")
        return text

    def run_author(self, prompt: str) -> str:
        return self.run_agent("author", self.config["author_cmd"], prompt)

    def commit_work(self, text: str) -> str:
        work_id = self.next_work_id()

        # The work is stored verbatim. Nothing here reshapes the Author's output:
        # a work may be a sentence, but it may equally be a hundred lines of code,
        # and truncating that to a word budget would destroy it. Length is asked
        # for in the charter and checked afterwards, never enforced by mutation.
        draft = self.workbench / "work.md"
        draft.write_text(text + "\n")

        log_entry = self.log / f"{work_id}.md"
        shutil.copyfile(draft, log_entry)

        # Defensive: if an Author is ever given write access here, the workbench
        # may hold anything — including directories, which unlink() cannot remove.
        for item in self.workbench.iterdir():
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink()

        self.ledger_append(CommitEntry(
            event="commit",
            work_id=work_id,
            words=len(text.split()),
            created=datetime.now(timezone.utc).isoformat(),
        ))

        # The log is permanent and takes everything; the zeitgeist is the Author's
        # memory and takes only what passed. A rejected work is kept and readable
        # forever, but no Author ever reads it, so it shapes nothing that follows.
        reason = self.validate_work(log_entry)
        if reason is None:
            (self.zeitgeist / f"{work_id}.md").hardlink_to(log_entry)
        else:
            self.ledger_append(RejectEntry(
                event="reject",
                work_id=work_id,
                reason=reason,
                rejected=datetime.now(timezone.utc).isoformat(),
            ))
            print(f"  rejected {work_id}: {reason}", flush=True)
        return work_id

    def validate_work(self, work: Path) -> str | None:
        """Judge a committed work. Returns None if valid, else why it was rejected.

        A city with no validator accepts everything.

        A validator command is run:
        `{validator_cmd} {path/to/w0034.md}`
        With exit code 0 meaning accept and stderr reported on rejection.
        """
        cmd = self.config.get("validator_cmd")
        if not cmd:
            return None
        # Neutral cwd, as for the agents: a validator that executes the work it is
        # judging must not be able to see the City it is judging it for.
        with tempfile.TemporaryDirectory() as neutral:
            try:
                result = subprocess.run(
                    [*cmd, str(work.resolve())],
                    capture_output=True, text=True, cwd=neutral,
                    timeout=VALIDATOR_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                return f"validator timed out after {VALIDATOR_TIMEOUT}s"
            except OSError as exc:
                # A missing or unrunnable validator must not be silently permissive.
                return f"validator could not be run: {exc}"
        if result.returncode == 0:
            return None
        return (result.stderr.strip() or result.stdout.strip()
                or f"validator exited {result.returncode}")

    def evict_overflow(self) -> list[str]:
        evicted: list[str] = []
        while len(self.zeitgeist_works()) > self.config["max_num_works"]:
            oldest = self.zeitgeist_by_entry()[0]
            work_id = oldest.stem
            oldest.unlink()
            link = self.archive / f"{work_id}.md"
            link.symlink_to(Path("..") / "log" / f"{work_id}.md")
            self.ledger_append(EvictEntry(
                event="evict",
                work_id=work_id,
                evicted=datetime.now(timezone.utc).isoformat(),
            ))
            evicted.append(work_id)
        return evicted

    # -- the archivist ---------------------------------------------------------

    def archive_index(self) -> list[str]:
        """One line per archived work — all the Archivist sees of the archive."""
        index = []
        for link in sorted(self.archive.glob("w*.md")):
            opening = " ".join((self.log / link.name).read_text().split()[:14])
            index.append(f"{link.stem}  {opening}…")
        return index

    def recall(self, work_id: str) -> None:
        """Return an archived work to the zeitgeist. The Archivist's one power."""
        link = self.archive / f"{work_id}.md"
        log_entry = self.log / f"{work_id}.md"
        if not link.is_symlink() or not log_entry.exists():
            raise RuntimeError(f"{work_id} is not in the archive")
        link.unlink()
        (self.zeitgeist / f"{work_id}.md").hardlink_to(log_entry)
        self.ledger_append(RecallEntry(
            event="recall",
            work_id=work_id,
            recalled=datetime.now(timezone.utc).isoformat(),
        ))

    def archivist_step(self) -> str | None:
        """Show the Archivist its index and recall the work it names."""
        index = self.archive_index()
        if not index:
            return None
        charter = self.config.get("archivist_charter", DEFAULT_ARCHIVIST_CHARTER)
        cmd = self.config.get("archivist_cmd") or self.config["author_cmd"]
        reply = self.run_agent("archivist", cmd, f"{charter}\n\n" + "\n".join(index) + "\n")
        match = re.search(r"w\d{4}", reply)
        if not match or not (self.archive / f"{match.group()}.md").is_symlink():
            # A bad pick costs one work, not the run.
            print(f"  archivist named nothing in the archive: {reply[:60]!r}", flush=True)
            return None
        work_id = match.group()
        self.recall(work_id)
        self.evict_overflow()  # remembering again costs the City its oldest memory
        return work_id

    # -- the loop ------------------------------------------------------------

    def step(self) -> str:
        text = self.run_author(self.build_prompt())
        work_id = self.commit_work(text)
        self.evict_overflow()
        every = self.config.get("recall_every", 0)
        if every and len(self.log_works()) % every == 0:
            recalled = self.archivist_step()
            if recalled:
                print(f"  archivist recalls {recalled}", flush=True)
        return work_id

    def run(self, progress: bool = True) -> None:
        while len(self.log_works()) < self.config["total_works"]:
            work_id = self.step()
            if progress:
                done = len(self.log_works())
                text = (self.log / f"{work_id}.md").read_text().strip()
                print(f"[{done}/{self.config['total_works']}] {work_id}: {text}",
                      flush=True)


app = typer.Typer(help=__doc__, add_completion=False, no_args_is_help=True)


@app.command()
def init(
    path: Path,
    total_works: int = 50,
    max_num_works: int = 15,
    max_words: int = typer.Option(
        100, help="word budget for the default sentence validator"
    ),
    charter: str = DEFAULT_CHARTER,
    author_cmd: list[str] = typer.Option(DEFAULT_AUTHOR_CMD),
    recall_every: int = typer.Option(
        DEFAULT_RECALL_EVERY,
        help="archivist recalls a work every N works (0 disables)",
    ),
    archivist_charter: str = DEFAULT_ARCHIVIST_CHARTER,
    validator_cmd: list[str] = typer.Option(
        None,
        help="command judging each work (its path is appended); "
             "defaults to the sentence word-budget validator",
    ),
    validate: bool = typer.Option(
        True, help="--no-validate accepts every work unjudged"
    ),
) -> None:
    """Create a new city folder."""
    if (path / "city.json").exists():
        typer.echo(f"{path} is already a city", err=True)
        raise typer.Exit(1)
    City.init(path, CityConfig(
        charter=charter,
        author_cmd=author_cmd,
        max_num_works=max_num_works,
        total_works=total_works,
        validator_cmd=(
            (list(validator_cmd or []) or sentence_validator_cmd(max_words))
            if validate else []
        ),
        archivist_charter=archivist_charter,
        recall_every=recall_every,
    ))
    typer.echo(f"city initialised at {path}")


@app.command()
def run(path: Path) -> None:
    """Run the city until it reaches its total number of works."""
    City(path).run()


@app.command()
def step(path: Path) -> None:
    """Run one cycle only."""
    work_id = City(path).step()
    typer.echo(work_id)


@app.command()
def recall(path: Path, work_id: str) -> None:
    """Return an archived work to the zeitgeist."""
    City(path).recall(work_id)
    typer.echo(f"recalled {work_id} into the zeitgeist")


def main(argv: list[str] | None = None) -> int:
    app(args=argv, standalone_mode=False)
    return 0


if __name__ == "__main__":
    app()
