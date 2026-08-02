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

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict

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


class CityConfig(TypedDict):
    charter: str
    author_cmd: list[str]
    max_num_works: int
    total_works: int
    max_words: int


class CommitEntry(TypedDict):
    event: str  # "commit"
    work_id: str
    words: int
    truncated: bool
    created: str


class EvictEntry(TypedDict):
    event: str  # "evict"
    work_id: str
    evicted: str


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

    def ledger_append(self, entry: CommitEntry | EvictEntry) -> None:
        with self.ledger_file.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    # -- the write path ------------------------------------------------------

    def build_prompt(self) -> str:
        sentences = [p.read_text().strip() for p in self.zeitgeist_works()]
        body = "\n\n".join(sentences) if sentences else "(the zeitgeist is empty)"
        return f"{self.config['charter']}\n\n{body}\n"

    def run_author(self, prompt: str) -> str:
        # cwd is a neutral temp dir so the subprocess picks up no project
        # context (CLAUDE.md discovery walks up from cwd).
        with tempfile.TemporaryDirectory() as neutral:
            result = subprocess.run(
                self.config["author_cmd"],
                input=prompt,
                capture_output=True,
                text=True,
                cwd=neutral,
                timeout=600,
            )
        if result.returncode != 0:
            raise RuntimeError(
                f"author command failed ({result.returncode}): {result.stderr.strip()}"
            )
        text = result.stdout.strip()
        if not text:
            raise RuntimeError("author produced no output")
        return text

    def commit_work(self, text: str) -> str:
        work_id = self.next_work_id()
        words = text.split()
        truncated = len(words) > self.config["max_words"]
        if truncated:
            text = " ".join(words[: self.config["max_words"]])

        draft = self.workbench / "work.md"
        draft.write_text(text + "\n")

        log_entry = self.log / f"{work_id}.md"
        shutil.copyfile(draft, log_entry)
        (self.zeitgeist / f"{work_id}.md").hardlink_to(log_entry)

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
            words=min(len(words), self.config["max_words"]),
            truncated=truncated,
            created=datetime.now(timezone.utc).isoformat(),
        ))
        return work_id

    def evict_overflow(self) -> list[str]:
        evicted: list[str] = []
        while len(self.zeitgeist_works()) > self.config["max_num_works"]:
            oldest = self.zeitgeist_works()[0]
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

    # -- the loop ------------------------------------------------------------

    def step(self) -> str:
        text = self.run_author(self.build_prompt())
        work_id = self.commit_work(text)
        self.evict_overflow()
        return work_id

    def run(self, progress: bool = True) -> None:
        while len(self.log_works()) < self.config["total_works"]:
            work_id = self.step()
            if progress:
                done = len(self.log_works())
                text = (self.log / f"{work_id}.md").read_text().strip()
                print(f"[{done}/{self.config['total_works']}] {work_id}: {text}",
                      flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="create a new city folder")
    p_init.add_argument("path", type=Path)
    p_init.add_argument("--total-works", type=int, default=50)
    p_init.add_argument("--max-num-works", type=int, default=15)
    p_init.add_argument("--max-words", type=int, default=100)
    p_init.add_argument("--charter", default=DEFAULT_CHARTER)
    p_init.add_argument("--author-cmd", nargs="+", default=DEFAULT_AUTHOR_CMD)

    for name in ("run", "step"):
        p = sub.add_parser(name)
        p.add_argument("path", type=Path)

    args = parser.parse_args(argv)

    if args.command == "init":
        if (args.path / "city.json").exists():
            print(f"{args.path} is already a city", file=sys.stderr)
            return 1
        City.init(args.path, CityConfig(
            charter=args.charter,
            author_cmd=args.author_cmd,
            max_num_works=args.max_num_works,
            total_works=args.total_works,
            max_words=args.max_words,
        ))
        print(f"city initialised at {args.path}")
    elif args.command == "run":
        City(args.path).run()
    elif args.command == "step":
        work_id = City(args.path).step()
        print(work_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
