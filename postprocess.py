#!/usr/bin/env python3
"""After the recognition: the work on a finished session that is not the text itself.

  select    key frames: hide the auto frames that repeat (frame_pick.py; --frames POLICY)
  ocr       the text on the visible auto frames that have none yet (EasyOCR), for Beautify
  speakers  diarization (cluster the voice windows, label the lines by speaker) and the
            speakers' names from the voice banks

main.py run from the console still does ocr + speakers itself when it stops, as before. Run by
the web UI or the batch queue (--defer-post) it stops after the text and leaves
sessions/<sid>/post.json; the server runs this script then (the batch right away, the main window
when the user says so) and again from the Process menu, whole or one step at a time. Picking
key frames before the OCR is what saves the time: on a talk with 100+ frames the OCR is ~10 min.

  python postprocess.py <project> <sid> --project-dir DIR [--steps select,ocr,speakers]
                        [--frames auto|similar-latest|similar-richest|llm|all] [--events FILE]
                        [--voice-bank DIR ...] [--no-voice-learn]
"""

from __future__ import annotations

import argparse
import json
import pickle
import re
import sys
import time
from datetime import timedelta
from pathlib import Path

from events import events

STEPS = ("select", "ocr", "speakers")
LINE_TIME_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]\s?(.*)$")


# ── State: sessions/<sid>/post.json ──────────────────────────────────────────
# {"created", "speakers": {"num_speakers", "threshold", "raw_text", "prefix_text", "spool"} | null,
#  "frames": bool, "done": {step: time}, "pending": [steps main.py left to do]}

def state_path(project_dir: Path, sid: str) -> Path:
    return Path(project_dir) / "sessions" / sid / "post.json"


