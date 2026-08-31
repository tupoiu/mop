"""Basic unit tests for the first City implementation.

The author is faked with a shell command so no model calls happen here.
"""

import sys
from pathlib import Path

import pytest

from city import City, CityConfig


def make_city(tmp_path: Path, **overrides) -> City:
    config = CityConfig(
        charter="Write the next sentence.",
        author_cmd=["sh", "-c", "echo 'The town woke slowly.'"],
        max_num_works=3,
        total_works=8,
        max_words=100,
        **{},
    )
    config.update(overrides)
    return City.init(tmp_path / "testcity", config)


def test_init_creates_structure(tmp_path):
    city = make_city(tmp_path)
    for d in (city.log, city.zeitgeist, city.archive, city.workbench):
        assert d.is_dir()
    assert city.config["max_num_works"] == 3


def test_commit_work_hard_links_and_wipes_workbench(tmp_path):
    city = make_city(tmp_path)
    work_id = city.commit_work("A first sentence.")
    log_entry = city.log / f"{work_id}.md"
    zg_entry = city.zeitgeist / f"{work_id}.md"
    assert log_entry.read_text() == "A first sentence.\n"
    assert zg_entry.stat().st_ino == log_entry.stat().st_ino  # hard link
    assert list(city.workbench.iterdir()) == []


def test_work_ids_increment(tmp_path):
    city = make_city(tmp_path)
    assert city.commit_work("One.") == "w0001"
    assert city.commit_work("Two.") == "w0002"


def test_work_is_stored_verbatim(tmp_path):
    """Nothing reshapes the Author's output — a work over any length budget is
    still committed whole, because a work may be code, where truncation is fatal."""
    city = make_city(tmp_path, max_words=5)
    work_id = city.commit_work("one two three four five six seven")
    assert (city.log / f"{work_id}.md").read_text() == "one two three four five six seven\n"


def test_multiline_work_survives_commit(tmp_path):
    city = make_city(tmp_path)
    script = "import numpy as np\n\ndef make():\n    return np.zeros((256, 256))"
    work_id = city.commit_work(script)
    assert (city.log / f"{work_id}.md").read_text() == script + "\n"


def test_evict_overflow_oldest_first(tmp_path):
    city = make_city(tmp_path, max_num_works=2)
    for i in range(4):
        city.commit_work(f"Sentence {i}.")
    evicted = city.evict_overflow()
    assert evicted == ["w0001", "w0002"]
    assert [p.stem for p in city.zeitgeist_works()] == ["w0003", "w0004"]
    # evicted works stay in the log and gain an archive symlink
    for work_id in evicted:
        assert (city.log / f"{work_id}.md").exists()
        link = city.archive / f"{work_id}.md"
        assert link.is_symlink()
        assert link.resolve() == (city.log / f"{work_id}.md").resolve()


def test_prompt_contains_charter_and_zeitgeist_only(tmp_path):
    city = make_city(tmp_path, max_num_works=1)
    city.commit_work("Remembered.")
    city.commit_work("Also remembered.")
    city.evict_overflow()
    prompt = city.build_prompt()
    assert "Write the next sentence." in prompt
    assert "Also remembered." in prompt
    assert "Remembered.\n" not in prompt  # evicted work is forgotten


def test_run_full_city_with_fake_author(tmp_path):
    city = make_city(tmp_path, total_works=8, max_num_works=3)
    city.run(progress=False)
    assert len(city.log_works()) == 8
    assert len(city.zeitgeist_works()) == 3
    assert len(list(city.archive.iterdir())) == 5
    ledger = city.ledger_file.read_text().splitlines()
    assert sum(1 for line in ledger if '"commit"' in line) == 8
    assert sum(1 for line in ledger if '"evict"' in line) == 5


def test_commit_work_wipes_workbench_directories(tmp_path):
    city = make_city(tmp_path)
    (city.workbench / "drafts").mkdir()
    (city.workbench / "drafts" / "scratch.md").write_text("half a thought\n")
    city.commit_work("A first sentence.")
    assert list(city.workbench.iterdir()) == []


def test_recall_restores_a_work_to_the_zeitgeist(tmp_path):
    city = make_city(tmp_path, max_num_works=2)
    for i in range(3):
        city.commit_work(f"Sentence {i}.")
    city.evict_overflow()
    city.recall("w0001")
    assert [p.stem for p in city.zeitgeist_works()] == ["w0001", "w0002", "w0003"]
    assert not (city.archive / "w0001.md").exists()
    log_entry = city.log / "w0001.md"
    assert (city.zeitgeist / "w0001.md").stat().st_ino == log_entry.stat().st_ino
    assert '"recall"' in city.ledger_file.read_text()


def test_recall_of_unarchived_work_raises(tmp_path):
    city = make_city(tmp_path)
    city.commit_work("Still remembered.")
    with pytest.raises(RuntimeError, match="not in the archive"):
        city.recall("w0001")


def test_recalled_work_is_not_immediately_evicted_again(tmp_path):
    # Eviction is by time-in-the-zeitgeist, not by id — otherwise a recalled
    # work, having the lowest id, would be thrown straight back out.
    city = make_city(tmp_path, max_num_works=2)
    for i in range(3):
        city.commit_work(f"Sentence {i}.")
    city.evict_overflow()
    city.recall("w0001")
    assert city.evict_overflow() == ["w0002"]
    assert [p.stem for p in city.zeitgeist_works()] == ["w0001", "w0003"]


