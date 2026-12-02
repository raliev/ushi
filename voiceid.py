"""Speaker identification of one meeting against the voice banks, and learning from it.

The meeting's diarization (cluster numbers = "Speaker N" in the transcript) stays as it is;
this module names the clusters:
  sessions/<sid>/speakers.json   the sidecar: cluster → person, level, score, evidence
  sessions/<sid>/voice_clips/    a few short recordings per cluster (from the recorder's spool)

Evidence besides the voice: an external transcript of the same meeting (Teams), "Who said it"
notes, names heard in the speech (an LLM pass, see name_evidence_*), manual choices in the UI.
Needs no torch: the server uses it on saved sessions.
"""

from __future__ import annotations

import contextlib
import json
import pickle
import re
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

import voicebank as VB

SIDECAR = "speakers.json"
SAMPLE_RATE = 16000
CLIP_SEC = 8.0
LEVELS_SHOWN = ("sure", "manual")      # levels whose name replaces "Speaker N"


# ── files ─────────────────────────────────────────────────────────────────

def session_dir(pdir: Path, sid: str) -> Path:
    return Path(pdir) / "sessions" / sid


def sidecar_path(pdir: Path, sid: str) -> Path:
    return session_dir(pdir, sid) / SIDECAR


def load_sidecar(pdir: Path, sid: str) -> dict | None:
    p = sidecar_path(pdir, sid)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_sidecar(pdir: Path, sid: str, data: dict):
    p = sidecar_path(pdir, sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    data["updated"] = datetime.now().isoformat(timespec="seconds")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def pickle_path(pdir: Path, sid: str) -> Path:
    return Path(pdir) / f"session_{sid}.pkl"


def load_pickle(pdir: Path, sid: str) -> dict | None:
    p = pickle_path(pdir, sid)
    if not p.exists():
        return None
    import speaker_id  # noqa: F401  (the pickled dataclasses live there)
    with open(p, "rb") as f:
        return pickle.load(f)


def session_key(pdir: Path, sid: str) -> str:
    return f"{Path(pdir).name}/{sid}"


def transcript_file(pdir: Path, sid: str) -> Path:
    return Path(pdir) / "transcripts" / f"transcript_{sid}.txt"


SPEAKER_LINE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\] \[Speaker (\d+)\] ?(.*)$")


def transcript_speakers(pdir: Path, sid: str) -> list[int]:
    p = transcript_file(pdir, sid)
    if not p.exists():
        return []
    nums = [int(m.group(2)) for m in (SPEAKER_LINE.match(l) for l in p.read_text(encoding="utf-8").splitlines()) if m]
    return sorted(set(nums))


# ── window labels ─────────────────────────────────────────────────────────

def window_labels(pdir: Path, sid: str, data: dict, side: dict | None = None) -> list[int] | None:
    """Cluster number of every embedding window, as in the transcript. Stored in the sidecar by
    the recorder; for older sessions the clustering is re-run (it is deterministic) and checked
    against the speaker numbers in the transcript."""
    from speaker_id import cluster_and_label
    windows = data.get("windows") or []
    if not windows:
        return None
    if side and len(side.get("window_labels") or []) == len(windows):
        return [int(x) for x in side["window_labels"]]
    params = (side or {}).get("params") or {}
    want = transcript_speakers(pdir, sid)
    tries = [(params.get("num_speakers"), params.get("threshold", 0.7))]
    if want:
        tries += [(None, 0.7), (len(want), 0.7)]
    labels = None
    for n, th in tries:
        labels = cluster_and_label(windows, n, th or 0.7)
        if not want or sorted(set(labels)) == want:
            return labels
    return labels


# ── evidence ──────────────────────────────────────────────────────────────

EXT_LINE = re.compile(r"^\[(\d{1,2}):(\d{2}):(\d{2})\] ([^:\[\]]{2,60}): (.*)$")
WORD = re.compile(r"\w{4,}", re.U)


def _secs(h, m, s) -> int:
    return int(h) * 3600 + int(m) * 60 + int(s)


def external_files(pdir: Path, sid: str) -> list[Path]:
    idx = Path(pdir) / "external" / "index.json"
    if not idx.exists():
        return []
    try:
        files = json.loads(idx.read_text(encoding="utf-8")).get("files", [])
    except (OSError, json.JSONDecodeError):
        return []
    out = []
    for f in files:
        if f.get("sid") not in (None, sid) or str(f.get("source", "")).startswith("youtube"):
            continue
        p = Path(pdir) / "external" / f["text"]
        if p.exists():
            out.append(p)
    return out


def parse_external(text: str) -> list[tuple[float, str, str]]:
    out = []
    for line in text.splitlines():
        m = EXT_LINE.match(line.strip())
        if m:
            out.append((float(_secs(m.group(1), m.group(2), m.group(3))), m.group(4).strip(), m.group(5)))
    return out


def align_offset(words: list[tuple[float, str]], ext: list[tuple[float, str, str]]) -> tuple[float | None, int]:
    """Our clock minus theirs, from words both transcripts share (vote of time differences)."""
    ours: dict[str, list[float]] = {}
    for t, w in words:
        for tok in WORD.findall(w.lower()):
            ours.setdefault(tok, []).append(t)
    votes = []
    for i, (t, _, text) in enumerate(ext):
        end = ext[i + 1][0] if i + 1 < len(ext) else t + 10
        toks = WORD.findall(text.lower())
        for k, tok in enumerate(toks):
            ts = ours.get(tok)
            if not ts or len(ts) > 6:
                continue
            te = t + (end - t) * (k + 0.5) / max(len(toks), 1)
            votes += [x - te for x in ts]
    if len(votes) < 8:
        return None, len(votes)
    votes = np.asarray(votes)
    hist, edges = np.histogram(votes, bins=np.arange(-7200, 7202, 2.0))
    k = int(np.argmax(hist))
    peak = (edges[k] + edges[k + 1]) / 2
    near = votes[np.abs(votes - peak) <= 3]
    if len(near) < 8:
        return None, len(near)
    return float(np.median(near)), int(len(near))


EDGE_SEC = 1.0
SPLIT_MAX_SIM = 0.6         # parts of a cluster that sound this alike are one voice: never split
# (measured: different people glued by diarization ~0.5; one voice under two Teams names 0.6-0.97)


def teams_window_names(pdir: Path, sid: str, data: dict, edge: bool = True) -> tuple[list, dict]:
    """The external transcript's speaker name at every embedding window (None where it has no
    line), after aligning the clocks by shared words."""
    files = external_files(pdir, sid)
    names: list = [None] * len(data.get("windows") or [])
    info = {"files": [], "offset": None}
    if not files:
        return names, info
    words = [(w.t_start, w.text) for seg in data.get("segments", []) for w in seg.words]
    for p in files:
        ext = parse_external(p.read_text(encoding="utf-8", errors="replace"))
        if len(ext) < 3:
            continue
        off, votes = align_offset(words, ext)
        info["files"].append({"name": p.name, "lines": len(ext), "offset": off, "votes": votes})
        if off is None:
            continue
        info["offset"] = off
        starts = np.array([e[0] for e in ext])
        # Where the speaker changes, the cues' times are only roughly right (Teams cuts ~10 s
        # blocks): windows within EDGE_SEC of such a change get no name
        changes = np.array([starts[i] for i in range(1, len(ext)) if ext[i][1] != ext[i - 1][1]])
        for k, w in enumerate(data["windows"]):
            if names[k] is not None:
                continue
            a, b = w.t_start - off, w.t_end - off
            mid = (a + b) / 2
            i = int(np.searchsorted(starts, mid, side="right")) - 1
            if i < 0 or mid - ext[i][0] > 60:
                continue
            if edge and len(changes) and np.any((changes > a - EDGE_SEC) & (changes < b + EDGE_SEC)):
                continue
            names[k] = ext[i][1]
    return names, info