def load_state(project_dir: Path, sid: str) -> dict:
    try:
        return json.loads(state_path(project_dir, sid).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(project_dir: Path, sid: str, data: dict):
    p = state_path(project_dir, sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def pkl_path(project_dir: Path, sid: str) -> Path:
    return Path(project_dir) / f"session_{sid}.pkl"


# ── Speakers ─────────────────────────────────────────────────────────────────

LINE_MAX_SEC = 60       # a longer run of one speaker is cut at the next sentence end
SENTENCE_END = (".", "!", "?", "…")


def group_lines(segments, cuts=()) -> list[tuple]:
    """Consecutive words of one speaker as ("speech", time, speaker, text) lines. A line also
    ends where the ASR segment ends (a pause), at a sentence end once it is LINE_MAX_SEC long,
    and at every time in cuts (screenshots): a single speaker would otherwise be one line of
    the whole recording with one time, and nothing could be placed inside it."""
    cuts = list(cuts)
    items, cur = [], None       # cur: [time, speaker, words, segment index]
    ci = 0
    for si, seg in enumerate(segments):
        for w in seg.words:
            crossed = False
            while ci < len(cuts) and cuts[ci] <= w.t_start:
                crossed = crossed or (cur is not None and cuts[ci] > cur[0])
                ci += 1
            if (cur and w.speaker == cur[1] and si == cur[3] and not crossed
                    and not (w.t_start - cur[0] >= LINE_MAX_SEC
                             and cur[2][-1].text.rstrip("»\"')]").endswith(SENTENCE_END))):
                cur[2].append(w)
                continue
            if cur:
                items.append(("speech", cur[0], cur[1], " ".join(x.text for x in cur[2])))
            cur = [w.t_start, w.speaker, [w], si]
    if cur:
        items.append(("speech", cur[0], cur[1], " ".join(x.text for x in cur[2])))
    return items


def finalize_diarization(session_data, output_path, num_speakers, cluster_threshold,
                         raw_text=None, prefix_text="", refine=None):
    """Cluster embeddings, label words by speaker, rewrite the transcript.

    raw_text: if given, written to .raw.txt (instead of renaming the provisional file).
    prefix_text: kept verbatim before the diarized lines (earlier part of a continued
    session that has no speaker data)."""
    from speaker_id import cluster_and_label, diarize_words

    segments = session_data["segments"]
    windows = session_data["windows"]
    injections = session_data["injections"]
    start_time = session_data["start_time"]

    if not windows:
        print("[diarization] No embedding windows collected, skipping.")
        return
    if not segments:
        print("[diarization] No ASR segments collected, skipping.")
        return

    print(f"[diarization] Clustering {len(windows)} embedding windows...")
    events.emit("diarization", state="clustering", windows=len(windows))
    labels = cluster_and_label(windows, num_speakers, cluster_threshold)
    if refine:
        try:
            refined = refine(labels)
            if len(set(refined)) > len(set(labels)):
                print(f"[voices] Split {len(set(refined)) - len(set(labels))} speaker(s) the voice bank / "
                      "external transcript tell apart")
            labels = refined
        except Exception as e:
            print(f"[voices] Splitting speakers by the voice bank failed: {e}", file=sys.stderr)

    n_speakers = len(set(labels))
    print(f"[diarization] Found {n_speakers} speaker(s).")
    events.emit("diarization", state="labeling", speakers=n_speakers)

    # Assign speaker labels to every word
    diarize_words(segments, windows, labels)

    # Collect all words in order
    all_words = []
    for seg in segments:
        all_words.extend(seg.words)

    if not all_words:
        print("[diarization] No words to label.")
        return

    items = group_lines(segments, sorted(t for t, _ in injections))  # (kind, time, speaker_or_0, text)

    # Lines whose speaker is known without clustering (app+mic mode: "Me")
    for t_rel, label, content in session_data.get("fixed", []):
        items.append(("speech", t_rel, label, content))

    # Add injection markers (screenshots, selections)
    for t_rel, marker in injections:
        items.append(("injection", t_rel, 0, marker))

    # Sort everything by time
    items.sort(key=lambda x: x[1])

    # Build output lines
    lines = []
    for kind, t, speaker, content in items:
        wall = start_time + timedelta(seconds=t)
        time_str = wall.strftime("%H:%M:%S")
        if kind == "speech":
            lines.append(f"[{time_str}] [{speaker}] {content}" if isinstance(speaker, str)
                         else f"[{time_str}] [Speaker {speaker}] {content}")
        else:
            lines.append(f"[{time_str}] {content}")

    # Keep provisional as .raw.txt, write diarized to original path
    raw_path = output_path.with_suffix(".raw.txt")
    if raw_text is None:
        output_path.replace(raw_path)
    else:
        raw_path.write_text(raw_text, encoding="utf-8")
    output_path.write_text(prefix_text + "\n".join(lines) + "\n", encoding="utf-8")
    print(f"[diarization] Raw transcript kept: {raw_path}")
    print(f"[diarization] Diarized transcript: {output_path}")
    events.emit("diarization", state="done", speakers=n_speakers, path=str(output_path))
    return labels


def identify_voices(project_dir: Path, timestamp: str, data: dict, labels: list, params: dict,
                    banks: list, spool: dict | None = None, learn: bool = True):
    """Name the session's speakers from the voice banks (sessions/<ts>/speakers.json), cut voice
    clips from the phrase spool, and add the sure voices to the banks. Never fails the session.
    spool: {"path", "items"} of main.py's phrase audio (removed once the clips are cut)."""
    try:
        import voiceid
        events.emit("status", state="finalizing", detail="Recognizing speakers by voice")
        if spool:
            voiceid.make_clips(project_dir, timestamp, Path(spool["path"]), [tuple(x) for x in spool["items"]],
                               data, labels)
        side = voiceid.identify(project_dir, timestamp, banks, data=data, labels=labels, params=params)
        if not side:
            return
        if learn:
            res = voiceid.learn(project_dir, timestamp, banks, data=data, side=side)
            side = voiceid.load_sidecar(project_dir, timestamp) or side
            if res["added"]:
                print(f"[voices] Voice bank: +{res['added']} samples"
                      + (f", {res['people']} new voice(s)" if res["people"] else ""))
        print("[voices] Speakers by voice:\n" + voiceid.console_table(side, banks))
        events.emit("speakers", names={str(k): v for k, v in voiceid.names_for(side, banks).items()})
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[voices] Speaker recognition by voice failed: {e}", file=sys.stderr)


def _keep_added_lines(before: str, after: str) -> str:
    """Lines that are not speech and came after the recognition (a frame promoted to a screenshot,
    ...) are not in the session data: put them back, at their time, into the rebuilt transcript."""
    have = set(after.splitlines())
    extra = []
    for line in before.splitlines():
        m = LINE_TIME_RE.match(line)
        if m and m.group(2).startswith("[screenshot:") and line not in have:
            path = m.group(2)[len("[screenshot:"):].rstrip("]").strip()
            if Path(path).exists():
                extra.append((m.group(1), line))
    if not extra:
        return after
    lines = after.splitlines()
    for t, line in extra:
        pos = next((i for i, x in enumerate(lines)
                    if (mm := LINE_TIME_RE.match(x)) and mm.group(1) > t), len(lines))
        lines.insert(pos, line)
    return "\n".join(lines) + "\n"


def run_speakers(project_dir: Path, sid: str, state: dict, banks: list, learn: bool) -> str:
    """Diarize from session_<sid>.pkl (saved by main.py). Returns a line for the log."""
    sp = state.get("speakers") or {}
    pkl = pkl_path(project_dir, sid)
    if not pkl.exists():
        raise RuntimeError("No speaker data for this session: it was recognized with Speakers off")
    with open(pkl, "rb") as f:
        data = pickle.load(f)
    output_path = Path(data.get("transcript_path") or project_dir / "transcripts" / f"transcript_{sid}.txt")
    if not output_path.is_absolute():
        output_path = Path(project_dir) / "transcripts" / output_path.name
    raw_path = output_path.with_suffix(".raw.txt")
    before = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
    # The first run: what main.py worked out (continued sessions); again: the kept .raw.txt
    if sp.get("raw_text") is not None:
        raw_text = sp["raw_text"]
    elif raw_path.exists():
        raw_text = raw_path.read_text(encoding="utf-8")
    else:
        raw_text = None
    events.emit("status", state="finalizing", detail="Finding who speaks when")
    refine = None
    if banks:
        import voiceid
        refine = lambda labels: voiceid.refine_labels(project_dir, sid, data, labels, banks)
    labels = finalize_diarization(data, output_path, sp.get("num_speakers"), float(sp.get("threshold") or 0.7),
                                  raw_text=raw_text, prefix_text=sp.get("prefix_text") or "", refine=refine)
    if not labels:
        return "No speech to tell speakers apart"
    if before:
        after = output_path.read_text(encoding="utf-8")
        merged = _keep_added_lines(before, after)
        if merged != after:
            output_path.write_text(merged, encoding="utf-8")
    if banks:
        spool = sp.get("spool")
        identify_voices(project_dir, sid, data, labels,
                        {"num_speakers": sp.get("num_speakers"), "threshold": sp.get("threshold")},
                        banks, spool=spool if spool and Path(spool["path"]).exists() else None, learn=learn)
    sp["raw_text"] = None       # it is in .raw.txt now
    sp["spool"] = None          # cut into clips (and removed)
    return f"{len(set(labels))} speaker(s)"


# ── Frames ───────────────────────────────────────────────────────────────────

def _frame_images(project: str, sid: str) -> list[tuple[int, str]]:
    """(frame id, image) of the visible auto frames without text yet: each one's first and last state."""
    import sessions as S
    hidden = set(S.load_visibility(project, sid)["frames"])
    out = []
    for g in sorted(S.frame_groups(S.load_scenes(project, sid)), key=lambda g: g["wall_start"]):
        if g["id"] in hidden:
            continue
        for p in (g["path"], g.get("last_path")):
            if p and Path(p).exists() and not Path(p).with_suffix(".txt").exists():
                out.append((g["id"], p))
    return out


def run_ocr(project: str, sid: str) -> str:
    todo = _frame_images(project, sid)
    if not todo:
        return "Nothing to read: every visible frame has its text"
    events.emit("status", state="finalizing", detail=f"Reading text on {len(todo)} frame image(s)")
    import easyocr
    import downloads
    with downloads.watch_easyocr():
        reader = easyocr.Reader(["ru", "en"], gpu=False, verbose=False, quantize=not _cpu_lacks_avx2())
    for k, (fid, path) in enumerate(todo, 1):
        events.emit("post_progress", step="ocr", done=k - 1, total=len(todo))
        try:
            text = "\n".join(reader.readtext(path, detail=0, paragraph=True))
            Path(path).with_suffix(".txt").write_text(text, encoding="utf-8")
            events.emit("frame_ocr", id=fid, path=path, chars=len(text))
        except Exception as e:
            print(f"[OCR error] {path}: {e}", file=sys.stderr)
            events.emit("frame_ocr_error", id=fid, path=path, message=str(e))
    events.emit("post_progress", step="ocr", done=len(todo), total=len(todo))
    return f"Text read on {len(todo)} frame image(s)"


def _cpu_lacks_avx2() -> bool:
    """x86_64 without AVX2 (e.g. the Intel build under Rosetta): PyTorch's quantized kernels
    (fbgemm) would crash with an illegal instruction."""
    import platform
    import subprocess
    import native_helpers
    if platform.machine() != "x86_64" or not native_helpers.IS_MAC:
        return False
    try:
        out = subprocess.run(["sysctl", "-n", "hw.optional.avx2_0"], capture_output=True, text=True).stdout
        return out.strip() != "1"
    except OSError:
        return True


def run_select(project: str, sid: str, policy: str) -> str:
    import frame_pick
    res = frame_pick.apply_policy(project, sid, policy, log=lambda t: events.emit("status", state="finalizing",
                                                                                   detail=t))
    return res["line"]


# ── Run ──────────────────────────────────────────────────────────────────────

def run(project: str, sid: str, project_dir: Path, steps: list[str], policy: str = "all",
        banks: list | None = None, learn: bool = True) -> dict:
    """Run the steps in order; one failing doesn't stop the others. {step: {"ok", "line"}}."""
    state = load_state(project_dir, sid)
    results = {}
    for step in [s for s in STEPS if s in steps]:
        events.emit("post_step", step=step, state="running")
        t0 = time.time()
        try:
            if step == "select":
                line = run_select(project, sid, policy)
            elif step == "ocr":
                line = run_ocr(project, sid)
            else:
                line = run_speakers(project_dir, sid, state, banks or [], learn)
            results[step] = {"ok": True, "line": line}
            state.setdefault("done", {})[step] = time.time()
            state["pending"] = [s for s in state.get("pending", []) if s != step]
        except Exception as e:
            import traceback
            traceback.print_exc()
            results[step] = {"ok": False, "line": str(e)}
        save_state(project_dir, sid, state)
        print(f"[post] {step}: {results[step]['line']} ({time.time() - t0:.1f} s)")
        events.emit("post_step", step=step, state="done" if results[step]["ok"] else "error",
                    line=results[step]["line"], seconds=round(time.time() - t0, 1))
    return results


def main():
    import native_helpers
    native_helpers.utf8_stdio()
    ap = argparse.ArgumentParser(description="Key frames, frame OCR and speakers for a recognized session")
    ap.add_argument("project")
    ap.add_argument("sid")
    ap.add_argument("--project-dir", default=None, help="The transcript's folder (default projects/<project>)")
    ap.add_argument("--steps", default="select,ocr,speakers")
    ap.add_argument("--frames", default="all", help="Key frames: all | auto | similar-latest | similar-richest | llm")
    ap.add_argument("--events", default=None)
    ap.add_argument("--voice-bank", action="append", default=[], metavar="DIR")
    ap.add_argument("--no-voice-learn", action="store_true")
    a = ap.parse_args()
    if a.events:
        events.open(a.events)
    project_dir = Path(a.project_dir) if a.project_dir else Path("projects") / a.project
    steps = [s.strip() for s in a.steps.split(",") if s.strip()]
    bad = [s for s in steps if s not in STEPS]
    if bad:
        sys.exit(f"Unknown step(s): {', '.join(bad)} (choose from {', '.join(STEPS)})")
    banks = []
    if a.voice_bank and "speakers" in steps:
        try:
            import voiceid
            banks = voiceid.open_banks(*a.voice_bank[:2])
        except Exception as e:
            print(f"[voices] Voice bank not used: {e}", file=sys.stderr)
    res = run(a.project, a.sid, project_dir, steps, a.frames, banks, not a.no_voice_learn)
    events.emit("post_done", results=res)
    events.close()
    sys.exit(0 if all(r["ok"] for r in res.values()) else 1)


if __name__ == "__main__":
    main()
