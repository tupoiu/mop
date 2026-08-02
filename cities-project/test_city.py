"""Basic unit tests for the first City implementation.

The author is faked with a shell command so no model calls happen here.
"""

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


def test_word_cap_truncates(tmp_path):
    city = make_city(tmp_path, max_words=5)
    work_id = city.commit_work("one two three four five six seven")
    assert (city.log / f"{work_id}.md").read_text() == "one two three four five\n"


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


def test_author_failure_raises(tmp_path):
    city = make_city(tmp_path, author_cmd=["sh", "-c", "exit 3"])
    with pytest.raises(RuntimeError, match="author command failed"):
        city.step()


def test_author_empty_output_raises(tmp_path):
    city = make_city(tmp_path, author_cmd=["sh", "-c", "true"])
    with pytest.raises(RuntimeError, match="no output"):
        city.step()