def named_evidence(names: list, data: dict, labels: list[int], kind: str, src: str,
                   strong: tuple = (0.7, 8.0, 0.95), medium: tuple = (0.5, 4.0, 0.6)) -> dict:
    """Cluster → a name from per-window names (an external transcript, a Beautify document).
    A name is owned by the cluster that spoke most under it; in other clusters it only counts
    when they sound like the owner (cue boundaries and shared room microphones put names on
    the wrong voice). strong/medium = (share, seconds, strength)."""
    acc: dict[str, dict[str, float]] = {}
    for w, lab, name in zip(data["windows"], labels, names):
        if name:
            acc.setdefault(str(lab), {}).setdefault(name, 0.0)
            acc[str(lab)][name] += w.t_end - w.t_start
    owner = {}
    for c, nm in acc.items():
        for n, d in nm.items():
            if d > owner.get(n, (0, None))[0]:
                owner[n] = (d, c)
    cent = {}

    def centroid(c):
        if c not in cent:
            idx = [i for i, l in enumerate(labels) if str(l) == c]
            cent[c] = VB._norm(np.stack([data["windows"][i].vector for i in idx]).mean(axis=0))
        return cent[c]
    ev: dict[str, list] = {}
    for c, nm in acc.items():
        nm = {n: d for n, d in nm.items()
              if owner[n][1] == c or float(centroid(owner[n][1]) @ centroid(c)) >= SPLIT_MAX_SIM}
        if not nm:
            continue
        name, d = max(nm.items(), key=lambda kv: kv[1])
        covered = sum(nm.values())
        share = d / covered if covered else 0
        for need_share, need_sec, strength in (strong, medium):
            if share >= need_share and d >= need_sec:
                ev.setdefault(c, []).append({"kind": kind, "name": name, "strength": strength,
                                             "seconds": round(float(d), 1),
                                             "detail": f"{src}: {round(share * 100)}% of {round(covered)} s"})
                break
    return ev


def teams_evidence(pdir: Path, sid: str, data: dict, labels: list[int], wnames: tuple | None = None) -> tuple[dict, dict]:
    """Cluster → names from an external transcript, by time overlap after aligning the clocks."""
    names, info = wnames or teams_window_names(pdir, sid, data, edge=False)
    if info.get("offset") is None:
        return {}, info
    src = info["files"][-1]["name"].rsplit(".transcript", 1)[0] if info["files"] else "external"
    return named_evidence(names, data, labels, "teams", src), info


# ── the Beautify document's speaker attribution ──────────────────────────

BEAUTIFY_TURN = re.compile(r'<span class="who[^"]*">(.*?)</span>(.{0,400}?)<span class="time">\s*(\d{1,2}):(\d{2}):(\d{2})\s*</span>',
                           re.S)
GENERIC_NAME = re.compile(r"^(speaker|спикер|unknown|неизвест|participant|участник|voice|голос|client|клиент|room|комната|"
                          r"all|everyone|все|group|группа|audience|multiple|several|others?|ведущ\w*|host|moderator|"
                          r"модератор|interviewer|интервьюер|guest|гость|presenter|докладчик|зрител\w*|"
                          r"собеседник\w*|male|female|мужчина|женщина)\b|[()?]", re.I)


def beautify_doc(pdir: Path, sid: str) -> Path | None:
    """The latest finished Beautify document of a session."""
    m = session_dir(pdir, sid) / "manifest.json"
    if not m.exists():
        return None
    try:
        versions = json.loads(m.read_text(encoding="utf-8")).get("versions", [])
    except (OSError, json.JSONDecodeError):
        return None
    for v in reversed(versions):
        if v.get("status") == "done" and v.get("html"):
            p = session_dir(pdir, sid) / v["html"]
            if p.exists():
                return p
    return None


def beautify_window_names(pdir: Path, sid: str, data: dict) -> tuple[list, dict]:
    """Who the Beautify document says speaks at every window. Its turns carry OUR times
    (HH:MM:SS of the transcript), so no clock alignment is needed. Generic labels
    ("Speaker 3", "Client (ops)") are ignored."""
    import html as _html
    names: list = [None] * len(data.get("windows") or [])
    doc = beautify_doc(pdir, sid)
    if not doc or not names:
        return names, {}
    st = data["start_time"]
    t0 = st.hour * 3600 + st.minute * 60 + st.second
    turns, roles = [], set()
    for m in BEAUTIFY_TURN.finditer(doc.read_text(encoding="utf-8", errors="replace")):
        name = " ".join(_html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).split())
        if name and GENERIC_NAME.search(name):
            roles.add(name)
        if not name or GENERIC_NAME.search(name):
            name = None
        turns.append(((_secs(m.group(3), m.group(4), m.group(5)) - t0) % 86400, name))
    speakers = sorted({n for _, n in turns if n})
    if len(turns) < 2:
        return names, {"doc": doc.name, "turns": len(turns), "speakers": speakers, "roles": sorted(roles)}
    turns.sort(key=lambda t: t[0])
    starts = np.array([t for t, _ in turns])
    for k, w in enumerate(data["windows"]):
        mid = (w.t_start + w.t_end) / 2
        i = int(np.searchsorted(starts, mid + 0.5, side="right")) - 1
        if i >= 0 and mid - turns[i][0] <= 180:
            names[k] = turns[i][1]
    return names, {"doc": doc.name, "turns": len(turns), "speakers": speakers, "roles": sorted(roles)}


def beautify_evidence(pdir: Path, sid: str, data: dict, labels: list[int]) -> tuple[dict, dict]:
    """Medium evidence from the Beautify document: an LLM's reading of the content, never as
    strong as a meeting account."""
    names, info = beautify_window_names(pdir, sid, data)
    if not any(names):
        return {}, info
    return named_evidence(names, data, labels, "beautify", f"Beautify {info.get('doc', '')}".strip(),
                          strong=(0.75, 20.0, 0.75), medium=(0.5, 8.0, 0.5)), info


