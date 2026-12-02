"""Voice bank: the people a project (or the user) has heard, and samples of their voices.

A bank is a folder:
  bank.json      people, constraints, calibration, revision
  samples.npy    float16 (N, 192) speaker embeddings (ECAPA), one row per sample
  samples.jsonl  one JSON line per row: who, from which session, how the label was obtained
  clips/<person>/<id>.wav   a few short recordings per person (listen in the UI, re-embed later)
  events.jsonl   every change, for audit and undo

The model is the samples themselves: prototypes and scores are computed from them, so
learning is appending rows, undo is deleting rows, and merging two banks is a union.
Pure numpy (+ scipy for the assignment), no torch: the server imports it.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np

FORMAT = 1
EMBEDDER = "speechbrain/spkrec-ecapa-voxceleb"
DIM = 192

MIN_SAMPLE_SEC = 1.5        # shorter windows are padded with silence: too rough to learn from
MIN_SCORE_SEC = 1.0         # windows used to score a cluster against the bank
PER_SESSION_CAP = 40        # samples one meeting may add to one person
PER_PERSON_CAP = 400
MAX_AUTO_SHARE = 0.5        # automatic (unconfirmed) samples per person, at most
ANON_MIN_SEC = 20.0         # an unknown voice with this much speech is kept as "Voice A7"
CLIPS_PER_PERSON = 5
KNN = 5
MIN_CALIBRATION_TRIALS = 30

# Weights of the samples by how their label was obtained
WEIGHTS = {"manual": 1.0, "import": 1.0, "teams": 0.9, "notes": 0.8, "beautify": 0.6, "auto": 0.5, "anonymous": 0.5}

# Decision thresholds on the cluster score (duration-weighted mean of top-k cosine similarity).
# Calibrated per bank by evaluate(); these are the starting values for ECAPA-TDNN.
DEFAULT_CALIBRATION = {"sure": 0.55, "maybe": 0.42, "margin": 0.08, "live": 0.55, "trials": 0}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id(prefix: str = "p") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _atomic_write(path: Path, data: bytes):
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _norm(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    if v.ndim == 1:
        return v / (np.linalg.norm(v) + 1e-8)
    return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-8)


class BankError(ValueError):
    pass


class VoiceBank:
    """One bank on disk. Read with load(); change inside `with bank.edit():`, which takes a lock,
    re-reads the files (the recorder and the server may both write) and saves on exit."""

    def __init__(self, root: Path | str, kind: str = "project"):
        self.root = Path(root)
        self.kind = kind
        self.meta: dict = {}
        self.vectors = np.zeros((0, DIM), dtype=np.float32)
        self.samples: list[dict] = []
        self._loaded_rev = None
        self.load()

    # ── storage ───────────────────────────────────────────────────────────

    @property
    def exists(self) -> bool:
        return (self.root / "bank.json").exists()

    def _empty_meta(self) -> dict:
        return {"format": FORMAT, "bank_id": new_id("bank"), "kind": self.kind, "embedder": EMBEDDER,
                "dim": DIM, "rev": 0, "created": _now(), "updated": _now(), "people": {},
                "constraints": [], "same_as": {}, "calibration": dict(DEFAULT_CALIBRATION)}

    def load(self):
        path = self.root / "bank.json"
        if not path.exists():
            self.meta = self._empty_meta()
            self.vectors = np.zeros((0, DIM), dtype=np.float32)
            self.samples = []
            return self
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta.get("dim", DIM) != DIM or meta.get("embedder", EMBEDDER) != EMBEDDER:
            raise BankError(f"The voice bank at {self.root} was made with another speaker model "
                            f"({meta.get('embedder')}, {meta.get('dim')})")
        meta.setdefault("constraints", [])
        meta.setdefault("same_as", {})
        meta["calibration"] = {**DEFAULT_CALIBRATION, **(meta.get("calibration") or {})}
        self.meta = meta
        rows = []
        sp = self.root / "samples.jsonl"
        if sp.exists():
            rows = [json.loads(l) for l in sp.read_text(encoding="utf-8").splitlines() if l.strip()]
        vp = self.root / "samples.npy"
        vec = np.load(vp).astype(np.float32) if vp.exists() and rows else np.zeros((0, DIM), np.float32)
        if len(vec) != len(rows):     # a torn write: keep what is consistent
            n = min(len(vec), len(rows))
            vec, rows = vec[:n], rows[:n]
        self.vectors, self.samples = vec, rows
        self._loaded_rev = meta.get("rev")
        return self

    def save(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.meta["rev"] = int(self.meta.get("rev") or 0) + 1
        self.meta["updated"] = _now()
        buf = io.BytesIO()
        np.save(buf, self.vectors.astype(np.float16))
        _atomic_write(self.root / "samples.npy", buf.getvalue())
        _atomic_write(self.root / "samples.jsonl",
                      "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in self.samples).encode())
        _atomic_write(self.root / "bank.json", json.dumps(self.meta, ensure_ascii=False, indent=1).encode())
        self._loaded_rev = self.meta["rev"]

    @contextlib.contextmanager
    def _lock(self, timeout: float = 30.0):
        self.root.mkdir(parents=True, exist_ok=True)
        lock = self.root / ".lock"
        t0 = time.time()
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                break
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 120:     # a crashed writer
                        lock.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() - t0 > timeout:
                    raise BankError(f"The voice bank is busy ({lock})")
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    @contextlib.contextmanager
    def edit(self):
        with self._lock():
            self.load()
            yield self
            self.save()

    def log(self, op: str, **args):
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": _now(), "op": op, **args}, ensure_ascii=False) + "\n")

    def events(self, limit: int = 200) -> list[dict]:
        p = self.root / "events.jsonl"
        if not p.exists():
            return []
        lines = p.read_text(encoding="utf-8").splitlines()[-limit:]
        return [json.loads(l) for l in lines if l.strip()]

    # ── people ────────────────────────────────────────────────────────────

    @property
    def people(self) -> dict:
        return self.meta["people"]

    def person(self, pid: str) -> dict | None:
        pid = self.meta["same_as"].get(pid, pid)
        return self.people.get(pid)

    def resolve(self, pid: str) -> str:
        return self.meta["same_as"].get(pid, pid)

    def find_by_name(self, name: str) -> dict | None:
        key = " ".join(name.split()).casefold()
        if not key:
            return None
        for p in self.people.values():
            if p["kind"] == "named" and (p["name"].casefold() == key
                                         or key in (a.casefold() for a in p.get("aliases", []))):
                return p
        return None

    def add_person(self, name: str = "", kind: str = "named", pid: str | None = None, **extra) -> dict:
        name = " ".join((name or "").split())
        if kind == "named" and not name:
            raise BankError("A person needs a name")
        if kind == "anonymous" and not name:
            n = sum(1 for p in self.people.values() if p["kind"] == "anonymous") + 1
            used = {p["name"] for p in self.people.values()}
            while f"Voice A{n}" in used:
                n += 1
            name = f"Voice A{n}"
        p = {"id": pid or new_id(), "name": name, "aliases": [], "kind": kind, "org": "", "role": "",
             "me": False, "created": _now(), **extra}
        self.people[p["id"]] = p
        self.log("add_person", person=p["id"], name=name, kind=kind)
        return p

    def rename(self, pid: str, name: str, aliases: list[str] | None = None):
        p = self.person(pid)
        if not p:
            raise BankError("No such person")
        name = " ".join((name or "").split())
        if not name:
            raise BankError("A person needs a name")
        if p["name"] != name and p["kind"] == "named":
            p.setdefault("aliases", [])
            if p["name"] not in p["aliases"]:
                p["aliases"].append(p["name"])
        p["name"], p["kind"] = name, "named"
        if aliases is not None:
            p["aliases"] = [a for a in dict.fromkeys(" ".join(a.split()) for a in aliases) if a and a != name]
        self.log("rename", person=p["id"], name=name)

    def set_me(self, pid: str | None):
        for p in self.people.values():
            p["me"] = p["id"] == pid
        self.log("set_me", person=pid)

    def delete_person(self, pid: str):
        pid = self.resolve(pid)
        if pid not in self.people:
            raise BankError("No such person")
        self._drop([i for i, s in enumerate(self.samples) if s["person"] == pid])
        del self.people[pid]
        self.meta["constraints"] = [c for c in self.meta["constraints"] if pid not in (c.get("a"), c.get("b"), c.get("person"))]
        self.meta["same_as"] = {k: v for k, v in self.meta["same_as"].items() if v != pid}
        shutil.rmtree(self.root / "clips" / pid, ignore_errors=True)
        self.log("delete_person", person=pid)

    def merge_people(self, keep: str, other: str):
        """`other` becomes `keep`: samples move, its name becomes an alias."""
        keep, other = self.resolve(keep), self.resolve(other)
        if keep == other:
            return
        a, b = self.people.get(keep), self.people.get(other)
        if not a or not b:
            raise BankError("No such person")
        for s in self.samples:
            if s["person"] == other:
                s["person"] = keep
        if b["kind"] == "named":
            a.setdefault("aliases", [])
            for n in [b["name"], *b.get("aliases", [])]:
                if n != a["name"] and n not in a["aliases"]:
                    a["aliases"].append(n)
            if a["kind"] == "anonymous":
                a["name"], a["kind"] = b["name"], "named"
                a["aliases"] = [x for x in a["aliases"] if x != a["name"]]
        a["me"] = a.get("me") or b.get("me")
        src, dst = self.root / "clips" / other, self.root / "clips" / keep
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            for f in src.iterdir():
                shutil.move(str(f), str(dst / f.name))
            shutil.rmtree(src, ignore_errors=True)
        del self.people[other]
        self.meta["same_as"][other] = keep
        for k, v in list(self.meta["same_as"].items()):
            if v == other:
                self.meta["same_as"][k] = keep
        for c in self.meta["constraints"]:
            for k in ("a", "b", "person"):
                if c.get(k) == other:
                    c[k] = keep
        self._enforce_caps(keep)
        self.log("merge", keep=keep, other=other)

    def split_person(self, pid: str) -> str | None:
        """Split a person whose samples form two far-apart groups; the smaller group becomes a new
        anonymous voice. Returns its id (None when there is nothing to split)."""
        pid = self.resolve(pid)
        idx = [i for i, s in enumerate(self.samples) if s["person"] == pid]
        if len(idx) < 6:
            return None
        from sklearn.cluster import AgglomerativeClustering
        labels = AgglomerativeClustering(n_clusters=2, metric="cosine", linkage="average").fit_predict(self.vectors[idx])
        small = int(np.argmin(np.bincount(labels)))
        moved = [i for i, l in zip(idx, labels) if l == small]
        new = self.add_person(kind="anonymous")
        for i in moved:
            self.samples[i]["person"] = new["id"]
        self.log("split", person=pid, new=new["id"], moved=len(moved))
        return new["id"]

    # ── constraints ───────────────────────────────────────────────────────

    def add_constraint(self, **c):
        if c not in self.meta["constraints"]:
            self.meta["constraints"].append(c)

    def is_not(self, session: str, cluster: str) -> set[str]:
        return {self.resolve(c["person"]) for c in self.meta["constraints"]
                if c.get("rel") == "is_not" and c.get("session") == session and str(c.get("cluster")) == str(cluster)}

    def different(self) -> set[frozenset]:
        return {frozenset((self.resolve(c["a"]), self.resolve(c["b"])))
                for c in self.meta["constraints"] if c.get("rel") == "different"}

    # ── samples ───────────────────────────────────────────────────────────

    def _drop(self, rows: list[int]):
        if not rows:
            return
        keep = np.ones(len(self.samples), dtype=bool)
        keep[rows] = False
        self.vectors = self.vectors[keep]
        self.samples = [s for s, k in zip(self.samples, keep) if k]

    def person_rows(self, pid: str) -> list[int]:
        pid = self.resolve(pid)
        return [i for i, s in enumerate(self.samples) if s["person"] == pid]

    def add_samples(self, pid: str, vectors: np.ndarray, metas: list[dict], source: str,
                    session: str = "", cluster: str = "", origin: str = "") -> int:
        """Add samples of a person. Automatic samples must sound more like this person's confirmed
        samples than like anybody else's; per-session and per-person caps apply."""
        pid = self.resolve(pid)
        if pid not in self.people:
            raise BankError("No such person")
        vectors = _norm(np.asarray(vectors, dtype=np.float32).reshape(-1, DIM))
        if not len(vectors):
            return 0
        auto = source in ("auto", "anonymous", "beautify")
        if auto:
            ok = self._auto_acceptable(pid, vectors)
            vectors = vectors[ok]
            metas = [m for m, k in zip(metas, ok) if k]
            if not len(vectors):
                return 0
        sel = farthest_point(vectors, PER_SESSION_CAP)
        weight = WEIGHTS.get(source, 0.5)
        rows = []
        for i in sel:
            m = metas[i]
            rows.append({"id": new_id("s"), "person": pid, "session": session, "cluster": str(cluster),
                         "t0": round(float(m.get("t0", 0)), 2), "t1": round(float(m.get("t1", 0)), 2),
                         "dur": round(float(m.get("t1", 0)) - float(m.get("t0", 0)), 2),
                         "channel": m.get("channel", ""), "source": source, "weight": weight,
                         "auto": auto, "origin": origin, "added": _now()})
        self.vectors = np.concatenate([self.vectors, vectors[sel]]) if len(self.vectors) else vectors[sel].copy()
        self.samples += rows
        self._enforce_caps(pid)
        return len(rows)

    def _auto_acceptable(self, pid: str, vectors: np.ndarray) -> np.ndarray:
        mine = [i for i, s in enumerate(self.samples) if s["person"] == pid and not s["auto"]]
        if not mine:
            return np.ones(len(vectors), dtype=bool)
        own = knn_score(vectors, self.vectors[mine])
        others = {}
        for i, s in enumerate(self.samples):
            if s["person"] != pid:
                others.setdefault(s["person"], []).append(i)
        best_other = np.full(len(vectors), -1.0, dtype=np.float32)
        for rows in others.values():
            best_other = np.maximum(best_other, knn_score(vectors, self.vectors[rows]))
        return own > best_other

    def _enforce_caps(self, pid: str):
        rows = self.person_rows(pid)
        if not rows:
            return
        auto = [i for i in rows if self.samples[i]["auto"]]
        manual = len(rows) - len(auto)
        drop: list[int] = []
        max_auto = max(int(manual * MAX_AUTO_SHARE / (1 - MAX_AUTO_SHARE)), 0) if manual else PER_PERSON_CAP
        if len(auto) > max_auto:
            drop += redundant(self.vectors, auto, len(auto) - max_auto)
        left = [i for i in rows if i not in set(drop)]
        if len(left) > PER_PERSON_CAP:
            # Prefer dropping automatic samples, then the most redundant ones overall
            auto_left = [i for i in left if self.samples[i]["auto"]]
            extra = len(left) - PER_PERSON_CAP
            first = redundant(self.vectors, auto_left, min(extra, len(auto_left))) if auto_left else []
            drop += first
            extra -= len(first)
            if extra > 0:
                rest = [i for i in left if i not in set(first)]
                drop += redundant(self.vectors, rest, extra)
        self._drop(sorted(set(drop)))

    def forget(self, session: str | None = None, origin: str | None = None, cluster: str | None = None,
               only_auto: bool = False) -> int:
        if session is None and origin is None and cluster is None:
            raise BankError("Say which meeting or import to forget")
        rows = [i for i, s in enumerate(self.samples)
                if (session is None or s["session"] == session)
                and (origin is None or s.get("origin") == origin)
                and (cluster is None or s["cluster"] == str(cluster))
                and (not only_auto or s["auto"])]
        self._drop(rows)
        if rows:
            self.log("forget", session=session, origin=origin, cluster=cluster, rows=len(rows))
        return len(rows)

    # ── clips ─────────────────────────────────────────────────────────────

    def clips(self, pid: str) -> list[Path]:
        d = self.root / "clips" / self.resolve(pid)
        return sorted(d.glob("*.wav")) if d.is_dir() else []

    def add_clip(self, pid: str, wav: Path | bytes, session: str = "") -> Path | None:
        pid = self.resolve(pid)
        have = self.clips(pid)
        if len(have) >= CLIPS_PER_PERSON:
            return None
        d = self.root / "clips" / pid
        d.mkdir(parents=True, exist_ok=True)
        tag = hashlib.sha1((session or new_id()).encode()).hexdigest()[:8]
        dst = d / f"{tag}-{len(have) + 1}.wav"
        if any(p.name.startswith(tag + "-") for p in have):
            return None     # one clip per meeting
        dst.write_bytes(wav if isinstance(wav, bytes) else Path(wav).read_bytes())
        return dst

    # ── stats ─────────────────────────────────────────────────────────────

    def stats(self) -> dict:
        out = {}
        for pid in self.people:
            rows = self.person_rows(pid)
            ss = [self.samples[i] for i in rows]
            out[pid] = {"samples": len(ss), "manual": sum(1 for s in ss if not s["auto"]),
                        "seconds": round(sum(s["dur"] for s in ss), 1),
                        "sessions": len({s["session"] for s in ss if s["session"]}),
                        "channels": sorted({s["channel"] for s in ss if s["channel"]}),
                        "last": max((s["added"] for s in ss), default=""),
                        "clips": len(self.clips(pid)),
                        "prototypes": len(prototypes(self.vectors[rows])) if rows else 0}
        return out

    def public(self) -> dict:
        st = self.stats()
        people = [{**p, **st.get(pid, {})} for pid, p in self.people.items()]
        people.sort(key=lambda p: (p["kind"] != "named", -p.get("seconds", 0)))
        return {"kind": self.kind, "path": str(self.root), "bank_id": self.meta["bank_id"],
                "rev": self.meta["rev"], "exists": self.exists, "embedder": self.meta["embedder"],
                "people": [p for p in people if p["kind"] == "named"],
                "anonymous": [p for p in people if p["kind"] == "anonymous"],
                "samples": len(self.samples), "calibration": self.meta["calibration"],
                "similar": similar_pairs(self)}

    # ── export / import ───────────────────────────────────────────────────

    def export(self, people: list[str] | None = None, clips: bool = False, author: str = "") -> bytes:
        chosen = [self.resolve(p) for p in people] if people else \
            [pid for pid, p in self.people.items() if p["kind"] == "named" and not p.get("me")]
        chosen = [p for p in dict.fromkeys(chosen) if p in self.people]
        rows = [i for i, s in enumerate(self.samples) if s["person"] in set(chosen)]
        samples = []
        for i in rows:
            s = dict(self.samples[i])
            s["session"] = hashlib.sha1(s["session"].encode()).hexdigest()[:12] if s["session"] else ""
            s["origin"] = s.get("origin") or self.meta["bank_id"]
            samples.append(s)
        vec = io.BytesIO()
        np.save(vec, self.vectors[rows].astype(np.float16) if rows else np.zeros((0, DIM), np.float16))
        people_json = json.dumps({"people": [{k: v for k, v in self.people[p].items() if k != "me"} for p in chosen]},
                                 ensure_ascii=False, indent=1).encode()
        samples_json = "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in samples).encode()
        constraints = [c for c in self.meta["constraints"]
                       if c.get("rel") == "different" and c["a"] in chosen and c["b"] in chosen]
        cons_json = json.dumps({"constraints": constraints}, ensure_ascii=False).encode()
        parts = {"people.json": people_json, "samples.npy": vec.getvalue(), "samples.jsonl": samples_json,
                 "constraints.json": cons_json}
        if clips:
            for pid in chosen:
                for c in self.clips(pid):
                    parts[f"clips/{pid}/{c.name}"] = c.read_bytes()
        manifest = {"format": FORMAT, "embedder": EMBEDDER, "dim": DIM, "bank_id": self.meta["bank_id"],
                    "exported_at": _now(), "exported_by": author, "people": len(chosen), "samples": len(rows),
                    "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in parts.items()}}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
            for k, v in parts.items():
                z.writestr(k, v)
        self.log("export", people=len(chosen), samples=len(rows), clips=clips)
        return buf.getvalue()

    def import_plan(self, data: bytes, others: list["VoiceBank"] | None = None) -> dict:
        """What importing a .ushivoices file would do, person by person (nothing changes).
        others: the user's other banks; a person already there is skipped (no duplicates)."""
        pkg = read_package(data)
        gal = Gallery([self])
        plan = []
        for p in pkg["people"]:
            rows = [i for i, s in enumerate(pkg["samples"]) if s["person"] == p["id"]]
            vec = pkg["vectors"][rows]
            entry = {"id": p["id"], "name": p["name"], "kind": p["kind"], "samples": len(rows),
                     "action": "add", "target": None, "target_name": None, "score": None, "reason": ""}
            local = self.resolve(p["id"])
            elsewhere = next((o for o in others or [] if o.resolve(p["id"]) in o.people), None)
            if local not in self.people and elsewhere is not None:
                entry.update(action="skip", target=elsewhere.resolve(p["id"]),
                             target_name=elsewhere.people[elsewhere.resolve(p["id"])]["name"],
                             reason=f"already in the {elsewhere.kind} bank")
            elif local in self.people:
                entry.update(action="merge", target=local, target_name=self.people[local]["name"],
                             reason="same person (id)")
            else:
                by_voice = None
                if len(vec) and gal.people:
                    sc = gal.score_windows(vec)                     # (n, people)
                    mean = sc.mean(axis=0)
                    j = int(np.argmax(mean))
                    if mean[j] >= self.meta["calibration"]["sure"]:
                        by_voice = (gal.people[j], float(mean[j]))
                by_name = self.find_by_name(p["name"]) if p["kind"] == "named" else None
                if by_voice:
                    entry.update(action="merge", target=by_voice[0]["id"], target_name=by_voice[0]["name"],
                                 score=round(by_voice[1], 3), reason="same voice")
                    if by_name and by_name["id"] != by_voice[0]["id"]:
                        entry["reason"] = f"same voice; the name matches {by_name['name']} too"
                elif by_name:
                    entry.update(action="add", target=by_name["id"], target_name=by_name["name"],
                                 reason="same name, different voice: added as another person")
            plan.append(entry)
        return {"manifest": pkg["manifest"], "people": plan}

    def import_apply(self, data: bytes, decisions: dict | None = None,
                     others: list["VoiceBank"] | None = None) -> dict:
        """Merge a package into this bank. decisions: {foreign id: "merge:<local id>" | "add" | "skip"};
        anything not decided follows import_plan()."""
        pkg = read_package(data)
        plan = {e["id"]: e for e in self.import_plan(data, others)["people"]}
        decisions = decisions or {}
        origin = pkg["manifest"].get("bank_id") or new_id("bank")
        have_ids = {s["id"] for s in self.samples}
        added = merged = samples = 0
        for p in pkg["people"]:
            a = plan[p["id"]]["action"]
            d = decisions.get(p["id"]) or ("merge:" + plan[p["id"]]["target"] if a == "merge" else a)
            if d == "skip":
                continue
            if d.startswith("merge:"):
                target = self.resolve(d[6:])
                if target not in self.people:
                    raise BankError(f"No such person to merge into: {target}")
                if target != p["id"]:
                    self.meta["same_as"][p["id"]] = target
                tp = self.people[target]
                for n in [p["name"], *p.get("aliases", [])]:
                    if p["kind"] == "named" and n != tp["name"] and n not in tp.setdefault("aliases", []):
                        tp["aliases"].append(n)
                merged += 1
            else:
                pid = p["id"] if p["id"] not in self.people and p["id"] not in self.meta["same_as"] else new_id()
                name = p["name"]
                if p["kind"] == "named" and self.find_by_name(name):
                    name = f"{name} ({pkg['manifest'].get('exported_by') or 'imported'})"
                self.add_person(name=name, kind=p["kind"], pid=pid,
                                **{k: p.get(k, "") for k in ("org", "role")})
                self.people[pid]["aliases"] = list(p.get("aliases", []))
                if pid != p["id"]:
                    self.meta["same_as"][p["id"]] = pid
                added += 1
            target = self.resolve(p["id"])
            rows = [i for i, s in enumerate(pkg["samples"]) if s["person"] == p["id"] and s["id"] not in have_ids]
            if rows:
                new = []
                for i in rows:
                    s = dict(pkg["samples"][i])
                    s.update(person=target, origin=s.get("origin") or origin, source="import" if not s.get("auto") else s["source"])
                    new.append(s)
                self.vectors = np.concatenate([self.vectors, _norm(pkg["vectors"][rows])]) if len(self.vectors) \
                    else _norm(pkg["vectors"][rows])
                self.samples += new
                samples += len(new)
            for name, blob in pkg["clips"].get(p["id"], []):
                self.add_clip(target, blob, session=f"{origin}/{name}")
            self._enforce_caps(target)
        for c in pkg["constraints"]:
            if c.get("rel") == "different":
                self.add_constraint(rel="different", a=self.resolve(c["a"]), b=self.resolve(c["b"]))
        self.log("import", origin=origin, added=added, merged=merged, samples=samples)
        return {"added": added, "merged": merged, "samples": samples, "origin": origin}


def read_package(data: bytes) -> dict:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BankError("Not a voice bank file (.ushivoices)")
    names = set(z.namelist())
    if "manifest.json" not in names:
        raise BankError("Not a voice bank file: no manifest")
    manifest = json.loads(z.read("manifest.json"))
    if manifest.get("format", 0) > FORMAT:
        raise BankError("The voice bank file is from a newer version of the app")
    if manifest.get("embedder") != EMBEDDER or manifest.get("dim") != DIM:
        raise BankError(f"The voice bank file was made with another speaker model ({manifest.get('embedder')})")
    for k, h in (manifest.get("sha256") or {}).items():
        if k in names and hashlib.sha256(z.read(k)).hexdigest() != h:
            raise BankError(f"The voice bank file is damaged ({k})")
    people = json.loads(z.read("people.json"))["people"]
    samples = [json.loads(l) for l in z.read("samples.jsonl").decode().splitlines() if l.strip()]
    vectors = np.load(io.BytesIO(z.read("samples.npy"))).astype(np.float32)
    if len(vectors) != len(samples):
        raise BankError("The voice bank file is damaged (samples)")
    constraints = json.loads(z.read("constraints.json"))["constraints"] if "constraints.json" in names else []
    clips: dict[str, list] = {}
    for n in names:
        if n.startswith("clips/") and n.endswith(".wav"):
            _, pid, fn = n.split("/", 2)
            clips.setdefault(pid, []).append((fn, z.read(n)))
    return {"manifest": manifest, "people": people, "samples": samples, "vectors": vectors,
            "constraints": constraints, "clips": clips}


# ── math ──────────────────────────────────────────────────────────────────

def knn_score(windows: np.ndarray, samples: np.ndarray, k: int = KNN) -> np.ndarray:
    """Mean of the k highest cosine similarities of each window to the samples."""
    if not len(samples):
        return np.full(len(windows), -1.0, dtype=np.float32)
    sim = _norm(windows) @ _norm(samples).T
    k = min(k, sim.shape[1])
    top = np.partition(sim, sim.shape[1] - k, axis=1)[:, -k:]
    return top.mean(axis=1)


def farthest_point(vectors: np.ndarray, n: int) -> list[int]:
    """Up to n rows that cover the set best (the most varied ones)."""
    if len(vectors) <= n:
        return list(range(len(vectors)))
    v = _norm(vectors)
    centroid = _norm(v.mean(axis=0))
    chosen = [int(np.argmax(v @ centroid))]
    dist = 1 - v @ v[chosen[0]]
    while len(chosen) < n:
        j = int(np.argmax(dist))
        chosen.append(j)
        dist = np.minimum(dist, 1 - v @ v[j])
    return chosen


def redundant(vectors: np.ndarray, rows: list[int], n: int) -> list[int]:
    """The n rows (of `rows`) closest to their nearest neighbour among `rows`: dropping them
    loses the least variety."""
    if n <= 0 or not rows:
        return []
    rows = list(rows)
    v = _norm(vectors[rows])
    sim = v @ v.T
    np.fill_diagonal(sim, -1)
    alive = np.ones(len(rows), dtype=bool)
    out = []
    for _ in range(min(n, len(rows))):
        s = np.where(alive[None, :], sim, -1).max(axis=1)
        s[~alive] = -2
        j = int(np.argmax(s))
        alive[j] = False
        out.append(rows[j])
    return out


def prototypes(vectors: np.ndarray, threshold: float = 0.35, max_n: int = 6) -> list[np.ndarray]:
    """Sub-centroids of one person's samples: one per recording condition."""
    if len(vectors) == 0:
        return []
    if len(vectors) < 3:
        return [_norm(vectors.mean(axis=0))]
    from sklearn.cluster import AgglomerativeClustering
    lab = AgglomerativeClustering(n_clusters=None, distance_threshold=threshold, metric="cosine",
                                  linkage="average").fit_predict(vectors)
    groups = sorted((np.flatnonzero(lab == k) for k in np.unique(lab)), key=len, reverse=True)[:max_n]
    return [_norm(vectors[g].mean(axis=0)) for g in groups if len(g) >= 2 or len(groups) == 1]


def similar_pairs(bank: "VoiceBank", limit: int = 5) -> list[dict]:
    """Pairs of people whose voices are close: candidates to merge, or a risk of mix-ups."""
    protos = {}
    for pid in bank.people:
        rows = bank.person_rows(pid)
        if rows:
            protos[pid] = _norm(bank.vectors[rows].mean(axis=0))
    ids = list(protos)
    out = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            s = float(protos[ids[i]] @ protos[ids[j]])
            if s >= 0.5:
                out.append({"a": ids[i], "b": ids[j], "a_name": bank.people[ids[i]]["name"],
                            "b_name": bank.people[ids[j]]["name"], "similarity": round(s, 3)})
    out.sort(key=lambda x: -x["similarity"])
    return out[:limit]


# ── several banks at once ────────────────────────────────────────────────

class Gallery:
    """The people of several banks (the project's and the user's personal one), scored together.
    A person in two banks (same id, e.g. imported) counts once, with the samples of both."""

    def __init__(self, banks: list[VoiceBank], exclude_session: str | None = None,
                 exclude_people: set | None = None, include_anonymous: bool = True):
        self.banks = banks
        self.people: list[dict] = []
        self.bank_of: list[VoiceBank] = []
        self._rows: list[np.ndarray] = []
        index = {}
        for b in banks:
            for pid, p in b.people.items():
                if exclude_people and pid in exclude_people:
                    continue
                if p["kind"] == "anonymous" and not include_anonymous:
                    continue
                rows = [i for i, s in enumerate(b.samples) if s["person"] == pid
                        and (exclude_session is None or s["session"] != exclude_session)]
                if not rows and p["kind"] == "anonymous":
                    continue        # a named person without samples yet can still be chosen by hand
                if pid in index:
                    j = index[pid]
                    self._rows[j] = np.concatenate([self._rows[j], b.vectors[rows]]) if rows else self._rows[j]
                    continue
                index[pid] = len(self.people)
                self.people.append(p)
                self.bank_of.append(b)
                self._rows.append(b.vectors[rows] if rows else np.zeros((0, DIM), np.float32))
        cal = [b.meta["calibration"] for b in banks if b.meta.get("calibration")]
        self.calibration = dict(DEFAULT_CALIBRATION)
        trained = [c for c in cal if c.get("trials", 0) > 0]
        if trained:
            best = max(trained, key=lambda c: c["trials"])
            self.calibration.update({k: best[k] for k in ("sure", "maybe", "margin", "live") if k in best})

    def __len__(self):
        return len(self.people)

    def index_of(self, pid: str) -> int | None:
        for j, p in enumerate(self.people):
            if p["id"] == pid or any(b.resolve(pid) == p["id"] for b in self.banks):
                return j
        return None

    def score_windows(self, vectors: np.ndarray) -> np.ndarray:
        """(windows, people) top-k cosine similarity."""
        if not self.people or not len(vectors):
            return np.zeros((len(vectors), len(self.people)), dtype=np.float32)
        return np.stack([knn_score(vectors, r) for r in self._rows], axis=1)


# ── identification ───────────────────────────────────────────────────────

def cluster_scores(vectors: np.ndarray, durations: np.ndarray, labels: list, gallery: Gallery) -> dict:
    """Per cluster: speech seconds, the windows used, and the score against each person
    (duration-weighted mean of the window scores), plus how often each person is a window's best."""
    labels = np.asarray(labels)
    out = {}
    sc_all = gallery.score_windows(vectors) if len(gallery) else None
    for c in sorted(set(labels.tolist()), key=lambda x: (isinstance(x, str), x)):
        idx = np.flatnonzero(labels == c)
        core = idx[durations[idx] >= MIN_SCORE_SEC]
        if len(core) == 0:
            core = idx
        w = durations[core]
        w = w / (w.sum() + 1e-8)
        entry = {"speech": round(float(durations[idx].sum()), 1), "windows": int(len(idx)), "scores": None, "wins": None}
        if sc_all is not None:
            sc = sc_all[core]
            entry["scores"] = (sc * w[:, None]).sum(axis=0)
            best = sc.argmax(axis=1)
            entry["wins"] = np.bincount(best, weights=w, minlength=len(gallery))
        out[str(c)] = entry
    return out


def assign(cs: dict, gallery: Gallery, evidence: dict | None = None, forbidden: dict | None = None,
           fixed: dict | None = None) -> dict:
    """Clusters → people. cs from cluster_scores(); evidence: {cluster: [{"person": id or None,
    "name", "kind", "strength" 0..1, "detail"}]}; forbidden: {cluster: {person ids}};
    fixed: {cluster: person id} (manual for this session).
    One person per cluster; a cluster whose best person is taken by another cluster merges into
    it when its own score is sure (over-split diarization)."""
    from scipy.optimize import linear_sum_assignment
    cal = gallery.calibration
    evidence, forbidden, fixed = evidence or {}, forbidden or {}, fixed or {}
    clusters = list(cs)
    n_p = len(gallery)
    S = np.full((len(clusters), n_p), -1.0, dtype=np.float32)
    voice = np.full((len(clusters), n_p), -1.0, dtype=np.float32)
    for i, c in enumerate(clusters):
        if cs[c]["scores"] is not None and n_p:
            voice[i] = cs[c]["scores"]
            S[i] = voice[i]
        for ev in evidence.get(c, []):
            j = gallery.index_of(ev["person"]) if ev.get("person") else None
            if j is not None:
                # More covered speech = more weight: when Teams gives one name to two clusters
                # (two people on one account), the one that spoke most gets it
                sec = ev.get("seconds")
                share = sec / (sec + 30.0) if sec is not None else 1.0
                if voice[i, j] <= -0.99 and ev["strength"] >= 0.9:
                    S[i, j] = cal["maybe"]          # known by name only (no voice yet): the name decides
                S[i, j] += (0.25 + (0.5 if ev["strength"] >= 0.9 else 0.0)) * ev["strength"] * share
        for pid in forbidden.get(c, set()):
            j = gallery.index_of(pid)
            if j is not None:
                S[i, j] = -9
    result = {}
    taken = {}
    for c, pid in fixed.items():
        j = gallery.index_of(pid)
        if c in clusters and j is not None:
            taken[j] = c
            result[c] = {"person": gallery.people[j]["id"], "level": "manual", "j": j}
    free = [i for i, c in enumerate(clusters) if c not in result]
    if n_p and free:
        cols = [j for j in range(n_p) if j not in taken]
        if cols:
            sub = S[np.ix_(free, cols)]
            dummy = np.full((len(free), len(free)), cal["maybe"], dtype=np.float32)
            cost = -np.concatenate([sub, dummy], axis=1)
            r, k = linear_sum_assignment(cost)
            for a, b in zip(r, k):
                if b < len(cols):
                    i, j = free[a], cols[b]
                    result[clusters[i]] = {"person": gallery.people[j]["id"], "j": j}
                    taken[j] = clusters[i]
    out = {}
    for i, c in enumerate(clusters):
        order = np.argsort(-S[i]) if n_p else []
        top = [int(j) for j in order[:3] if S[i, j] > -1]
        e = {"speech": cs[c]["speech"], "windows": cs[c]["windows"], "person": None, "level": "unknown",
             "score": None, "margin": None,
             "suggest": [{"person": gallery.people[j]["id"], "name": gallery.people[j]["name"],
                          "kind": gallery.people[j]["kind"], "score": round(float(S[i, j]), 3),
                          "voice": round(float(voice[i, j]), 3)} for j in top],
             "evidence": [dict(ev, person=ev.get("person")) for ev in evidence.get(c, [])]}
        if c in result:
            j = result[c]["j"]
            s = float(S[i, j])
            second = max([float(S[i, k]) for k in range(n_p) if k != j] or [-1.0])
            e.update(person=gallery.people[j]["id"], name=gallery.people[j]["name"],
                     kind=gallery.people[j]["kind"], bank=gallery.bank_of[j].kind,
                     score=round(s, 3), margin=round(s - second, 3))
            strong = any(ev["strength"] >= 0.9 and ev.get("person") and gallery.index_of(ev["person"]) == j
                         for ev in evidence.get(c, []))
            if result[c].get("level") == "manual":
                e["level"] = "manual"
            elif strong and (voice[i, j] >= cal["maybe"] - 0.15 or voice[i, j] <= -0.99):
                e["level"] = "sure"
            elif s >= cal["sure"] and s - second >= cal["margin"]:
                e["level"] = "sure"
            elif s >= cal["maybe"]:
                e["level"] = "maybe"
            else:
                e.update(person=None, level="unknown")
                e.pop("name", None)
        elif n_p and len(top):
            j = top[0]
            s = float(S[i, j])
            second = float(S[i, top[1]]) if len(top) > 1 else -1.0
            v_second = max([float(voice[i, k]) for k in range(n_p) if k != j] or [-1.0])
            if j in taken and voice[i, j] >= cal["sure"] and voice[i, j] - v_second >= cal["margin"] / 2:
                e.update(merged_into=taken[j], person=gallery.people[j]["id"], name=gallery.people[j]["name"],
                         kind=gallery.people[j]["kind"], bank=gallery.bank_of[j].kind,
                         score=round(s, 3), margin=round(s - second, 3), level="sure")
        out[c] = e
    # Anonymous people are only offered by voice, never shown as sure names
    for e in out.values():
        if e.get("kind") == "anonymous" and e["level"] in ("sure", "maybe"):
            e["anonymous"] = True
    return out


# ── evaluation ───────────────────────────────────────────────────────────

def evaluate(banks: list[VoiceBank], target: float = 0.02, save: bool = True) -> dict:
    """Leave-one-session-out: each (person, session) group of samples is identified against the
    banks without that session. Also open-set: the person is removed entirely, and the best
    other person must stay below the threshold. Picks the "sure" threshold where at most
    `target` of the sure decisions would be wrong."""
    trials, impostor = [], []
    sessions = {}
    for b in banks:
        for i, s in enumerate(b.samples):
            if s["session"] and b.people.get(s["person"], {}).get("kind") == "named":
                sessions.setdefault(s["session"], {}).setdefault(s["person"], []).append((b, i))
    for sess, groups in sessions.items():
        gal = Gallery(banks, exclude_session=sess, include_anonymous=False)
        if len(gal) < 1:
            continue
        for pid, rows in groups.items():
            vec = np.stack([b.vectors[i] for b, i in rows])
            sc = gal.score_windows(vec).mean(axis=0)
            if not len(sc):
                continue
            order = np.argsort(-sc)
            best = int(order[0])
            second = float(sc[order[1]]) if len(sc) > 1 else -1.0
            truth = gal.index_of(pid)
            if truth is not None:
                trials.append({"session": sess, "person": pid, "correct": best == truth,
                               "score": float(sc[best]), "margin": float(sc[best]) - second})
            gal2 = Gallery(banks, exclude_session=sess, exclude_people={pid}, include_anonymous=False)
            if len(gal2):
                sc2 = gal2.score_windows(vec).mean(axis=0)
                o2 = np.argsort(-sc2)
                s2 = float(sc2[o2[0]])
                impostor.append({"session": sess, "person": pid, "score": s2,
                                 "margin": s2 - (float(sc2[o2[1]]) if len(sc2) > 1 else -1.0)})
    cal = dict(DEFAULT_CALIBRATION)
    margin = cal["margin"]
    n = len(trials) + len(impostor)
    report = {"trials": len(trials), "open_set": len(impostor),
              "top1": round(sum(t["correct"] for t in trials) / len(trials), 3) if trials else None}
    if n >= MIN_CALIBRATION_TRIALS:
        cands = sorted({round(x, 3) for x in np.arange(0.35, 0.86, 0.01)})
        best_t = None
        for t in cands:
            sure_ok = sum(1 for x in trials if x["correct"] and x["score"] >= t and x["margin"] >= margin)
            sure_bad = sum(1 for x in trials if not x["correct"] and x["score"] >= t and x["margin"] >= margin) \
                + sum(1 for x in impostor if x["score"] >= t and x["margin"] >= margin)
            total = sure_ok + sure_bad
            if total == 0 or sure_bad / total <= target:
                best_t = t
                report["sure_recall"] = round(sure_ok / len(trials), 3) if trials else None
                report["sure_errors"] = sure_bad
                break
        if best_t is not None:
            best_t = min(max(best_t, 0.48), 0.8)      # never trust a tiny or odd sample too far
            cal["sure"] = float(best_t)
            cal["maybe"] = float(max(0.3, best_t - 0.12))
            cal["live"] = float(best_t)
        cal["trials"] = n
        report["calibration"] = cal
        if save:
            for b in banks:
                if b.exists:
                    with b.edit():
                        b.meta["calibration"] = cal
                        b.log("calibrate", **cal)
    else:
        report["calibration"] = None
        report["note"] = (f"Not enough confirmed meetings to calibrate yet ({n} of {MIN_CALIBRATION_TRIALS} "
                          "trials); using the default thresholds.")
    report["trials_detail"] = trials[:200]
    report["open_set_detail"] = impostor[:200]
    return report


def personal_bank_dir() -> Path:
    env = os.environ.get("USHI_PERSONAL_VOICES")
    if env:
        return Path(env).expanduser()
    import sessions as S
    return S.WEBUI_DIR / "personal-voices"
