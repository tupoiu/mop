"""Server-side hearing: the segmenter on scripted scores, the VAD on real speech."""

import wave
from pathlib import Path

from app.voice.listen import FRAME_BYTES, FRAME_SECONDS, ClipStore, End, Segmenter, Start, Vad

FIXTURE = Path(__file__).parent / "fixtures" / "voice" / "two_utterances.wav"


def _run(scores: list[float], end_silence: float = 1.0) -> list[tuple[float, object]]:
    """Push one frame per score. Each frame's samples hold its index, to check what is kept."""
    segmenter = Segmenter(end_silence)
    events = []
    for i, score in enumerate(scores):
        frame = i.to_bytes(2, "little") * (FRAME_BYTES // 2)
        if event := segmenter.push(score, frame):
            events.append((round(i * FRAME_SECONDS, 3), event))
    return events


def _seconds(n: float) -> int:
    return round(n / FRAME_SECONDS)


def _frame_ids(audio: bytes) -> list[int]:
    return [int.from_bytes(audio[i : i + 2], "little") for i in range(0, len(audio), FRAME_BYTES)]


def test_speech_starts_after_a_quarter_second_and_ends_after_a_second_of_silence() -> None:
    scores = [0.0] * _seconds(1) + [0.9] * _seconds(2) + [0.0] * _seconds(1.5)
    events = _run(scores)
    assert [type(e).__name__ for _, e in events] == ["Start", "End"]
    (start_at, _), (end_at, _) = events
    assert 1.2 <= start_at <= 1.3
    # One second is 31 frames of 32 ms.
    assert 3.9 <= end_at <= 4.05


def test_a_short_pause_does_not_split_an_utterance() -> None:
    scores = [0.9] * _seconds(1) + [0.0] * _seconds(0.8) + [0.9] * _seconds(1) + [0.0] * 40
    assert [type(e).__name__ for _, e in _run(scores)] == ["Start", "End"]


def test_the_audio_before_the_start_is_kept() -> None:
    scores = [0.0] * 50 + [0.9] * _seconds(1) + [0.0] * 40
    [(_, _), (_, end)] = _run(scores)
    assert isinstance(end, End)
    # 0.3 s of pre-roll before the first speech frame (frame 50) is in the audio.
    assert _frame_ids(end.audio)[0] == 50 - _seconds(0.3)


def test_speech_that_never_stops_is_cut_at_five_minutes() -> None:
    events = _run([0.9] * _seconds(301))
    # Speech that goes on after the cut starts the next utterance.
    assert [type(e).__name__ for _, e in events] == ["Start", "End", "Start"]
    assert 299.5 <= events[1][0] <= 300.3


def test_a_cough_is_not_speech() -> None:
    assert _run([0.0] * 10 + [0.9] * 5 + [0.0] * 50) == []


def test_the_vad_finds_each_spoken_clip() -> None:
    # Two Piper clips, 1.5 s apart: "The interactive thing." and a 5 s sentence.
    with wave.open(str(FIXTURE)) as w:
        pcm = w.readframes(w.getnframes())
    vad, segmenter = Vad(), Segmenter(1.0)
    events = []
    for i in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
        frame = pcm[i : i + FRAME_BYTES]
        if event := segmenter.push(vad.score(frame), frame):
            events.append(event)
    assert [type(e) for e in events] == [Start, End, Start, End]
    lengths = [len(e.audio) / 32000 for e in events if isinstance(e, End)]
    assert 2.0 < lengths[0] < 3.5
    assert 5.0 < lengths[1] < 7.0


def test_saved_clips_over_the_cap_delete_the_oldest(tmp_path: Path) -> None:
    old = ClipStore(tmp_path, "old-call", max_bytes=250)
    for _ in range(2):
        old.save(b"x" * 100)
    new = ClipStore(tmp_path, "new-call", max_bytes=250)
    new.save(b"y" * 100)

    kept = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.glob("*/*.wav"))
    assert kept == ["new-call/1.wav", "old-call/2.wav"]

    # A call whose clips all went leaves no empty folder behind.
    ClipStore(tmp_path, "newest-call", max_bytes=250).save(b"z" * 200)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["newest-call"]


def test_a_cap_of_zero_saves_nothing(tmp_path: Path) -> None:
    assert ClipStore(tmp_path, "call", max_bytes=0).save(b"x" * 100) is None
    assert list(tmp_path.iterdir()) == []