def refine_labels(pdir: Path, sid: str, data: dict, labels: list[int], banks: list[VB.VoiceBank]) -> list[int]:
    """Split clusters that diarization glued from two known people. A window's identity is the
    external transcript's name at that time, else the bank person its voice clearly matches.
    A cluster with 2+ identities of 6 s+ (and 20%+ of it) each is split; windows without an
    identity go to the closest part. The biggest part keeps the number, others get new ones."""
    windows = data.get("windows") or []
    if not windows:
        return labels
    names, _ = teams_window_names(pdir, sid, data, edge=False)
    vec = VB._norm(np.stack([w.vector for w in windows]))
    dur = np.array([w.t_end - w.t_start for w in windows])
    ident = list(names)
    gal = VB.Gallery(banks, include_anonymous=False)
    if len(gal):
        sc = gal.score_windows(vec)
        cal = gal.calibration
        for i in range(len(windows)):
            if ident[i] or dur[i] < VB.MIN_SCORE_SEC:
                continue
            o = np.argsort(-sc[i])
            second = sc[i, o[1]] if len(o) > 1 else -1
            if sc[i, o[0]] >= cal["sure"] and sc[i, o[0]] - second >= 2 * cal["margin"]:
                ident[i] = gal.people[o[0]]["name"]
    labels = list(labels)
    nxt = max(labels) + 1
    for c in sorted(set(labels)):
        idx = [i for i, l in enumerate(labels) if l == c]
        total = dur[idx].sum()
        per: dict[str, float] = {}
        for i in idx:
            if ident[i]:
                per[ident[i]] = per.get(ident[i], 0) + dur[i]
        parts = [n for n, d in sorted(per.items(), key=lambda kv: -kv[1]) if d >= max(6.0, 0.2 * total)]
        if len(parts) < 2:
            continue
        cents = np.stack([VB._norm(vec[[i for i in idx if ident[i] == n]].mean(axis=0)) for n in parts])
        # A part that sounds like a bigger one is the same voice under another label (a meeting
        # room on one account, a cue boundary): it stays with that part
        keep = [0]
        for k in range(1, len(parts)):
            if max(float(cents[k] @ cents[j]) for j in keep) < SPLIT_MAX_SIM:
                keep.append(k)
        if len(keep) < 2:
            continue
        parts, cents = [parts[k] for k in keep], cents[keep]
        new_label = {parts[0]: c}
        for n in parts[1:]:
            new_label[n] = nxt
            nxt += 1
        for i in idx:
            n = ident[i] if ident[i] in new_label else parts[int(np.argmax(cents @ vec[i]))]
            labels[i] = new_label[n]
    return labels


NOTE_RE = re.compile(r'^\s*(?:[-*]\s*)?"(.+?)"\s*<--\s*(.+?)(?:\s{2,}\(at (\d{2}):(\d{2}):(\d{2})\))?\s*$')


def notes_evidence(pdir: Path, data: dict, labels: list[int]) -> dict:
    """"Who said it" notes (quote <-- Name (at HH:MM:SS)) → the cluster speaking at that time."""
    p = Path(pdir) / "notes.md"
    if not p.exists() or not data.get("windows"):
        return {}
    start = data["start_time"]
    t0 = start.hour * 3600 + start.minute * 60 + start.second
    last = max(w.t_end for w in data["windows"])
    ev: dict[str, list] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        m = NOTE_RE.match(line)
        if not m or not m.group(3):
            continue
        rel = (_secs(m.group(3), m.group(4), m.group(5)) - t0) % 86400
        if rel > last + 5:
            continue
        votes: dict[str, float] = {}
        for w, lab in zip(data["windows"], labels):
            if w.t_end >= rel - 1 and w.t_start <= rel + 8:
                votes[str(lab)] = votes.get(str(lab), 0) + (w.t_end - w.t_start)
        if votes:
            c = max(votes, key=votes.get)
            ev.setdefault(c, []).append({"kind": "notes", "name": m.group(2).strip(), "strength": 0.85,
                                         "detail": f'"{m.group(1)[:80]}"'})
    return ev


SPEECH_KINDS = {"self_intro": 0.6, "addressed": 0.4, "mentioned": 0.0}


def speech_evidence(items: list[dict]) -> dict:
    """Names heard in the speech (from the LLM pass, stored in the sidecar) → weak evidence.
    Never strong enough to learn from without a confirmation."""
    ev: dict[str, dict[str, dict]] = {}
    for it in items or []:
        c, name = str(it.get("speaker") or ""), " ".join(str(it.get("name") or "").split())
        w = SPEECH_KINDS.get(it.get("kind"), 0.3)
        if not c or not name or w <= 0:
            continue
        e = ev.setdefault(c, {}).setdefault(name, {"kind": "speech", "name": name, "strength": 0.0, "detail": ""})
        e["strength"] = min(0.8, e["strength"] + w)
        if not e["detail"] and it.get("quote"):
            e["detail"] = f'{it.get("time", "")} "{str(it["quote"])[:80]}"'.strip()
    return {c: list(names.values()) for c, names in ev.items()}


def _canonical_names(ev: dict, pool: list[str]):
    """"Ronald" (a Who said it note) → "Ronald Wilson" when exactly one known full name starts
    with it (the banks' people, the Beautify document's speakers)."""
    full = sorted({" ".join(n.split()) for n in pool if n and " " in n.strip()})
    for items in ev.values():
        for e in items:
            short = e["name"].strip()
            if " " in short or not short:
                continue
            hits = [f for f in full if f.casefold().startswith(short.casefold() + " ")]
            if len(hits) == 1:
                e["detail"] = (e.get("detail") or "") + f" ({short})"
                e["name"] = hits[0]


def _resolve_names(ev: dict, banks: list[VB.VoiceBank]):
    """Attach the bank person to each piece of evidence by name (or alias)."""
    for items in ev.values():
        for e in items:
            for b in banks:
                p = b.find_by_name(e["name"])
                if p:
                    e["person"] = p["id"]
                    break
            else:
                e.setdefault("person", None)


def _corroborated(e: dict, trust_beautify: bool = False) -> bool:
    """A Beautify name counts as learnable when the user trusts Beautify, or when an independent
    signal says the same name for the cluster: heard in the speech, a Who said it note."""
    if trust_beautify:
        return True
    b = {x["name"] for x in e.get("evidence", []) if x["kind"] == "beautify" and x["strength"] >= 0.75}
    other = {x["name"] for x in e.get("evidence", []) if x["kind"] in ("speech", "notes")}
    return bool(b & other)


def merge_evidence(*parts: dict) -> dict:
    out: dict[str, list] = {}
    for part in parts:
        for c, items in part.items():
            out.setdefault(c, []).extend(items)
    return out


# ── identification ────────────────────────────────────────────────────────

