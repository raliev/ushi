"""Voice bank + speaker identification on synthetic voices (no audio, no torch).

A "voice" is a random unit vector in the 192-d embedding space; a phrase of that voice is the
vector plus noise, so phrases of one voice are ~0.55 cosine apart and different voices ~0."""

import json
import pickle
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import voicebank as VB  # noqa: E402
import voiceid as VI  # noqa: E402
from speaker_id import AsrSegment, EmbeddingWindow, WordToken  # noqa: E402

RNG = np.random.default_rng(7)
VOICES = {n: VB._norm(RNG.normal(size=VB.DIM)) for n in ["anna", "boris", "carl", "dina", "egor", "fay"]}


def phrase(voice: str, rng, noise: float = 0.9) -> np.ndarray:
    v = VOICES[voice] + noise * rng.normal(size=VB.DIM) / np.sqrt(VB.DIM)
    return VB._norm(v).astype(np.float32)


def make_session(pdir: Path, sid: str, script: list[tuple[str, int]], seed: int = 0,
                 start: datetime | None = None, labels_from: dict | None = None):
    """script: [(voice, number of 2.5 s phrases)] in order. Writes session_<sid>.pkl and a
    transcript with "[Speaker N]" lines; returns (data, labels) where labels number the voices
    by first appearance (or labels_from: voice → cluster label, to fake over-splitting)."""
    rng = np.random.default_rng(seed)
    windows, segments, labels, lines = [], [], [], []
    start = start or datetime(2026, 12, 1, 10, 0, 0)
    t = 0.0
    order = {}
    for i, (voice, n) in enumerate(script):
        lab = (labels_from or {}).get((voice, i)) or (labels_from or {}).get(voice)
        if lab is None:
            lab = order.setdefault(voice, len(order) + 1)
        words = []
        for k in range(n):
            windows.append(EmbeddingWindow(vector=phrase(voice, rng), t_start=t, t_end=t + 2.5))
            labels.append(lab)
            words.append(WordToken(text=f"{voice}word{k} hello", t_start=t, t_end=t + 2.5, speaker=lab))
            t += 2.6
        segments.append(AsrSegment(t_start=words[0].t_start, t_end=words[-1].t_end, words=words))
        hh = (datetime.combine(start.date(), start.time()).timestamp() + words[0].t_start)
        lines.append(f"[{datetime.fromtimestamp(hh).strftime('%H:%M:%S')}] [Speaker {lab}] {' '.join(w.text for w in words)}")
    data = {"start_time": start, "segments": segments, "windows": windows, "injections": [], "fixed": [],
            "transcript_path": str(pdir / "transcripts" / f"transcript_{sid}.txt")}
    (pdir / "transcripts").mkdir(parents=True, exist_ok=True)
    (pdir / "transcripts" / f"transcript_{sid}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with open(pdir / f"session_{sid}.pkl", "wb") as f:
        pickle.dump(data, f)
    VI.save_sidecar(pdir, sid, {"window_labels": labels, "clusters": {}})   # as main.py does
    return data, labels


@pytest.fixture
def env(tmp_path):
    pdir = tmp_path / "transcripts" / "meeting"
    pdir.mkdir(parents=True)
    banks = VI.open_banks(tmp_path / "voices", tmp_path / "personal")
    return pdir, banks


def name_cluster(pdir, sid, banks, cluster, name, bank="project"):
    return VI.apply_op(pdir, sid, banks, {"op": "new_person", "cluster": str(cluster), "name": name, "bank": bank})


# ── bank storage ──────────────────────────────────────────────────────────

def test_bank_roundtrip_and_forget(tmp_path):
    b = VB.VoiceBank(tmp_path / "b")
    assert not b.exists
    rng = np.random.default_rng(1)
    with b.edit():
        p = b.add_person("Anna Petrova")
        vec = np.stack([phrase("anna", rng) for _ in range(10)])
        n = b.add_samples(p["id"], vec, [{"t0": i, "t1": i + 2} for i in range(10)], "manual", session="m/1")
    assert n == 10
    b2 = VB.VoiceBank(tmp_path / "b")
    assert b2.people[p["id"]]["name"] == "Anna Petrova"
    assert len(b2.samples) == 10 and b2.vectors.shape == (10, VB.DIM)
    assert b2.find_by_name("anna petrova")["id"] == p["id"]
    with b2.edit():
        assert b2.forget(session="m/1") == 10
    assert len(VB.VoiceBank(tmp_path / "b").samples) == 0
    assert any(e["op"] == "forget" for e in b2.events())


def test_caps_per_session_and_auto_share(tmp_path):
    b = VB.VoiceBank(tmp_path / "b")
    rng = np.random.default_rng(2)
    with b.edit():
        p = b.add_person("Anna")
        vec = np.stack([phrase("anna", rng) for _ in range(100)])
        assert b.add_samples(p["id"], vec, [{}] * 100, "manual", session="a") == VB.PER_SESSION_CAP
        b.add_samples(p["id"], vec[:60], [{}] * 60, "auto", session="b")
        rows = b.person_rows(p["id"])
        auto = sum(1 for i in rows if b.samples[i]["auto"])
        assert auto <= len(rows) * VB.MAX_AUTO_SHARE + 1


def test_auto_samples_must_sound_like_the_person(tmp_path):
    b = VB.VoiceBank(tmp_path / "b")
    rng = np.random.default_rng(3)
    with b.edit():
        a, c = b.add_person("Anna"), b.add_person("Carl")
        b.add_samples(a["id"], np.stack([phrase("anna", rng) for _ in range(10)]), [{}] * 10, "manual", session="x")
        b.add_samples(c["id"], np.stack([phrase("carl", rng) for _ in range(10)]), [{}] * 10, "manual", session="x")
        # Carl's voice wrongly labelled as Anna automatically: refused
        n = b.add_samples(a["id"], np.stack([phrase("carl", rng) for _ in range(10)]), [{}] * 10, "auto", session="y")
    assert n == 0


def test_merge_split_delete(tmp_path):
    b = VB.VoiceBank(tmp_path / "b")
    rng = np.random.default_rng(4)
    with b.edit():
        a, a2 = b.add_person("Anna"), b.add_person("Anya")
        b.add_samples(a["id"], np.stack([phrase("anna", rng) for _ in range(6)]), [{}] * 6, "manual", session="s1")
        b.add_samples(a2["id"], np.stack([phrase("boris", rng) for _ in range(6)]), [{}] * 6, "manual", session="s2")
        b.merge_people(a["id"], a2["id"])
        assert a2["id"] not in b.people and b.resolve(a2["id"]) == a["id"]
        assert "Anya" in b.people[a["id"]]["aliases"]
        assert len(b.person_rows(a["id"])) == 12
        new = b.split_person(a["id"])
        assert new and len(b.person_rows(new)) == 6
        b.delete_person(new)
    assert len(VB.VoiceBank(tmp_path / "b").samples) == 6


# ── identification ────────────────────────────────────────────────────────

def test_first_meeting_names_then_second_meeting_recognized(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 12), ("boris", 12), ("anna", 8), ("boris", 6)], seed=1)
    side = VI.identify(pdir, "20261201_100000", banks)
    assert all(e["level"] == "unknown" for e in side["clusters"].values())   # empty bank
    name_cluster(pdir, "20261201_100000", banks, 1, "Anna Petrova")
    side = name_cluster(pdir, "20261201_100000", banks, 2, "Boris Ivanov")
    assert side["clusters"]["1"]["manual"] and side["learned"]["1"]["samples"] > 0
    proj = VB.VoiceBank(banks[0].root)
    assert {p["name"] for p in proj.people.values()} == {"Anna Petrova", "Boris Ivanov"}

    # Second meeting: Boris speaks first, Anna is over-split into clusters 2 and 4, Carl is new
    make_session(pdir, "20261202_100000", [("boris", 10), ("anna", 10), ("carl", 14), ("anna", 10)], seed=2,
                 labels_from={("anna", 3): 4})
    banks = VI.open_banks(banks[0].root, banks[1].root)
    side = VI.identify(pdir, "20261202_100000", banks)
    cl = side["clusters"]
    names = VI.names_for(side, banks)
    assert names[1]["name"] == "Boris Ivanov" and cl["1"]["level"] == "sure"
    assert names[2]["name"] == "Anna Petrova"
    assert cl["4"].get("merged_into") == "2" and names[4]["name"] == "Anna Petrova"
    assert cl["3"]["level"] == "unknown" and names[3]["name"] is None

    # Learning: sure clusters add automatic samples, Carl (36 s) becomes an anonymous voice
    res = VI.learn(pdir, "20261202_100000", banks)
    assert res["added"] > 0
    proj = VB.VoiceBank(banks[0].root)
    anon = [p for p in proj.people.values() if p["kind"] == "anonymous"]
    assert len(anon) == 1
    # Third meeting: the anonymous voice is linked; naming it there names it everywhere
    make_session(pdir, "20261203_100000", [("carl", 12), ("anna", 8)], seed=3)
    banks = VI.open_banks(banks[0].root, banks[1].root)
    side = VI.identify(pdir, "20261203_100000", banks)
    assert side["clusters"]["1"]["person"] == anon[0]["id"]
    assert VI.names_for(side, banks)[1]["name"] is None            # anonymous: still "Speaker 1"
    VI.apply_op(pdir, "20261203_100000", banks, {"op": "new_person", "cluster": "1", "name": "Carl"})
    # the meeting where Carl was anonymous now shows his name after re-identification
    banks = VI.open_banks(banks[0].root, banks[1].root)
    side2 = VI.identify(pdir, "20261202_100000", banks)
    assert VI.names_for(side2, banks)[3]["name"] == "Carl"


