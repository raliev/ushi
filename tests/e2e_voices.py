#!/usr/bin/env python3
"""End-to-end check of the voice bank with real audio: macOS `say` voices play the people.

  meeting 1: Daniel, Karen and Samantha talk; a Teams-style .vtt of the meeting (with names,
             its clock 30 s ahead of ours) is in the transcript's external/ folder
             → the recorder names the clusters from it and puts the three voices in the bank
  meeting 2: the same three people say other things, and Moira (new) joins
             → the three are named by voice alone; Moira stays "Speaker N" and becomes an
               anonymous voice
  then:      export the bank, import it into an empty "colleague" bank, and meeting 2 is
             identified the same way with that bank

Runs main.py (Whisper small, CPU) on generated audio files. Usage:
  python tests/e2e_voices.py [workdir]      (macOS only; ~3-5 minutes)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import voicebank as VB  # noqa: E402
import voiceid as VI  # noqa: E402

PEOPLE = {"Daniel": "Daniel Brown", "Karen": "Karen White", "Samantha": "Sam Lee", "Moira": "Moira Kelly"}

MEETING1 = [
    ("Daniel", "Good morning everyone. Let's start with the delivery schedule for the new warehouse in Denver."),
    ("Karen", "Thanks Daniel. The first trucks arrive on Monday, and we still need two more forklift drivers."),
    ("Samantha", "I can help with hiring. We posted the job last week and got about thirty applications so far."),
    ("Daniel", "Great. Karen, what about the inventory system? Is the barcode integration finished?"),
    ("Karen", "Almost. The scanners work, but the reports still show the old product codes for some items."),
    ("Samantha", "The old codes come from the spreadsheet we imported in March. I will clean that up today."),
    ("Daniel", "Perfect. Let's also review the budget. We are about five percent over on equipment."),
    ("Karen", "Most of that is the conveyor belt. The supplier raised the price after our first order."),
    ("Samantha", "We could ask for a discount if we commit to the maintenance contract for two years."),
    ("Daniel", "Good idea. Please prepare a short proposal, and we will discuss it on Thursday."),
]

MEETING2 = [
    ("Karen", "Hi all, quick update. The scanners now show the right product codes in every report."),
    ("Moira", "Hello, I am joining from the finance team. I want to understand the conveyor costs."),
    ("Daniel", "Welcome Moira. The supplier raised the price, and we are negotiating a maintenance deal."),
    ("Samantha", "I sent the proposal yesterday. They offered a seven percent discount for a two year contract."),
    ("Moira", "That sounds reasonable. Can you send me the numbers so I can update the forecast?"),
    ("Karen", "Sure. I will also add the forklift costs, since we hired two new drivers this week."),
    ("Daniel", "Excellent work. Next week we focus on the safety training before the warehouse opens."),
    ("Samantha", "I booked the trainer for Tuesday morning. Everyone on the floor team must attend."),
    ("Moira", "One more thing, please keep receipts for every purchase above five hundred dollars."),
    ("Moira", "Also, the auditors visit in January, so every invoice needs a purchase order number."),
    ("Daniel", "Noted. Moira, could you send a short checklist for the audit to the whole team?"),
    ("Moira", "Of course. I will send it tomorrow, together with the updated forecast and the budget."),
    ("Daniel", "Thanks everyone, that is all for today."),
]

PY = os.environ.get("VOICE_REC_PYTHON") or sys.executable
GAP = 1.2


def tts(voice: str, text: str, out: Path) -> np.ndarray:
    aiff = out.with_suffix(".aiff")
    subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(aiff), "-ac", "1", "-ar", "16000",
                    "-f", "s16le", str(out)], check=True)
    return np.fromfile(out, dtype="<i2")


def build(turns, work: Path, name: str) -> tuple[Path, list]:
    parts, cues, t = [], [], 1.0
    parts.append(np.zeros(int(16000 * 1.0), np.int16))
    for i, (voice, text) in enumerate(turns):
        pcm = tts(voice, text, work / f"{name}_{i}.pcm")
        cues.append((t, t + len(pcm) / 16000, voice, text))
        parts += [pcm, np.zeros(int(16000 * GAP), np.int16)]
        t += len(pcm) / 16000 + GAP
    audio = np.concatenate(parts)
    wav = work / f"{name}.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(audio.tobytes())
    return wav, cues


def vtt(cues, offset: float) -> str:
    def ts(x):
        return f"{int(x // 3600):02d}:{int(x // 60 % 60):02d}:{x % 60:06.3f}"
    out = ["WEBVTT", ""]
    for a, b, voice, text in cues:
        out += [f"{ts(a + offset)} --> {ts(b + offset)}", f"<v {PEOPLE[voice]}>{text}</v>", ""]
    return "\n".join(out)


def run_main(pdir: Path, wav: Path, banks: list[Path]) -> str:
    cmd = [PY, "-u", str(ROOT / "main.py"), pdir.name, "30", "--project-dir", str(pdir),
           "--source", f"file:{wav}", "--speakers", "auto", "--lang", "en", "--asr-model", "small",
           "--device", "cpu"]
    for b in banks:
        cmd += ["--voice-bank", str(b)]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=1200)
    log = p.stdout + p.stderr
    (pdir / f"run-{wav.stem}.log").write_text(log)
    if p.returncode != 0:
        print(log[-3000:])
        raise SystemExit(f"main.py failed on {wav.name}")
    return log


def latest_sid(pdir: Path) -> str:
    return sorted(p.stem[len("session_"):] for p in pdir.glob("session_*.pkl"))[-1]


def truth(side: dict, data: dict, cues, voice_of=lambda v: v) -> dict:
    """Cluster → the voice that spoke most of its windows (ground truth from the cues)."""
    acc = {}
    for w, lab in zip(data["windows"], side["window_labels"]):
        mid = (w.t_start + w.t_end) / 2
        v = next((c[2] for c in cues if c[0] - 0.3 <= mid <= c[1] + 0.3), None)
        if v:
            acc.setdefault(str(lab), {}).setdefault(v, 0)
            acc[str(lab)][v] += w.t_end - w.t_start
    return {c: max(d, key=d.get) for c, d in acc.items()}


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        check.failed += 1


check.failed = 0


def main():
    work = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="voices-e2e-"))
    work.mkdir(parents=True, exist_ok=True)
    print(f"Work dir: {work}")
    audio = work / "audio"
    audio.mkdir(exist_ok=True)
    wav1, cues1 = build(MEETING1, audio, "meeting1")
    wav2, cues2 = build(MEETING2, audio, "meeting2")
    print(f"Audio: {wav1.name} {cues1[-1][1]:.0f} s, {wav2.name} {cues2[-1][1]:.0f} s")

    bank, personal = work / "bank", work / "personal"
    for d in (bank, personal):
        shutil.rmtree(d, ignore_errors=True)

    # Meeting 1, with a Teams transcript
    p1 = work / "proj" / "meeting1"
    shutil.rmtree(p1, ignore_errors=True)
    (p1 / "external").mkdir(parents=True)
    import external
    text = external.normalize("teams.vtt", vtt(cues1, 30.0).encode())
    (p1 / "external" / "teams.vtt").write_text(vtt(cues1, 30.0))
    (p1 / "external" / "teams.transcript.txt").write_text(text)
    (p1 / "external" / "index.json").write_text(json.dumps(
        {"files": [{"name": "teams", "original": "teams.vtt", "text": "teams.transcript.txt", "sid": None}]}))
    print("Meeting 1 (with Teams transcript)...")
    log = run_main(p1, wav1, [bank, personal])
    print("\n".join(l for l in log.splitlines() if "[voices]" in l or "Speaker " in l and "score" in l))
    sid1 = latest_sid(p1)
    side1 = VI.load_sidecar(p1, sid1)
    data1 = VI.load_pickle(p1, sid1)
    t1 = truth(side1, data1, cues1)
    banks = VI.open_banks(bank, personal)
    names1 = VI.names_for(side1, banks)
    print("Meeting 1:", {c: (t1.get(str(c)), n["name"], n["level"]) for c, n in names1.items()})
    check(abs((side1["external"].get("offset") or 0) + 30) < 3, f"Teams clock offset found: {side1['external'].get('offset')}")
    right = [c for c, n in names1.items() if n["name"] and t1.get(str(c)) and PEOPLE[t1[str(c)]] == n["name"]]
    wrong = [c for c, n in names1.items() if n["name"] and t1.get(str(c)) and PEOPLE[t1[str(c)]] != n["name"]]
    check(len({names1[c]["name"] for c in right}) == 3 and not wrong, f"meeting 1: all 3 people named from Teams (right {right}, wrong {wrong})")
    known = {p["name"] for p in VB.VoiceBank(bank).people.values() if p["kind"] == "named"}
    check(known == {"Daniel Brown", "Karen White", "Sam Lee"}, f"bank learned the 3 people: {sorted(known)}")
    clips = sum(len(VB.VoiceBank(bank).clips(p)) for p in VB.VoiceBank(bank).people)
    check(clips >= 3, f"voice clips saved in the bank: {clips}")

    # Meeting 2, no Teams: voices only
    p2 = work / "proj" / "meeting2"
    shutil.rmtree(p2, ignore_errors=True)
    p2.mkdir(parents=True)
    print("Meeting 2 (voices only)...")
    log = run_main(p2, wav2, [bank, personal])
    print("\n".join(l for l in log.splitlines() if "[voices]" in l or "Speaker " in l and "score" in l))
    sid2 = latest_sid(p2)
    side2 = VI.load_sidecar(p2, sid2)
    data2 = VI.load_pickle(p2, sid2)
    t2 = truth(side2, data2, cues2)
    banks = VI.open_banks(bank, personal)
    names2 = VI.names_for(side2, banks)
    print("Meeting 2:", {c: (t2.get(str(c)), n["name"] or n["guess"], n["level"], side2["clusters"][str(c)]["score"])
                         for c, n in names2.items()})
    named = {c: n["name"] for c, n in names2.items() if n["name"]}
    wrong = [c for c, n in named.items() if t2.get(str(c)) and PEOPLE[t2[str(c)]] != n]
    check({n for n in named.values()} == {"Daniel Brown", "Karen White", "Sam Lee"} and not wrong,
          f"meeting 2: the 3 known people named by voice (named {named}, wrong {wrong})")
    moira = [c for c, v in t2.items() if v == "Moira"]
    check(moira and all(names2[int(c)]["name"] is None for c in moira), f"meeting 2: Moira (new) stays unnamed: clusters {moira}")
    anon = [p for p in VB.VoiceBank(bank).people.values() if p["kind"] == "anonymous"]
    check(len(anon) >= 1, f"Moira kept as an anonymous voice: {[p['name'] for p in anon]}")
    # The user names Moira: the anonymous voice gets the name
    if moira:
        VI.apply_op(p2, sid2, VI.open_banks(bank, personal), {"op": "new_person", "cluster": moira[0], "name": "Moira Kelly"})
        b = VB.VoiceBank(bank)
        check(b.find_by_name("Moira Kelly") is not None and not [p for p in b.people.values() if p["kind"] == "anonymous"],
              "naming Moira turned the anonymous voice into Moira Kelly")

    # Export → a colleague's empty bank → the same result
    blob = VB.VoiceBank(bank).export(clips=True, author="tester")
    coll = work / "colleague"
    shutil.rmtree(coll, ignore_errors=True)
    cb = VB.VoiceBank(coll)
    with cb.edit():
        res = cb.import_apply(blob)
    print("Import:", res)
    side3 = VI.identify(p2, sid2, VI.open_banks(coll))
    n3 = {c: n["name"] for c, n in VI.names_for(side3, VI.open_banks(coll)).items() if n["name"]}
    check(set(n3.values()) >= {"Daniel Brown", "Karen White", "Sam Lee"}, f"colleague's imported bank names meeting 2: {n3}")
    rep = VB.evaluate([VB.VoiceBank(bank)], save=False)
    print("Eval:", {k: rep.get(k) for k in ("trials", "open_set", "top1")})
    print(f"\n{'ALL OK' if not check.failed else f'{check.failed} CHECK(S) FAILED'}  (work dir {work})")
    sys.exit(1 if check.failed else 0)


if __name__ == "__main__":
    main()