def identify(pdir: Path, sid: str, banks: list[VB.VoiceBank], data: dict | None = None,
             labels: list[int] | None = None, params: dict | None = None, use_external: bool = True,
             trust_beautify: bool = False) -> dict | None:
    """(Re)compute the sidecar of a session. Manual choices and confirmations already in the
    sidecar are kept; everything else is decided again from the current banks."""
    pdir = Path(pdir)
    data = data if data is not None else load_pickle(pdir, sid)
    if not data or not data.get("windows"):
        return None
    old = load_sidecar(pdir, sid) or {}
    if labels is None:
        labels = window_labels(pdir, sid, data, old)
    if labels is None:
        return None
    key = session_key(pdir, sid)
    vectors = np.stack([w.vector for w in data["windows"]]).astype(np.float32)
    durs = np.array([w.t_end - w.t_start for w in data["windows"]], dtype=np.float32)
    gal = VB.Gallery(banks, exclude_session=key)      # a meeting never votes for itself
    cs = VB.cluster_scores(vectors, durs, labels, gal)

    ext_ev, ext_info = teams_evidence(pdir, sid, data, labels) if use_external else ({}, {})
    if not ext_info.get("files"):
        ext_info = old.get("external") or {}
    ev = merge_evidence(ext_ev, notes_evidence(pdir, data, labels), speech_evidence(old.get("name_evidence")))
    _, binfo0 = beautify_window_names(pdir, sid, data)
    pool = [p["name"] for b in banks for p in b.people.values() if p["kind"] == "named"] + binfo0.get("speakers", [])
    _canonical_names(ev, pool)
    _resolve_names(ev, banks)

    fixed, forbidden = {}, {}
    old_cl = old.get("clusters") or {}
    for c, e in old_cl.items():
        if e.get("manual") and e.get("person"):
            fixed[c] = e["person"]
        forbidden[c] = set(e.get("rejected") or [])
    for b in banks:
        for c in cs:
            forbidden.setdefault(c, set()).update(b.is_not(key, c))
    res = VB.assign(cs, gal, ev, forbidden, fixed)
    # The Beautify document read the bank's names (it got them in its prompt): it only speaks
    # for clusters the voice and the meeting tools didn't settle, or it would confirm the bank's
    # own mistakes back to it
    bev, binfo = beautify_evidence(pdir, sid, data, labels)
    bev = {c: x for c, x in bev.items() if c in res and not res[c].get("merged_into")
           and (res[c]["level"] not in ("sure", "manual") or res[c].get("kind") == "anonymous")}
    if bev:
        _canonical_names(bev, pool)
        _resolve_names(bev, banks)
        before = {c: res[c]["level"] for c in bev}
        ev = merge_evidence(ev, bev)
        res = VB.assign(cs, gal, ev, forbidden, fixed)
        for c in bev:
            e = res[c]
            if e["level"] == "sure" and before[c] != "sure" and not _corroborated(e, trust_beautify):
                e["level"] = "maybe"        # the LLM's guess alone never makes a sure name
    for c, e in res.items():
        o = old_cl.get(c) or {}
        e["confirmed"] = bool(o.get("confirmed") and o.get("person") == e.get("person"))
        if o.get("manual"):
            e["manual"] = True
        if o.get("rejected"):
            e["rejected"] = o["rejected"]
        if o.get("unknown"):          # the user said "don't know": keep it unnamed
            e.update(person=None, level="unknown", unknown=True)
            e.pop("name", None)
            e.pop("merged_into", None)
        if o.get("voice"):
            e["voice"] = o["voice"]
        # Names from the evidence that the banks don't know yet: offered as new people
        new, kinds = {}, {}
        for x in e["evidence"]:
            if not x.get("person"):
                k = x["name"]
                new[k] = max(new.get(k, 0), x["strength"])
                kinds.setdefault(k, set()).add(x["kind"])
        e["suggest_new"] = [{"name": n, "strength": round(s, 2), "kinds": sorted(kinds[n])}
                            for n, s in sorted(new.items(), key=lambda kv: -kv[1])]
    side = {
        "version": 1, "session": key,
        "bank_revs": {b.kind: b.meta.get("rev") for b in banks},
        "params": params or old.get("params") or {},
        "window_labels": [int(x) for x in labels],
        "clusters": res,
        "line_overrides": old.get("line_overrides") or [],
        "name_evidence": old.get("name_evidence") or [],
        "external": ext_info,
        "beautify": binfo0,
        "learned": old.get("learned") or {},
    }
    save_sidecar(pdir, sid, side)
    return side


# ── learning ──────────────────────────────────────────────────────────────

def _clean_windows(data: dict, labels: list[int], cluster: str) -> tuple[np.ndarray, list[dict]]:
    """A cluster's windows worth learning from: long enough, close to the cluster's centre
    (the far 20% are mixed speech and turn changes)."""
    idx = [i for i, l in enumerate(labels) if str(l) == str(cluster)
           and data["windows"][i].t_end - data["windows"][i].t_start >= VB.MIN_SAMPLE_SEC]
    if not idx:
        return np.zeros((0, VB.DIM), np.float32), []
    vec = VB._norm(np.stack([data["windows"][i].vector for i in idx]))
    if len(idx) >= 5:
        centre = VB._norm(vec.mean(axis=0))
        sim = vec @ centre
        keep = sim >= np.quantile(sim, 0.2)
        vec, idx = vec[keep], [i for i, k in zip(idx, keep) if k]
    metas = [{"t0": data["windows"][i].t_start, "t1": data["windows"][i].t_end,
              "channel": data.get("channel", "")} for i in idx]
    return vec, metas


ANON_PER_SESSION = 6


def _anonymous_groups(data: dict, labels: list[int], clusters: dict) -> list[list[str]]:
    """Unnamed clusters (5 s+) grouped by voice; groups with ANON_MIN_SEC+ of speech, biggest first."""
    cand = [c for c, e in clusters.items() if not e.get("person") and not e.get("merged_into")
            and not e.get("unknown") and e.get("speech", 0) >= 5]
    if not cand:
        return []
    cents, speech = [], []
    for c in cand:
        vec, _ = _clean_windows(data, labels, c)
        if not len(vec):
            idx = [i for i, l in enumerate(labels) if str(l) == c]
            vec = VB._norm(np.stack([data["windows"][i].vector for i in idx]))
        cents.append(VB._norm(vec.mean(axis=0)))
        speech.append(clusters[c].get("speech", 0))
    if len(cand) == 1:
        groups = [[0]]
    else:
        from sklearn.cluster import AgglomerativeClustering
        lab = AgglomerativeClustering(n_clusters=None, distance_threshold=0.55, metric="cosine",
                                      linkage="average").fit_predict(np.stack(cents))
        groups = [list(np.flatnonzero(lab == k)) for k in np.unique(lab)]
    groups = [g for g in groups if sum(speech[i] for i in g) >= VB.ANON_MIN_SEC]
    groups.sort(key=lambda g: -sum(speech[i] for i in g))
    return [[cand[i] for i in g] for g in groups[:ANON_PER_SESSION]]


def _cid(side: dict, e: dict) -> str:
    return next(k for k, v in side["clusters"].items() if v is e)


def _bank_with(banks: list[VB.VoiceBank], pid: str) -> VB.VoiceBank | None:
    for b in banks:
        if b.resolve(pid) in b.people:
            return b
    return None