def test_reject_and_reassign_moves_samples(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 12), ("boris", 12)], seed=1)
    name_cluster(pdir, "20261201_100000", banks, 1, "Anna")
    name_cluster(pdir, "20261201_100000", banks, 2, "Boris")
    make_session(pdir, "20261202_100000", [("anna", 12), ("boris", 12)], seed=5)
    banks = VI.open_banks(banks[0].root, banks[1].root)
    side = VI.identify(pdir, "20261202_100000", banks)
    VI.learn(pdir, "20261202_100000", banks, side=side)
    anna = banks[0].find_by_name("Anna")["id"]
    boris = banks[0].find_by_name("Boris")["id"]
    # The user says cluster 1 is Boris (it isn't, but the bank must follow the user)
    side = VI.apply_op(pdir, "20261202_100000", banks, {"op": "assign", "cluster": "1", "person": boris})
    assert side["clusters"]["1"]["person"] == boris and side["clusters"]["1"]["level"] == "manual"
    proj = VB.VoiceBank(banks[0].root)
    key = VI.session_key(pdir, "20261202_100000")
    assert not [s for s in proj.samples if s["session"] == key and s["person"] == anna and s["cluster"] == "1"]
    assert any(c["rel"] == "is_not" and c["person"] == anna for c in proj.meta["constraints"])
    # Reject: unknown, and Anna is never proposed for that cluster again
    side = VI.apply_op(pdir, "20261202_100000", banks, {"op": "reject", "cluster": "1"})
    assert side["clusters"]["1"]["person"] != boris