def test_archivist_step_recalls_the_work_it_names(tmp_path):
    city = make_city(tmp_path, max_num_works=2,
                     archivist_cmd=["sh", "-c", "echo w0001"])
    for i in range(3):
        city.commit_work(f"Sentence {i}.")
    city.evict_overflow()
    assert city.archivist_step() == "w0001"
    assert "w0001" in [p.stem for p in city.zeitgeist_works()]
    assert len(city.zeitgeist_works()) == 2  # recall cost the City a memory


def test_archivist_naming_nothing_valid_is_survivable(tmp_path):
    city = make_city(tmp_path, max_num_works=2,
                     archivist_cmd=["sh", "-c", "echo 'I would rather not'"])
    for i in range(3):
        city.commit_work(f"Sentence {i}.")
    city.evict_overflow()
    assert city.archivist_step() is None
    assert [p.stem for p in city.zeitgeist_works()] == ["w0002", "w0003"]


def test_archivist_with_empty_archive_does_nothing(tmp_path):
    city = make_city(tmp_path, archivist_cmd=["sh", "-c", "exit 1"])
    city.commit_work("Nothing archived yet.")
    assert city.archivist_step() is None


def test_run_triggers_the_archivist_on_cadence(tmp_path):
    city = make_city(tmp_path, total_works=6, max_num_works=2, recall_every=3,
                     archivist_cmd=["sh", "-c", "echo w0001"])
    city.run(progress=False)
    # Fires after works 3 and 6; the stub always names w0001, which is evicted
    # again in between and so can genuinely come back twice.
    recalls = [e for e in city.ledger() if e["event"] == "recall"]
    assert [e["work_id"] for e in recalls] == ["w0001", "w0001"]


def test_archivist_is_off_for_cities_without_the_setting(tmp_path):
    # make_city writes no recall_every, like every city built before the Archivist.
    city = make_city(tmp_path, total_works=5, max_num_works=2)
    city.run(progress=False)
    assert not [e for e in city.ledger() if e["event"] == "recall"]


def test_author_failure_raises(tmp_path):
    city = make_city(tmp_path, author_cmd=["sh", "-c", "exit 3"])
    with pytest.raises(RuntimeError, match="author command failed"):
        city.step()


def test_author_empty_output_raises(tmp_path):
    city = make_city(tmp_path, author_cmd=["sh", "-c", "true"])
    with pytest.raises(RuntimeError, match="no output"):
        city.step()


# -- the validator ----------------------------------------------------------
#
# A validator judges a finished work. It never rewrites one: a work that fails is
# kept in the log forever and simply never enters the zeitgeist, so no Author ever
# reads it and it shapes nothing that follows.

REJECT_ALL = ["sh", "-c", "echo 'not to my taste' >&2; exit 1"]


def test_no_validator_accepts_every_work(tmp_path):
    city = make_city(tmp_path)  # no validator_cmd at all
    city.commit_work("Unjudged.")
    assert [p.stem for p in city.zeitgeist_works()] == ["w0001"]
    assert '"reject"' not in city.ledger_file.read_text()


def test_rejected_work_stays_in_log_but_never_enters_zeitgeist(tmp_path):
    city = make_city(tmp_path, validator_cmd=REJECT_ALL)
    work_id = city.commit_work("Doomed.")
    assert (city.log / f"{work_id}.md").read_text() == "Doomed.\n"
    assert city.zeitgeist_works() == []
    assert not (city.zeitgeist / f"{work_id}.md").exists()


def test_rejection_is_recorded_with_its_reason(tmp_path):
    city = make_city(tmp_path, validator_cmd=REJECT_ALL)
    city.commit_work("Doomed.")
    events = city.ledger()
    assert [e["event"] for e in events] == ["commit", "reject"]
    assert events[1]["work_id"] == "w0001"
    assert events[1]["reason"] == "not to my taste"


def test_rejected_work_still_consumes_its_id(tmp_path):
    # The log is append-only and permanent, so a rejected work's id is spent.
    city = make_city(tmp_path, validator_cmd=REJECT_ALL)
    assert city.commit_work("First.") == "w0001"
    assert city.commit_work("Second.") == "w0002"
    assert [p.stem for p in city.log_works()] == ["w0001", "w0002"]


def test_rejected_work_is_absent_from_the_prompt(tmp_path):
    city = make_city(tmp_path, validator_cmd=REJECT_ALL)
    city.commit_work("Never read.")
    assert "Never read." not in city.build_prompt()


def test_unrunnable_validator_rejects_rather_than_permits(tmp_path):
    city = make_city(tmp_path, validator_cmd=["./no-such-validator"])
    city.commit_work("Unjudgeable.")
    assert city.zeitgeist_works() == []
    assert "could not be run" in city.ledger()[-1]["reason"]


def test_sentence_validator_enforces_the_word_budget(tmp_path):
    # Absolute paths and the running interpreter, because a validator is invoked from
    # a neutral temporary directory and so cannot depend on the caller's cwd.
    validator = Path(__file__).resolve().parent / "validators" / "max_words.py"
    city = make_city(
        tmp_path,
        validator_cmd=[sys.executable, str(validator), "--max-words", "5"],
    )
    city.commit_work("one two three")
    city.commit_work("one two three four five six seven")
    assert [p.stem for p in city.zeitgeist_works()] == ["w0001"]
    assert [p.stem for p in city.log_works()] == ["w0001", "w0002"]
    assert "over the 5-word budget" in city.ledger()[-1]["reason"]