def learn(pdir: Path, sid: str, banks: list[VB.VoiceBank], data: dict | None = None,
          side: dict | None = None, auto: bool = True, trust_beautify: bool = False) -> dict:
    """Put this meeting's named voices into the banks (idempotent: the meeting's earlier samples
    are replaced). banks[0] is the project bank: new people go there.
    Sure-by-voice clusters learn with a low weight, confirmed/manual ones fully; clusters named
    by an external transcript create the person when the banks don't know the name; unknown
    voices with enough speech become anonymous "Voice A7" people.
    Returns {"added": samples, "people": new people}."""
    pdir = Path(pdir)
    data = data if data is not None else load_pickle(pdir, sid)
    side = side if side is not None else load_sidecar(pdir, sid)
    if not data or not side:
        return {"added": 0, "people": 0}
    labels = side["window_labels"]
    key = session_key(pdir, sid)
    project = banks[0]
    added = created = 0
    clip_dir = session_dir(pdir, sid) / "voice_clips"
    plan = []   # (bank kind, person id, source, cluster)
    with contextlib.ExitStack() as stack:
        for b in banks:
            stack.enter_context(b._lock())
            b.load()
        # A name from the external transcript on several clusters (two people on one account, or
        # cue boundaries): the cluster that spoke most under it owns it; others only if they sound
        # the same
        claims: dict[str, list] = {}
        for c, e in side["clusters"].items():
            for x in e.get("evidence", []):
                if x["strength"] >= 0.9:
                    claims.setdefault(x["name"], []).append((x.get("seconds") or 0, c))
        cent = {}

        def centroid(c):
            if c not in cent:
                v, _ = _clean_windows(data, labels, c)
                if not len(v):
                    v = VB._norm(np.stack([data["windows"][i].vector for i, l in enumerate(labels) if str(l) == c]))
                cent[c] = VB._norm(v.mean(axis=0))
            return cent[c]

        def owns(name, c):
            owner = max(claims.get(name, [(0, c)]))[1]
            return owner == c or float(centroid(owner) @ centroid(c)) >= SPLIT_MAX_SIM

        for e in side["clusters"].values():
            e["evidence"] = [x for x in e.get("evidence", []) if x["strength"] < 0.9 or owns(x["name"], _cid(side, e))]

        def learnable(e):
            """Evidence strong enough to name a voice without asking: a meeting account (Teams),
            a Who said it note, or Beautify backed by an independent signal (or trusted)."""
            ok = _corroborated(e, trust_beautify)
            return [x for x in e.get("evidence", []) if x["strength"] >= 0.9
                    or (x["kind"] == "beautify" and x["strength"] >= 0.75 and ok)]

        # Decide who each cluster is, creating people where the evidence says so
        for c, e in side["clusters"].items():
            pid, src = e.get("person"), None
            if e.get("unknown"):
                continue
            # An unnamed voice that Beautify names the same in two different meetings: named
            if pid and e.get("kind") == "anonymous" and auto:
                b0 = _bank_with(banks, pid)
                if b0 is not None:
                    pa = b0.people[b0.resolve(pid)]
                    for x in e.get("evidence", []):
                        if x["kind"] == "beautify" and x["strength"] >= 0.75:
                            seen = pa.setdefault("hints", {}).setdefault(x["name"], [])
                            if key not in seen:
                                seen.append(key)
                            if len(seen) >= 2:
                                x["strength"] = 0.9
                                x["detail"] += f"; the same name in {len(seen)} meetings"
            # A voice heard before without a name, now named by the external transcript
            strong_named = learnable(e)
            if pid and e.get("kind") == "anonymous" and strong_named and auto and not e.get("merged_into"):
                name = strong_named[0]["name"]
                b = _bank_with(banks, pid)
                other = next((x.find_by_name(name) for x in banks if x.find_by_name(name)), None)
                if b is not None:
                    if other and other["id"] in b.people:
                        b.merge_people(other["id"], pid)
                        pid = other["id"]
                    elif not other:
                        b.rename(pid, name)
                    else:
                        pid = None
                if pid:
                    p = (b or project).people[(b or project).resolve(pid)]
                    e.update(person=p["id"], name=p["name"], kind="named", level="sure")
                    for x in e["evidence"]:
                        if x["name"] == name:
                            x["person"] = p["id"]
            if pid and (e.get("manual") or e.get("confirmed")):
                src = "manual"
            elif pid and e.get("level") == "sure" and auto:
                strong = [x for x in learnable(e) if x.get("person") == pid]
                src = strong[0]["kind"] if strong else ("anonymous" if e.get("kind") == "anonymous" else "auto")
            elif not pid and auto:
                strong = [x for x in learnable(e) if not x.get("person")]
                if strong and not e.get("merged_into"):
                    p = project.find_by_name(strong[0]["name"])
                    if not p:
                        p = project.add_person(strong[0]["name"])
                        created += 1
                    e.update(person=p["id"], name=p["name"], kind="named", bank=project.kind, level="sure")
                    for x in e["evidence"]:
                        if x["name"] == strong[0]["name"]:
                            x["person"] = p["id"]
                    e["suggest_new"] = [s for s in e.get("suggest_new", []) if s["name"] != p["name"]]
                    pid, src = p["id"], strong[0]["kind"]
            if pid and src:
                plan.append((pid, src, c))
        # Unknown voices: the pieces of one voice (diarization over-splits) are grouped first;
        # a group with enough speech becomes one anonymous person (at most ANON_PER_SESSION)
        if auto:
            for group in _anonymous_groups(data, labels, side["clusters"]):
                p = project.add_person(kind="anonymous")
                created += 1
                for c in group:
                    side["clusters"][c].update(voice=p["id"], voice_name=p["name"])
                    plan.append((p["id"], "anonymous", c))
                    for x in side["clusters"][c].get("evidence", []):     # Beautify's name, for the next meeting
                        if x["kind"] == "beautify" and x["strength"] >= 0.75:
                            p.setdefault("hints", {}).setdefault(x["name"], [key])
        # Replace this meeting's samples
        for b in banks:
            b.forget(session=key)
        learned = {}
        for pid, src, c in plan:
            b = _bank_with(banks, pid) or project
            vec, metas = _clean_windows(data, labels, c)
            n = b.add_samples(pid, vec, metas, source=src, session=key, cluster=c) if len(vec) else 0
            learned[c] = {"person": b.resolve(pid), "samples": n, "source": src, "bank": b.kind}
            added += n
            clips = sorted(clip_dir.glob(f"{c}_*.wav")) if clip_dir.is_dir() else []
            if clips and src != "anonymous":
                b.add_clip(pid, clips[0], session=key)
        # Anonymous people left without samples (their cluster got a name) disappear
        for b in banks:
            for pid in [p for p, x in b.people.items() if x["kind"] == "anonymous" and not b.person_rows(p)]:
                del b.people[pid]
        for b in banks:
            b.log("learn", session=key, samples=sum(v["samples"] for v in learned.values() if v["bank"] == b.kind))
        for b in banks:
            if b is project or b.exists or any(v["bank"] == b.kind for v in learned.values()):
                b.save()
    side["learned"] = learned
    side["bank_revs"] = {b.kind: b.meta.get("rev") for b in banks}
    save_sidecar(pdir, sid, side)
    return {"added": added, "people": created}


# ── changes from the UI ───────────────────────────────────────────────────