def test_teams_transcript_creates_people(env):
    pdir, banks = env
    data, labels = make_session(pdir, "20261201_100000", [("anna", 8), ("boris", 8), ("anna", 6), ("boris", 6)], seed=1)
    # The Teams file starts 95 s before our recording and has the same words
    off = 95
    lines = []
    for seg in data["segments"]:
        voice = seg.words[0].text[:4]
        name = {"anna": "Anna Petrova", "bori": "Boris Ivanov"}[voice]
        t = int(seg.t_start + off)
        lines.append(f"[{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}] {name}: " + " ".join(w.text for w in seg.words))
    ext = pdir / "external"
    ext.mkdir()
    (ext / "teams.transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (ext / "index.json").write_text(json.dumps({"files": [{"name": "teams", "text": "teams.transcript.txt",
                                                            "sid": None}]}), encoding="utf-8")
    side = VI.identify(pdir, "20261201_100000", banks)
    assert side["external"]["offset"] == pytest.approx(-off, abs=3)
    assert side["clusters"]["1"]["suggest_new"][0]["name"] == "Anna Petrova"
    VI.learn(pdir, "20261201_100000", banks)
    proj = VB.VoiceBank(banks[0].root)
    assert {p["name"] for p in proj.people.values()} == {"Anna Petrova", "Boris Ivanov"}
    side = VI.load_sidecar(pdir, "20261201_100000")
    assert VI.names_for(side, VI.open_banks(proj.root))[2]["name"] == "Boris Ivanov"


