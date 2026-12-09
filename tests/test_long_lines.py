"""Long transcript lines: diarization doesn't glue a single speaker's whole recording into one
line, and Beautify's split_long_lines times the pieces of such a line by all its ASR chunks
(timed by the first chunk alone, an 18-minute line came out as pieces timed within its first
1.5 minutes, so the auto frames of the rest of the recording all went after the text)."""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaker_id import AsrSegment, WordToken  # noqa: E402

# beautify/postprocess import sessions, whose data folder is fixed at import: import them in the
# tests, after test_voices_api has pointed it at its scratch folder at collection
B = PP = None


@pytest.fixture(autouse=True)
def _modules():
    global B, PP
    import beautify
    import postprocess
    B, PP = beautify, postprocess


def segment(t: float, text: str, speaker: int = 1, per_word: float = 0.5) -> AsrSegment:
    words = [WordToken(w, t + i * per_word, t + (i + 1) * per_word, speaker)
             for i, w in enumerate(text.split())]
    return AsrSegment(t, words[-1].t_end, words)


# ── group_lines ──────────────────────────────────────────────────────────────

def test_one_speaker_gets_a_line_per_segment():
    segs = [segment(0, "One two. Three."), segment(40, "Four five."), segment(90, "Six.")]
    items = PP.group_lines(segs)
    assert [(t, sp, txt) for _, t, sp, txt in items] == [
        (0, 1, "One two. Three."), (40, 1, "Four five."), (90, 1, "Six.")]


def test_long_segment_is_cut_at_a_sentence_end_after_a_minute():
    # 300 words at 0.5 s: 150 s of speech, a sentence every 10 words (5 s)
    text = " ".join(f"w{i}." if i % 10 == 9 else f"w{i}" for i in range(300))
    items = PP.group_lines([segment(0, text)])
    times = [t for _, t, _, _ in items]
    assert len(items) == 3 and times == [0, 60, 120]
    assert all(txt.endswith(".") for _, _, _, txt in items)
    assert " ".join(txt for *_, txt in items) == text


def test_no_cut_mid_sentence():
    items = PP.group_lines([segment(0, " ".join(["word"] * 200) + ".")])
    assert len(items) == 1


def test_speaker_change_and_screenshot_cut_a_line():
    seg = segment(0, "a b c d e f g h")               # words at 0, 0.5, ... 3.5 s
    for w in seg.words[4:6]:
        w.speaker = 2
    items = PP.group_lines([seg], cuts=[3.2])          # a screenshot just before "h"
    assert [(t, sp, txt) for _, t, sp, txt in items] == [
        (0, 1, "a b c d"), (2.0, 2, "e f"), (3.0, 1, "g"), (3.5, 1, "h")]


def test_cut_before_the_first_word_changes_nothing():
    items = PP.group_lines([segment(5, "a b c")], cuts=[1.0])
    assert len(items) == 1


# ── split_long_lines ─────────────────────────────────────────────────────────

def write_events(sdir: Path, chunks: list[tuple[float, float, list[tuple[str, float]]]]):
    """chunks: (start s, duration, [(text piece, done s)]) as main.py's transcribe_progress."""
    sdir.mkdir(parents=True)
    evs = [{"type": "session", "start_time": "2026-12-06T00:00:00"}]
    for t, dur, parts in chunks:
        evs += [{"type": "transcribe_progress", "t": t, "duration": dur, "done": done, "text": text}
                for text, done in parts]
    (sdir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in evs))


def sentences(n: int, tag: str) -> str:
    return " ".join(f"{tag} sentence number {i} here." for i in range(n))


def times_of(out: str) -> list[int]:
    return [B._secs(m.group(1)) for m in re.finditer(r"^\[(\d\d:\d\d:\d\d)\]", out, re.M)]


def test_a_line_of_many_chunks_is_timed_by_all_of_them(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "session_dir", lambda p, s: tmp_path / s)
    a, b, c = sentences(20, "alpha"), sentences(20, "beta"), sentences(20, "gamma")
    write_events(tmp_path / "s1", [(0.3, 90, [(a, 90)]), (300, 120, [(b, 120)]), (900, 100, [(c, 100)])])
    line = f"[00:00:00] [Speaker 1] {a} {b} {c}"
    out = B.split_long_lines(line + "\n", "p", "s1")
    ts = times_of(out)
    assert ts == sorted(ts) and len(ts) >= 8
    assert ts[-1] >= 900                          # the last chunk's speech, not 92 s stretched
    gamma_at = next(t for t, l in zip(ts, out.splitlines()) if "gamma" in l)
    assert gamma_at >= 900 - 30
    assert " ".join(l.split("] ", 2)[2] for l in out.splitlines()) == f"{a} {b} {c}"


def test_chunks_that_are_not_the_line_fall_back_to_the_next_line_time(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "session_dir", lambda p, s: tmp_path / s)
    body = sentences(40, "delta")
    write_events(tmp_path / "s2", [(0, 30, [("something else entirely.", 30)])])
    out = B.split_long_lines(f"[00:00:00] [Speaker 1] {body}\n[00:04:00] [Speaker 2] Bye.\n", "p", "s2")
    ts = times_of(out)
    assert ts[-1] == 240 and ts[-2] > 120 and ts == sorted(ts)