def apply_op(pdir: Path, sid: str, banks: list[VB.VoiceBank], op: dict, trust_beautify: bool = False) -> dict:
    """A user's decision on the session's speakers, then re-identify and learn.
    ops: assign {cluster, person} | new_person {cluster, name, bank} | confirm {cluster} |
         confirm_all | reject {cluster} (not this person) | unknown {cluster} ("don't know") |
         merge_clusters {cluster, into} | line_override {time, person|null} | me {cluster}"""
    pdir = Path(pdir)
    side = load_sidecar(pdir, sid)
    if not side or not side.get("clusters"):
        side = identify(pdir, sid, banks)
        if side is None:
            raise VB.BankError("This session has no speaker data (diarization was off)")
    cl = side["clusters"]
    kind = op.get("op")
    c = str(op.get("cluster", ""))
    key = session_key(pdir, sid)
    if kind not in ("confirm_all", "line_override") and c not in cl:
        raise VB.BankError(f"No speaker {c} in this session")

    def set_person(cluster: str, pid: str):
        e = cl[cluster]
        old = e.get("person")
        same = old == pid or any(b.resolve(old or "") == pid for b in banks)
        if old and not same and not e.get("merged_into"):
            e.setdefault("rejected", [])
            if old not in e["rejected"]:
                e["rejected"].append(old)
            for b in banks:
                if b.resolve(old) in b.people:
                    with b.edit():
                        b.add_constraint(rel="is_not", session=key, cluster=cluster, person=b.resolve(old))
        e.update(person=pid, manual=True, confirmed=True, level="manual")
        e.pop("unknown", None)
        e.pop("merged_into", None)
        if pid in (e.get("rejected") or []):
            e["rejected"].remove(pid)

    if kind == "assign":
        pid = op.get("person")
        if not any(b.resolve(pid) in b.people for b in banks):
            raise VB.BankError("No such person in the voice banks")
        set_person(c, pid)
    elif kind in ("new_person", "me"):
        target = banks[1] if (op.get("bank") == "personal" or kind == "me") and len(banks) > 1 else banks[0]
        name = " ".join((op.get("name") or "").split())
        # The cluster sounds like an anonymous voice heard before: naming it names that voice,
        # so every earlier meeting where it spoke gets the name too
        anon_id = cl[c].get("person") if cl[c].get("kind") == "anonymous" else cl[c].get("voice")
        anon_bank = next((b for b in banks if anon_id and b.resolve(anon_id) in b.people
                          and b.people[b.resolve(anon_id)]["kind"] == "anonymous"), None)
        existing = next((b.find_by_name(name) for b in banks if name and b.find_by_name(name)), None)
        if anon_bank is not None and anon_bank is target:
            with target.edit():
                if existing and existing["id"] in target.people:
                    target.merge_people(existing["id"], anon_id)
                    p = target.people[existing["id"]]
                else:
                    target.rename(anon_id, name or "Me")
                    p = target.people[target.resolve(anon_id)]
                if kind == "me":
                    target.set_me(p["id"])
        else:
            with target.edit():
                p = existing if existing and existing["id"] in target.people else None
                if not p:
                    p = target.add_person(name or "Me")
                if kind == "me":
                    target.set_me(p["id"])
            if anon_bank is not None:
                with anon_bank.edit():       # the voice moves to the person's bank
                    rows = anon_bank.person_rows(anon_id)
                    vec, metas = anon_bank.vectors[rows], [anon_bank.samples[i] for i in rows]
                    anon_bank.delete_person(anon_id)
                with target.edit():
                    target.vectors = np.concatenate([target.vectors, vec]) if len(target.vectors) else vec
                    target.samples += [dict(m, person=p["id"]) for m in metas]
                    target.meta["same_as"][anon_id] = p["id"]
        for b in banks:
            b.load()
        set_person(c, p["id"])
    elif kind == "confirm":
        if not cl[c].get("person"):
            raise VB.BankError("Nothing to confirm: this speaker has no name yet")
        cl[c].update(confirmed=True, manual=True)
    elif kind == "confirm_all":
        for cc, e in cl.items():
            if e.get("merged_into") or e.get("unknown"):
                continue
            if e.get("person") and e.get("level") in ("sure", "maybe") and e.get("kind") != "anonymous":
                e.update(confirmed=True, manual=True)
                continue
            # A name only the evidence knows (Beautify, Teams, a note): accepting it adds the person;
            # an unnamed voice matched to the cluster takes the name (and its other meetings with it)
            sug = [x for x in e.get("suggest_new") or [] if set(x.get("kinds") or []) & {"beautify", "teams", "notes"}
                   and x["strength"] >= 0.5]
            if not sug:
                continue
            name = sug[0]["name"]
            existing = next((b.find_by_name(name) for b in banks if b.find_by_name(name)), None)
            anon = e.get("person") if e.get("kind") == "anonymous" else None
            target = banks[0]
            with target.edit():
                if existing:
                    pid = existing["id"]
                    if anon and target.resolve(anon) in target.people:
                        target.merge_people(pid, anon)
                elif anon and target.resolve(anon) in target.people:
                    target.rename(anon, name)
                    pid = target.resolve(anon)
                else:
                    pid = target.add_person(name)["id"]
            for b in banks:
                b.load()
            set_person(cc, pid)
    elif kind == "reject":
        e = cl[c]
        pid = e.get("person")
        if pid:
            e.setdefault("rejected", []).append(pid)
            for b in banks:
                if b.resolve(pid) in b.people:
                    with b.edit():
                        b.add_constraint(rel="is_not", session=key, cluster=c, person=b.resolve(pid))
        e.update(person=None, manual=False, confirmed=False, level="unknown")
    elif kind == "unknown":
        cl[c].update(person=None, manual=False, confirmed=False, level="unknown", unknown=True)
    elif kind == "merge_clusters":
        into = str(op.get("into", ""))
        if into not in cl or into == c:
            raise VB.BankError("Pick another speaker to merge with")
        if cl[into].get("person"):
            set_person(c, cl[into]["person"])
        cl[c]["merged_into"] = into
    elif kind == "line_override":
        t = str(op.get("time", ""))
        if not re.fullmatch(r"\d{2}:\d{2}:\d{2}", t):
            raise VB.BankError("Bad time")
        side["line_overrides"] = [o for o in side.get("line_overrides", []) if o["time"] != t]
        if op.get("person"):
            side["line_overrides"].append({"time": t, "person": op["person"]})
    else:
        raise VB.BankError(f"Unknown operation: {kind}")
    save_sidecar(pdir, sid, side)
    side = identify(pdir, sid, banks, trust_beautify=trust_beautify) or side
    # Clusters merged by hand stay merged
    for b_c, e in cl.items():
        if e.get("merged_into") and b_c in side["clusters"] and e.get("manual"):
            side["clusters"][b_c]["merged_into"] = e["merged_into"]
    save_sidecar(pdir, sid, side)
    learn(pdir, sid, banks, side=side, trust_beautify=trust_beautify)
    return load_sidecar(pdir, sid)


# ── for display ───────────────────────────────────────────────────────────