def test_who_said_it_note(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 8), ("boris", 8)], seed=1)
    (pdir / "notes.md").write_text('## Who said it\n- "borisword1 hello" <-- Boris  (at 10:00:24)\n', encoding="utf-8")
    side = VI.identify(pdir, "20261201_100000", banks)
    assert any(e["name"] == "Boris" and e["kind"] == "notes" for e in side["clusters"]["2"]["evidence"])


def test_speech_names_are_only_suggestions(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 8), ("boris", 8)], seed=1)
    VI.identify(pdir, "20261201_100000", banks)
    side = VI.load_sidecar(pdir, "20261201_100000")
    side["name_evidence"] = VI.parse_name_evidence(
        'here {"items":[{"time":"10:00:20","speaker":2,"name":"Boris","kind":"addressed","quote":"Boris, what do you think?"},'
        '{"time":"10:00:01","speaker":1,"name":"Anna","kind":"self_intro","quote":"I am Anna"}]}')
    VI.save_sidecar(pdir, "20261201_100000", side)
    side = VI.identify(pdir, "20261201_100000", banks)
    assert side["clusters"]["2"]["suggest_new"][0]["name"] == "Boris"
    VI.learn(pdir, "20261201_100000", banks)
    named = [p for p in VB.VoiceBank(banks[0].root).people.values() if p["kind"] == "named"]
    assert not named                                         # nobody named without a confirmation


def test_personal_bank_and_me(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 10), ("dina", 10)], seed=1)
    VI.apply_op(pdir, "20261201_100000", banks, {"op": "me", "cluster": "2", "name": "Dina (me)"})
    VI.apply_op(pdir, "20261201_100000", banks, {"op": "new_person", "cluster": "1", "name": "Anna"})
    personal = VB.VoiceBank(banks[1].root)
    assert [p["name"] for p in personal.people.values()] == ["Dina (me)"]
    assert list(personal.people.values())[0]["me"]
    assert personal.samples and all(s["person"] in personal.people for s in personal.samples)
    # Another project: only the personal bank is shared → Dina is known there
    other = pdir.parent / "other"
    other.mkdir()
    make_session(other, "20261205_100000", [("dina", 10), ("egor", 10)], seed=9)
    banks2 = VI.open_banks(pdir.parent.parent / "voices2", banks[1].root)
    side = VI.identify(other, "20261205_100000", banks2)
    assert VI.names_for(side, banks2)[1]["name"] == "Dina (me)"
    assert side["clusters"]["1"]["bank"] == "personal"