def names_for(side: dict | None, banks: list[VB.VoiceBank] | None = None) -> dict:
    """Cluster number → {"name", "level", "person", "guess"} for showing the transcript.
    Names of sure/manual clusters replace "Speaker N"; "maybe" ones are guesses."""
    if not side:
        return {}
    people = {}
    for b in banks or []:
        for pid, p in b.people.items():
            people[pid] = p
        for a, t in b.meta.get("same_as", {}).items():
            if t in b.people:
                people[a] = b.people[t]
    out = {}
    cl = side.get("clusters") or {}
    for c, e in cl.items():
        src = cl.get(e.get("merged_into")) if e.get("merged_into") and not e.get("person") else e
        src = src or e
        pid = src.get("person") or e.get("person")
        p = people.get(pid) if pid else None
        name = p["name"] if p else src.get("name")
        level = "manual" if src.get("manual") or src.get("confirmed") else src.get("level", "unknown")
        if not pid or (p and p["kind"] == "anonymous"):
            out[int(c)] = {"name": None, "level": "unknown", "person": None, "guess": None,
                           "merged_into": e.get("merged_into"), "voice": (p or {}).get("name") or e.get("voice_name")}
        elif level in LEVELS_SHOWN:
            out[int(c)] = {"name": name, "level": level, "person": pid, "guess": None, "merged_into": e.get("merged_into")}
        else:
            out[int(c)] = {"name": None, "level": "maybe", "person": pid, "guess": name, "merged_into": e.get("merged_into")}
    return out


def overrides_for(side: dict | None, banks: list[VB.VoiceBank] | None = None) -> dict:
    if not side:
        return {}
    out = {}
    for o in side.get("line_overrides") or []:
        name = None
        for b in banks or []:
            p = b.person(o["person"])
            if p:
                name = p["name"]
                break
        if name:
            out[o["time"]] = name
    return out


def beautify_block(side: dict | None, banks: list[VB.VoiceBank]) -> str:
    """Lines for the Beautify prompt: who the speaker numbers are by voice."""
    names = names_for(side, banks)
    lines = []
    for c in sorted(names):
        n = names[c]
        if n["name"]:
            how = "confirmed by the user" if n["level"] == "manual" else "voice match, sure"
            lines.append(f"  - Speaker {c} = {n['name']} ({how})")
        elif n["guess"]:
            lines.append(f"  - Speaker {c} = probably {n['guess']} (voice match, not sure)")
        if n.get("merged_into"):
            lines[-1:] = [lines[-1] + f"; same person as Speaker {n['merged_into']}"] if lines else []
    return "\n".join(lines)


# ── clips (written by the recorder at the end of a session) ──────────────

def write_wav(path: Path, audio: np.ndarray):
    """16 kHz mono WAV from float audio (-1..1) or int16 samples."""
    audio = np.asarray(audio)
    pcm = audio.astype("<i2") if audio.dtype == np.int16 else (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def make_clips(pdir: Path, sid: str, spool_path: Path, spool: list, data: dict, labels: list[int],
               per_cluster: int = 2):
    """Cut up to `per_cluster` clips of ~8 s per cluster from the phrase spool (int16 audio of
    phrases of 1.5 s+, see main.py), then remove the spool."""
    out = session_dir(pdir, sid) / "voice_clips"
    try:
        if not spool or not Path(spool_path).exists():
            return
        raw = np.fromfile(spool_path, dtype="<i2")
        lab_at = {}
        for w, l in zip(data["windows"], labels):
            lab_at[round(w.t_start, 2)] = str(l)
        by: dict[str, list] = {}
        for t0, t1, off, n in spool:
            c = lab_at.get(round(t0, 2))
            if c is not None:
                by.setdefault(c, []).append((t0, off, n))
        out.mkdir(parents=True, exist_ok=True)
        for c, items in by.items():
            items.sort()
            made, cur, cur_len = 0, [], 0
            for t0, off, n in items:
                cur.append(raw[off:off + n])
                cur_len += n
                if cur_len >= CLIP_SEC * SAMPLE_RATE:
                    write_wav(out / f"{c}_{made + 1}.wav", np.concatenate(cur)[:int(CLIP_SEC * SAMPLE_RATE)])
                    made, cur, cur_len = made + 1, [], 0
                    if made >= per_cluster:
                        break
            if made == 0 and cur_len >= 2 * SAMPLE_RATE:
                write_wav(out / f"{c}_1.wav", np.concatenate(cur))
    finally:
        Path(spool_path).unlink(missing_ok=True)


# ── names heard in the speech (LLM) ──────────────────────────────────────

def name_evidence_prompt(transcript: str, known: list[str]) -> list[dict]:
    sys_msg = (
        "You read a meeting transcript whose lines are labelled [Speaker N] by automatic diarization. "
        "Find every place where a person's NAME tells who a speaker is:\n"
        "- self_intro: the speaker introduces themself (\"I'm Anna\", \"это Олег\") → that line's speaker;\n"
        "- addressed: someone is addressed by name and answers (\"Anna, what do you think?\" then Speaker 3 "
        "replies) → the speaker who replies;\n"
        "- mentioned: a person is talked about in the third person (only list it if it tells who is NOT speaking).\n"
        "Return JSON only: {\"items\": [{\"time\": \"HH:MM:SS\", \"speaker\": N, \"name\": \"...\", "
        "\"kind\": \"self_intro|addressed|mentioned\", \"quote\": \"short quote\"}]}. "
        "Use the full name when the transcript or the known names give it. No guesses without a name in the text.")
    user = (f"Known people: {', '.join(known) if known else '(none yet)'}\n\nTranscript:\n{transcript}")
    return [{"role": "system", "content": sys_msg}, {"role": "user", "content": user}]


def parse_name_evidence(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0)).get("items", [])
    except json.JSONDecodeError:
        return []
    out = []
    for it in items:
        try:
            out.append({"time": str(it.get("time", "")), "speaker": int(it.get("speaker")),
                        "name": " ".join(str(it.get("name", "")).split()), "kind": str(it.get("kind", "")),
                        "quote": str(it.get("quote", ""))[:200]})
        except (TypeError, ValueError):
            continue
    return [x for x in out if x["name"]]


# ── banks for a transcript folder ────────────────────────────────────────

def project_bank_dir(ushi_dir: Path) -> Path:
    return Path(ushi_dir) / "voices"


def open_banks(project_dir: Path | str, personal_dir: Path | str | None = None) -> list[VB.VoiceBank]:
    banks = [VB.VoiceBank(project_dir, kind="project")]
    if personal_dir:
        banks.append(VB.VoiceBank(personal_dir, kind="personal"))
    return banks


def console_table(side: dict, banks: list[VB.VoiceBank]) -> str:
    names = names_for(side, banks)
    rows = []
    for c in sorted(names):
        n, e = names[c], side["clusters"][str(c)]
        who = n["name"] or (f"{n['guess']}?" if n["guess"] else (f"({n['voice']})" if n.get("voice") else "-"))
        extra = f" → same as Speaker {n['merged_into']}" if n.get("merged_into") else ""
        sc = f"{e['score']:.2f}" if e.get("score") is not None else "  - "
        rows.append(f"  Speaker {c:<3} {who:<28} {n['level']:<8} score {sc}  {e['speech']:>6.0f} s{extra}")
    return "\n".join(rows)


# ── the banks of a transcript / a project folder (server side) ───────────

def banks_for_folder(folder: dict) -> list[VB.VoiceBank]:
    import sessions as S
    return open_banks(project_bank_dir(S.ushi_dir(folder)), VB.personal_bank_dir())


def banks_for(project: str) -> list[VB.VoiceBank]:
    """The project bank of the folder the transcript lives in, and the personal bank."""
    import sessions as S
    return banks_for_folder(S.folder_of(project))


def apply_names(entries: list[dict], side: dict | None, banks: list[VB.VoiceBank]) -> dict:
    """Show the names in a session's entries: "Speaker N" lines of sure/confirmed clusters get the
    person's name (speaker_n keeps the number); "maybe" ones get speaker_guess. Returns the map."""
    names = names_for(side, banks)
    over = overrides_for(side, banks)
    for e in entries:
        if e.get("kind") != "speech":
            continue
        n = e.get("speaker")
        if isinstance(n, int) and n in names:
            e["speaker_n"] = n
            m = names[n]
            if m["name"]:
                e["speaker"] = m["name"]
            elif m["guess"]:
                e["speaker_guess"] = m["guess"]
        if e.get("time") in over and (isinstance(n, int) or "speaker_n" in e):
            e.setdefault("speaker_n", n)
            e["speaker"] = over[e["time"]]
            e["speaker_override"] = True
    return names


# ── what a voice said, and listening to it without a stored clip ─────────

def session_media(pdir: Path, sid: str) -> tuple[Path, float] | None:
    """The recording a session was made from, and where the session's 0 s is in it: the source
    file of a file/video session (its events), or the session's saved audio (--save-audio)."""
    pdir = Path(pdir)
    ev = session_dir(pdir, sid) / "events.jsonl"
    if ev.exists():
        with open(ev, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"type": "session"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                src = str(e.get("source") or "")
                if src.startswith("file:") and Path(src[5:]).exists():
                    return Path(src[5:]), float(e.get("range_start") or 0)
                break
    for ext in (".wav", ".mp3"):
        p = pdir / f"recording_{sid}{ext}"
        if p.exists():
            return p, 0.0
    return None


def _best_span(spans: list[tuple[float, float]], max_sec: float = CLIP_SEC) -> tuple[float, float] | None:
    """The longest run of a voice's phrases (gaps under 1.5 s), at most max_sec."""
    if not spans:
        return None
    spans = sorted(spans)
    runs, (a, b) = [], spans[0]
    for s, e in spans[1:]:
        if s - b <= 1.5:
            b = max(b, e)
        else:
            runs.append((a, b))
            a, b = s, e
    runs.append((a, b))
    a, b = max(runs, key=lambda r: r[1] - r[0])
    return a, min(b, a + max_sec)


def cut_clip(media: Path, offset: float, span: tuple[float, float], out: Path) -> bool:
    import subprocess
    a, b = span
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{offset + a:.2f}", "-t", f"{b - a:.2f}",
                            "-i", str(media), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), str(out)],
                           capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and out.exists() and out.stat().st_size > 1000


def person_sessions(bank: VB.VoiceBank, pid: str) -> dict[str, list[tuple[float, float]]]:
    """Session key → the (t0, t1) of the person's samples there, most speech first."""
    out: dict[str, list] = {}
    for i in bank.person_rows(pid):
        s = bank.samples[i]
        if s["session"] and s.get("t1"):
            out.setdefault(s["session"], []).append((s["t0"], s["t1"]))
    return dict(sorted(out.items(), key=lambda kv: -sum(b - a for a, b in kv[1])))


def make_person_clip(bank: VB.VoiceBank, pid: str, find_pdir) -> Path | None:
    """A clip for a person who has none, cut from the original recording of a meeting they spoke
    in (when it still exists). find_pdir(session key) → the transcript folder or None."""
    import tempfile
    for key, spans in person_sessions(bank, pid).items():
        pdir = find_pdir(key)
        if not pdir:
            continue
        sid = key.rsplit("/", 1)[-1]
        media = session_media(pdir, sid)
        span = _best_span(spans)
        if not media or not span or span[1] - span[0] < 1.5:
            continue
        tmp = Path(tempfile.mkdtemp()) / "clip.wav"
        if cut_clip(media[0], media[1], span, tmp):
            with bank.edit():
                saved = bank.add_clip(pid, tmp, session=key)
            tmp.unlink(missing_ok=True)
            return saved or (bank.clips(pid)[0] if bank.clips(pid) else None)
    return None


def can_listen(bank: VB.VoiceBank, pid: str, find_pdir) -> bool:
    if bank.clips(pid):
        return True
    for key in person_sessions(bank, pid):
        pdir = find_pdir(key)
        if pdir and session_media(pdir, key.rsplit("/", 1)[-1]):
            return True
    return False


LINE_AT = re.compile(r"^\[(\d{2}):(\d{2}):(\d{2})\] (?:\[[^\]]+\] )?(.*)$")


def person_examples(bank: VB.VoiceBank, pid: str, find_pdir, meetings: int = 3, per_meeting: int = 4) -> list[dict]:
    """What the voice said: transcript lines at the times of its samples, a few per meeting."""
    out = []
    for key, spans in list(person_sessions(bank, pid).items())[:meetings]:
        pdir = find_pdir(key)
        sid = key.rsplit("/", 1)[-1]
        tf = transcript_file(pdir, sid) if pdir else None
        if not tf or not tf.exists():
            continue
        try:
            data = load_pickle(pdir, sid)
            st = data["start_time"]
            t0 = st.hour * 3600 + st.minute * 60 + st.second
        except Exception:
            continue
        lines = []
        for raw in tf.read_text(encoding="utf-8", errors="replace").splitlines():
            m = LINE_AT.match(raw)
            if m and not m.group(4).startswith(("[screenshot:", "[selection:")):
                lines.append(((_secs(m.group(1), m.group(2), m.group(3)) - t0) % 86400, raw[1:9], m.group(4)))
        if not lines:
            continue
        starts = [l[0] for l in lines]
        hits: dict[int, float] = {}
        for a, b in spans:
            i = int(np.searchsorted(starts, (a + b) / 2, side="right")) - 1
            if i >= 0:
                hits[i] = hits.get(i, 0) + (b - a)
        best = sorted(hits, key=lambda i: (-hits[i], -len(lines[i][2])))[:per_meeting]
        for i in sorted(best):
            text = lines[i][2].strip()
            out.append({"meeting": key.rsplit("/", 1)[0], "sid": sid, "time": lines[i][1],
                        "text": text if len(text) <= 220 else text[:217] + "…"})
    return out


def pdir_finder():
    """Session key ("<transcript>/<sid>") → its transcript folder, across all project folders."""
    import sessions as S
    roots = [S.transcripts_root(f) for f in S.load_folders()]

    def find(key: str) -> Path | None:
        name = key.rsplit("/", 1)[0]
        for r in roots:
            if (r / name).is_dir():
                return r / name
        return None
    return find


def is_silent(wav: Path) -> bool:
    try:
        with wave.open(str(wav)) as w:
            a = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        return not len(a) or int(np.abs(a).max()) < 50
    except (OSError, wave.Error, EOFError):
        return True


def repair_clips(bank: VB.VoiceBank, find_pdir) -> dict:
    """Silent clips (written by a bug before 2026-12-01 23:00) are removed and, where a meeting's
    original recording exists, cut again from it."""
    removed = remade = 0
    for pid in list(bank.people):
        bad = [c for c in bank.clips(pid) if is_silent(c)]
        for c in bad:
            c.unlink()
            removed += 1
        if bad and make_person_clip(bank, pid, find_pdir):
            remade += 1
    return {"removed": removed, "remade": remade}