def test_export_import_merge(tmp_path):
    rng = np.random.default_rng(11)
    a = VB.VoiceBank(tmp_path / "a")
    with a.edit():
        anna = a.add_person("Anna")
        boris = a.add_person("Boris")
        a.add_samples(anna["id"], np.stack([phrase("anna", rng) for _ in range(10)]), [{}] * 10, "manual", session="x/1")
        a.add_samples(boris["id"], np.stack([phrase("boris", rng) for _ in range(10)]), [{}] * 10, "manual", session="x/1")
        wav = tmp_path / "c.wav"
        VI.write_wav(wav, np.zeros(16000, np.float32))
        a.add_clip(anna["id"], wav, session="x/1")
    blob = a.export(clips=True, author="colleague")
    # Colleague's bank: knows Anna's voice under another id and name; has a different "Boris"
    b = VB.VoiceBank(tmp_path / "b")
    with b.edit():
        an = b.add_person("Anya P.")
        bo = b.add_person("Boris")
        b.add_samples(an["id"], np.stack([phrase("anna", rng) for _ in range(10)]), [{}] * 10, "manual", session="y/1")
        b.add_samples(bo["id"], np.stack([phrase("egor", rng) for _ in range(10)]), [{}] * 10, "manual", session="y/1")
    plan = {e["name"]: e for e in b.import_plan(blob)["people"]}
    assert plan["Anna"]["action"] == "merge" and plan["Anna"]["target"] == an["id"]
    assert plan["Boris"]["action"] == "add" and "different voice" in plan["Boris"]["reason"]
    with b.edit():
        res = b.import_apply(blob)
    assert res == {"added": 1, "merged": 1, "samples": 20, "origin": a.meta["bank_id"]}
    b = VB.VoiceBank(tmp_path / "b")
    assert "Anna" in b.people[an["id"]]["aliases"]
    assert b.resolve(anna["id"]) == an["id"]
    assert len(b.clips(an["id"])) == 1
    assert sorted(p["name"] for p in b.people.values()) == ["Anya P.", "Boris", "Boris (colleague)"]
    # Importing again adds nothing; and the import can be undone
    with b.edit():
        assert b.import_apply(blob)["samples"] == 0
        assert b.forget(origin=a.meta["bank_id"]) == 20
    with pytest.raises(VB.BankError):
        b.import_plan(b"not a zip")


def test_evaluate_calibrates(tmp_path):
    rng = np.random.default_rng(12)
    b = VB.VoiceBank(tmp_path / "b")
    with b.edit():
        for name in ["anna", "boris", "carl", "dina"]:
            p = b.add_person(name.title())
            for s in range(4):
                b.add_samples(p["id"], np.stack([phrase(name, rng) for _ in range(8)]), [{}] * 8, "manual", session=f"m/{s}")
    rep = VB.evaluate([b])
    assert rep["trials"] == 16 and rep["top1"] == 1.0
    assert rep["calibration"]["trials"] == 32
    assert 0.48 <= rep["calibration"]["sure"] <= 0.8
    assert VB.VoiceBank(tmp_path / "b").meta["calibration"]["trials"] == 32


def test_import_skips_people_of_the_other_bank(tmp_path):
    rng = np.random.default_rng(13)
    proj, pers = VB.VoiceBank(tmp_path / "p", "project"), VB.VoiceBank(tmp_path / "me", "personal")
    with proj.edit():
        a = proj.add_person("Anna")
        proj.add_samples(a["id"], np.stack([phrase("anna", rng) for _ in range(8)]), [{}] * 8, "manual", session="s")
    blob = proj.export()
    plan = pers.import_plan(blob, [proj])["people"]
    assert plan[0]["action"] == "skip" and "project bank" in plan[0]["reason"]
    with pers.edit():
        assert pers.import_apply(blob, others=[proj])["added"] == 0
    assert not VB.VoiceBank(tmp_path / "me").people


def test_beautify_block_and_overrides(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 10), ("boris", 10)], seed=1)
    name_cluster(pdir, "20261201_100000", banks, 1, "Anna")
    boris = name_cluster(pdir, "20261201_100000", banks, 2, "Boris")["clusters"]["2"]["person"]
    side = VI.apply_op(pdir, "20261201_100000", banks, {"op": "line_override", "time": "10:00:01", "person": boris})
    banks = VI.open_banks(banks[0].root, banks[1].root)
    assert "Speaker 1 = Anna (confirmed by the user)" in VI.beautify_block(side, banks)
    assert VI.overrides_for(side, banks) == {"10:00:01": "Boris"}


def test_refine_splits_glued_cluster_by_bank(env):
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 12), ("boris", 12)], seed=1)
    name_cluster(pdir, "20261201_100000", banks, 1, "Anna")
    name_cluster(pdir, "20261201_100000", banks, 2, "Boris")
    # Diarization glued Anna and Boris into one cluster; Carl is cluster 2
    data, labels = make_session(pdir, "20261202_100000", [("anna", 8), ("boris", 8), ("carl", 8)], seed=4,
                                labels_from={"boris": 1, "anna": 1, "carl": 2})
    banks = VI.open_banks(banks[0].root, banks[1].root)
    new = VI.refine_labels(pdir, "20261202_100000", data, labels, banks)
    assert len(set(new)) == 3
    assert len(set(new[:8])) == 1 and len(set(new[8:16])) == 1 and new[0] != new[8]
    assert set(new[16:]) == {2}


def test_live_speakers_show_bank_names(tmp_path):
    from speaker_id import LiveSpeakers
    rng = np.random.default_rng(21)
    b = VB.VoiceBank(tmp_path / "b")
    with b.edit():
        p = b.add_person("Anna")
        b.add_samples(p["id"], np.stack([phrase("anna", rng) for _ in range(20)]), [{}] * 20, "manual", session="x")

    class Fake:
        def embed(self, audio):
            return audio            # the "audio" is already a voice vector here

    live = LiveSpeakers(Fake(), gallery=VB.Gallery([b], include_anonymous=False))
    out = [live.label(phrase("anna", rng), 2.5) for _ in range(5)]
    assert out[-1] == "Anna" and out[0] != "Anna"          # named once 3 phrases agree
    other = [live.label(phrase("boris", rng), 3.0) for _ in range(5)]
    assert all(isinstance(x, (int, type(None))) for x in other)
    assert LiveSpeakers(Fake()).label(phrase("anna", rng), 2.5) is None   # no bank: as before


def test_clip_cut_from_original_recording_and_examples(env):
    pdir, banks = env
    sid = "20261201_100000"
    make_session(pdir, sid, [("anna", 10), ("boris", 10)], seed=1)
    name_cluster(pdir, sid, banks, 1, "Anna")
    # The meeting was a video file: its events name the source; the bank has no clip yet
    media = pdir / "audio" / "meeting.wav"
    media.parent.mkdir()
    VI.write_wav(media, np.random.default_rng(0).normal(0, 0.1, 16000 * 60).astype(np.float32))
    (VI.session_dir(pdir, sid) / "events.jsonl").write_text(
        json.dumps({"type": "session", "source": f"file:{media}", "range_start": 0}) + "\n")
    b = VB.VoiceBank(banks[0].root)
    anna = b.find_by_name("Anna")["id"]
    assert not b.clips(anna)
    find = lambda key: pdir if key.startswith(pdir.name + "/") else None
    assert VI.can_listen(b, anna, find)
    clip = VI.make_person_clip(b, anna, find)
    assert clip and clip.exists() and VB.VoiceBank(banks[0].root).clips(anna)
    assert not VI.is_silent(clip)
    ex = VI.person_examples(b, anna, find)
    assert ex and all("annaword" in e["text"] for e in ex)


def test_clips_from_spool_are_not_silent(env, tmp_path):
    pdir, banks = env
    sid = "20261201_100000"
    data, labels = make_session(pdir, sid, [("anna", 6)], seed=1)
    tone = (0.3 * np.sin(np.arange(int(2.5 * 16000)) / 5)).astype(np.float32)
    spool = tmp_path / "spool.raw"
    items, off = [], 0
    with open(spool, "wb") as f:
        for w in data["windows"]:
            pcm = (tone * 32767).astype("<i2")
            items.append((w.t_start, w.t_end, off, len(pcm)))
            f.write(pcm.tobytes())
            off += len(pcm)
    VI.make_clips(pdir, sid, spool, items, data, labels)
    clips = sorted((VI.session_dir(pdir, sid) / "voice_clips").glob("*.wav"))
    assert clips and not any(VI.is_silent(c) for c in clips) and not spool.exists()


def _teams(pdir, data, who):
    """An external transcript: one cue per segment, names by who(voice)."""
    lines = []
    for seg in data["segments"]:
        t = int(seg.t_start)
        lines.append(f"[{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}] {who(seg.words[0].text[:4])}: "
                     + " ".join(w.text for w in seg.words))
    ext = pdir / "external"
    ext.mkdir(exist_ok=True)
    (ext / "teams.transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (ext / "index.json").write_text(json.dumps({"files": [{"name": "teams", "text": "teams.transcript.txt", "sid": None}]}))


def test_teams_never_splits_one_voice(env):
    """Teams calls part of one voice by another name (a room on one account, a cue boundary):
    the cluster stays whole."""
    pdir, banks = env
    data, labels = make_session(pdir, "20261201_100000", [("anna", 8), ("anna", 8), ("boris", 8)], seed=1)
    names = iter(["Anna", "Alex", "Boris"])
    _teams(pdir, data, lambda v: next(names))
    new = VI.refine_labels(pdir, "20261201_100000", data, labels, banks)
    assert new == labels


def test_teams_splits_two_voices(env):
    pdir, banks = env
    data, labels = make_session(pdir, "20261201_100000", [("anna", 8), ("boris", 8), ("carl", 8)], seed=1,
                                labels_from={"anna": 1, "boris": 1, "carl": 2})
    _teams(pdir, data, lambda v: {"anna": "Anna", "bori": "Boris", "carl": "Carl"}[v])
    new = VI.refine_labels(pdir, "20261201_100000", data, labels, banks)
    assert len(set(new[:16])) == 2


def test_one_teams_name_on_two_voices_goes_to_the_bigger(env):
    pdir, banks = env
    data, labels = make_session(pdir, "20261201_100000", [("anna", 24), ("boris", 6), ("carl", 8)], seed=1)
    _teams(pdir, data, lambda v: {"anna": "Alex", "bori": "Alex", "carl": "Carl"}[v])
    side = VI.identify(pdir, "20261201_100000", banks)
    VI.learn(pdir, "20261201_100000", banks, side=side)
    banks = VI.open_banks(banks[0].root, banks[1].root)
    side = VI.identify(pdir, "20261201_100000", banks)       # again: its own samples don't vote
    names = VI.names_for(side, banks)
    assert names[1]["name"] == "Alex" and names[2]["name"] != "Alex" and names[3]["name"] == "Carl"
    alex = banks[0].find_by_name("Alex")["id"]
    assert {banks[0].samples[i]["cluster"] for i in banks[0].person_rows(alex)} == {"1"}


def _beautify(pdir, sid, data, who):
    """A finished Beautify document: one turn per segment, names by who(voice), OUR times."""
    turns = []
    for seg in data["segments"]:
        t = data["start_time"].timestamp() + seg.t_start
        hh = datetime.fromtimestamp(t).strftime("%H:%M:%S")
        turns.append(f'<div class="turn"><span class="who us">{who(seg.words[0].text[:4])}</span>'
                     f'<span class="org">ACME</span><span class="time">{hh}</span><p>…</p></div>')
    sdir = VI.session_dir(pdir, sid)
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "v1.html").write_text("<html><body>" + "\n".join(turns) + "</body></html>", encoding="utf-8")
    (sdir / "manifest.json").write_text(json.dumps({"versions": [{"v": 1, "status": "done", "html": "v1.html"}]}))


NAMES = {"anna": "Anna", "bori": "Boris", "carl": "Carl", "dina": "Dina", "egor": "Egor"}


def test_beautify_names_are_offered_and_learned_on_confirm(env):
    pdir, banks = env
    sid = "20261201_100000"
    data, _ = make_session(pdir, sid, [("anna", 10), ("boris", 10), ("anna", 4)], seed=1)
    _beautify(pdir, sid, data, lambda v: NAMES[v])
    side = VI.identify(pdir, sid, banks)
    assert side["clusters"]["1"]["suggest_new"][0] == {"name": "Anna", "strength": 0.75, "kinds": ["beautify"]}
    VI.learn(pdir, sid, banks, side=side)
    assert not [p for p in VB.VoiceBank(banks[0].root).people.values() if p["kind"] == "named"]   # waits
    side = VI.apply_op(pdir, sid, banks, {"op": "confirm_all"})
    banks = VI.open_banks(banks[0].root, banks[1].root)
    names = VI.names_for(side, banks)
    assert names[1]["name"] == "Anna" and names[2]["name"] == "Boris"
    assert VB.VoiceBank(banks[0].root).samples


def test_beautify_does_not_echo_the_bank(env):
    """Beautify read the bank's names: for a voice the bank is sure of, it has no say."""
    pdir, banks = env
    make_session(pdir, "20261201_100000", [("anna", 12), ("boris", 12)], seed=1)
    name_cluster(pdir, "20261201_100000", banks, 1, "Anna")
    name_cluster(pdir, "20261201_100000", banks, 2, "Boris")
    data, _ = make_session(pdir, "20261202_100000", [("anna", 10), ("boris", 10)], seed=2)
    _beautify(pdir, "20261202_100000", data, lambda v: {"anna": "Boris", "bori": "Anna"}[v])   # swapped
    banks = VI.open_banks(banks[0].root, banks[1].root)
    side = VI.identify(pdir, "20261202_100000", banks)
    names = VI.names_for(side, banks)
    assert names[1]["name"] == "Anna" and names[2]["name"] == "Boris"
    assert not [x for e in side["clusters"].values() for x in e["evidence"] if x["kind"] == "beautify"]


def test_beautify_plus_speech_learns_without_asking(env):
    pdir, banks = env
    sid = "20261201_100000"
    data, _ = make_session(pdir, sid, [("anna", 10), ("boris", 10)], seed=1)
    _beautify(pdir, sid, data, lambda v: NAMES[v])
    VI.identify(pdir, sid, banks)
    side = VI.load_sidecar(pdir, sid)
    side["name_evidence"] = [{"time": "10:00:01", "speaker": 1, "name": "Anna", "kind": "self_intro", "quote": "I'm Anna"}]
    VI.save_sidecar(pdir, sid, side)
    side = VI.identify(pdir, sid, banks)
    VI.learn(pdir, sid, banks, side=side)
    named = {p["name"] for p in VB.VoiceBank(banks[0].root).people.values() if p["kind"] == "named"}
    assert named == {"Anna"}          # Boris: Beautify alone, waits for a confirmation


def test_trusted_beautify_learns(env):
    pdir, banks = env
    sid = "20261201_100000"
    data, _ = make_session(pdir, sid, [("anna", 10), ("boris", 10)], seed=1)
    _beautify(pdir, sid, data, lambda v: NAMES[v])
    side = VI.identify(pdir, sid, banks, trust_beautify=True)
    VI.learn(pdir, sid, banks, side=side, trust_beautify=True)
    b = VB.VoiceBank(banks[0].root)
    assert {p["name"] for p in b.people.values() if p["kind"] == "named"} == {"Anna", "Boris"}
    assert all(s["source"] == "beautify" and s["auto"] for s in b.samples)


def test_unnamed_voice_named_alike_in_two_meetings(env):
    pdir, banks = env
    for k, sid in enumerate(["20261201_100000", "20261202_100000"]):
        banks = VI.open_banks(banks[0].root, banks[1].root)
        data, _ = make_session(pdir, sid, [("carl", 12), ("dina", 3)], seed=10 + k)
        if k == 0:
            side = VI.identify(pdir, sid, banks)
            VI.learn(pdir, sid, banks, side=side)          # Carl becomes an unnamed voice
        _beautify(pdir, sid, data, lambda v: NAMES[v])
        banks = VI.open_banks(banks[0].root, banks[1].root)
        side = VI.identify(pdir, sid, banks)
        VI.learn(pdir, sid, banks, side=side)
    b = VB.VoiceBank(banks[0].root)
    carl = b.find_by_name("Carl")
    assert carl and carl["kind"] == "named" and len({s["session"] for s in b.samples if s["person"] == carl["id"]}) == 2


def test_short_note_name_matches_beautify_full_name_and_corroborates(env):
    pdir, banks = env
    sid = "20261201_100000"
    data, _ = make_session(pdir, sid, [("anna", 10), ("boris", 10)], seed=1)
    _beautify(pdir, sid, data, lambda v: {"anna": "Anna Petrova", "bori": "Room"}[v])
    (pdir / "notes.md").write_text('## Who said it\n- "annaword1 hello" <-- Anna  (at 10:00:03)\n', encoding="utf-8")
    side = VI.identify(pdir, sid, banks)
    assert {x["name"] for x in side["clusters"]["1"]["evidence"]} == {"Anna Petrova"}
    assert not side["clusters"]["2"]["evidence"]                       # "Room" is nobody
    VI.learn(pdir, sid, banks, side=side)
    assert VB.VoiceBank(banks[0].root).find_by_name("Anna Petrova")     # note + Beautify agree: learned
