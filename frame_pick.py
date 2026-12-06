"""Key frames: which auto frames of a session go into the document.

Auto frames keep every picture that stays on screen for a while, so a video with slides that
build up line by line, a demo or a scrolled page gives a hundred frames, most of them repeats.
The frames a user keeps are the visible ones (sessions/<sid>/visibility.json, as the eye button
sets it); picking only changes which ones are hidden, so any frame can be brought back.

  too_many()      the heuristic: is it worth picking at all
  group_similar() frames that show the same thing (time neighbours by picture likeness);
                  each group keeps its last frame (a slide built up: the complete one) or the
                  one with the most on it (OCR text, else detail)
  llm_pick()      a vision model looks at numbered contact sheets and names the repeats;
                  the prompt is the project's "frame_pick" one (knowledge.TEMPLATES)
  apply_policy()  the batch queue / postprocess.py: all | auto | similar-latest |
                  similar-richest | llm
"""

from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path

import numpy as np

import sessions as S

# The picture likeness (CLIP cosine, as similar.py) at which time neighbours count as the same
# thing. Calibrated on slide talks: the same slide ≥ 0.966, a tooltip over it 0.89, different
# slides ≤ 0.84; but sparse slides on black (a whiteboard-style video) reach 0.9 and more, so a
# slide built up step by step is told by contained() instead.
SAME = 0.95
BUILT_UP = 0.8          # contained(): the next frame is the same slide with more on it
INK = 28                # gray levels: a pixel differs from the background / from the other frame
MIN_INK = 30            # pixels (of 256×144): less drawn than this is a blank frame
LOOKBACK = 3            # a frame may join any of the last groups (a camera shot in between)
GRID_COLS, GRID_ROWS = 4, 4
TILE_W = 400            # px of one frame on a contact sheet
MAX_SHEETS = 12         # more frames than fit go on smaller tiles


def too_many(n: int, minutes: float) -> bool:
    """More frames than a reader wants in the document: over ~1.5 a minute and over 20."""
    return n > limit(minutes)


def limit(minutes: float) -> int:
    return max(20, round(1.5 * max(minutes, 0)))


def frames(project: str, sid: str) -> list[dict]:
    """The session's distinct frames in time order, numbered from 1 (the numbers the user and the
    model see): {no, id, path (shown state), first_path, time, hidden, text_chars, bytes}."""
    hidden = set(S.load_visibility(project, sid)["frames"])
    out = []
    for g in sorted(S.frame_groups(S.load_scenes(project, sid)), key=lambda g: g["wall_start"]):
        shown = g.get("last_path") or g["path"]
        if not Path(shown).exists():
            continue
        txt = Path(shown).with_suffix(".txt")
        out.append({"no": len(out) + 1, "id": g["id"], "path": shown, "first_path": g["path"],
                    "time": g["wall_start"][11:19], "wall_start": g["wall_start"], "wall_end": g["wall_end"],
                    "hidden": g["id"] in hidden, "cls": g.get("cls") or "",
                    "text_chars": len(txt.read_text(encoding="utf-8", errors="replace").strip()) if txt.exists() else None,
                    "bytes": Path(shown).stat().st_size})
    return out


def session_minutes(project: str, sid: str) -> float:
    """How long the session is: from the first to the last transcript line or frame (a diarized
    monologue can be a single line)."""
    sec = lambda t: int(t[:2]) * 3600 + int(t[3:5]) * 60 + int(t[6:8])
    times = [sec(e["time"]) for e in S.parse_transcript(S.read_transcript(project, sid)) if e.get("time")]
    for sc in S.load_scenes(project, sid):
        times += [sec(sc["wall_start"][11:19]), sec(sc["wall_end"][11:19])]
    return (max(times) - min(times)) / 60 if len(times) > 1 else 0.0


def summary(project: str, sid: str) -> dict:
    """{count, visible, minutes, limit, many} for the UI."""
    fr = frames(project, sid)
    minutes = session_minutes(project, sid)
    return {"count": len(fr), "visible": sum(not f["hidden"] for f in fr), "minutes": round(minutes, 1),
            "limit": limit(minutes), "many": too_many(len(fr), minutes)}


# ── Grouping by likeness ─────────────────────────────────────────────────────

def _embeddings(fr: list[dict]) -> list[np.ndarray | None]:
    import similar
    return [similar.embedding(f["path"]) for f in fr]


def _hash(path: str) -> np.ndarray | None:
    """A 16×16 difference hash: the fallback when CLIP can't be loaded."""
    try:
        from PIL import Image
        im = Image.open(path).convert("L").resize((17, 16))
        a = np.asarray(im, dtype=np.int16)
        return (a[:, 1:] > a[:, :-1]).flatten()
    except Exception:
        return None


def _small(path: str) -> np.ndarray | None:
    """The frame in grayscale, 256×144, slightly blurred (scaling and JPEG noise don't count)."""
    try:
        from PIL import Image, ImageFilter
        im = Image.open(path).convert("L").resize((256, 144)).filter(ImageFilter.GaussianBlur(1))
        return np.asarray(im, dtype=np.int16)
    except Exception:
        return None


def ink(a: np.ndarray | None) -> np.ndarray | None:
    """What is drawn: the pixels that differ from the background (the median gray)."""
    return None if a is None else np.abs(a - np.median(a)) > INK


def blank(a: np.ndarray | None) -> bool:
    """Nothing on it (a black or white screen between slides)."""
    return a is not None and int(ink(a).sum()) < MIN_INK


def contained(a: np.ndarray | None, b: np.ndarray | None) -> float:
    """Which share of what is drawn on a is still there on b: ~1 when b is a built up a (a line,
    an arrow, a highlight added), low for another slide. On a whiteboard-style talk: ≥ 0.84 for
    the next step of a slide, ≤ 0.47 for a new one."""
    if a is None or b is None or blank(a):
        return 0.0
    m = ink(a)
    return float(np.mean(np.abs(a - b)[m] < INK))


def group_similar(fr: list[dict], same: float = SAME) -> tuple[list[list[int]], list[int]]:
    """(groups of indexes of fr, blank frames). A frame joins one of the last LOOKBACK groups
    when it builds up the group's last frame (contained()) or looks like a frame in it (CLIP).
    Blank frames are in no group: they would join anything."""
    small = [_small(f["path"]) for f in fr]
    embs = None
    try:
        embs = _embeddings(fr)
        if any(e is None for e in embs):
            embs = None
    except Exception:
        embs = None
    if embs is not None:
        like = lambda i, j: float(embs[i] @ embs[j]) >= same
    else:
        hashes = [_hash(f["path"]) for f in fr]
        like = lambda i, j: (hashes[i] is not None and hashes[j] is not None
                             and float(np.mean(hashes[i] == hashes[j])) >= 0.95)
    groups: list[list[int]] = []
    blanks = []
    for i in range(len(fr)):
        if blank(small[i]):
            blanks.append(i)
            continue
        for g in groups[-LOOKBACK:][::-1]:
            if contained(small[g[-1]], small[i]) >= BUILT_UP or any(like(i, j) for j in g):
                g.append(i)
                break
        else:
            groups.append([i])
    return groups, blanks


def richness(f: dict) -> float:
    """How much is on a frame: its OCR text when there is one, else the JPEG size (detail)."""
    return (f["text_chars"] * 100 if f["text_chars"] else 0) + f["bytes"] / 1000


def suggest_similar(project: str, sid: str, keep: str = "latest") -> dict:
    """{keep: [frame ids], groups: [[ids]]}: one frame per group of look-alikes."""
    fr = frames(project, sid)
    groups, blanks = group_similar(fr)
    kept = []
    for g in groups:
        if keep == "richest":
            best = max(g, key=lambda i: richness(fr[i]))
        else:
            best = max(g, key=lambda i: fr[i]["wall_start"])
        kept.append(fr[best]["id"])
    return {"keep": kept, "groups": [[fr[i]["id"] for i in g] for g in groups],
            "blank": [fr[i]["id"] for i in blanks], "method": f"similar-{keep}"}


# ── A vision model ───────────────────────────────────────────────────────────

def sheets(fr: list[dict]) -> list[tuple[bytes, list[int]]]:
    """Contact sheets (JPEG bytes) of the frames with their numbers, and the numbers on each."""
    from PIL import Image, ImageDraw, ImageFont
    cols, rows = GRID_COLS, GRID_ROWS
    while math.ceil(len(fr) / (cols * rows)) > MAX_SHEETS:
        cols, rows = cols + 1, rows + 1
    tile_w = max(200, TILE_W * GRID_COLS // cols)
    per = cols * rows
    out = []
    try:
        font = ImageFont.truetype("Arial.ttf", max(18, tile_w // 12))
    except Exception:
        try:
            font = ImageFont.load_default(size=max(18, tile_w // 12))
        except Exception:
            font = ImageFont.load_default()
    for k in range(0, len(fr), per):
        chunk = fr[k:k + per]
        ims = []
        for f in chunk:
            try:
                im = Image.open(f["path"]).convert("RGB")
            except Exception:
                im = Image.new("RGB", (16, 9), "gray")
            ims.append(im)
        tile_h = max(int(tile_w * im.height / im.width) for im in ims)
        pad = 6
        n_rows = math.ceil(len(chunk) / cols)
        sheet = Image.new("RGB", (cols * (tile_w + pad) + pad, n_rows * (tile_h + pad) + pad), "white")
        draw = ImageDraw.Draw(sheet)
        for i, (f, im) in enumerate(zip(chunk, ims)):
            im.thumbnail((tile_w, tile_h))
            x = pad + (i % cols) * (tile_w + pad)
            y = pad + (i // cols) * (tile_h + pad)
            sheet.paste(im, (x, y))
            label = f"{f['no']}"
            box = draw.textbbox((0, 0), label, font=font)
            w, h = box[2] - box[0] + 12, box[3] - box[1] + 10
            draw.rectangle([x, y, x + w, y + h], fill=(220, 20, 60))
            draw.text((x + 6, y + 3 - box[1]), label, fill="white", font=font)
        buf = io.BytesIO()
        sheet.save(buf, "JPEG", quality=85)
        out.append((buf.getvalue(), [f["no"] for f in chunk]))
    return out


def prompt_for(project: str, fr: list[dict], n_sheets: int) -> str:
    import knowledge
    folder = S.folder_of(project)
    text = knowledge.load_prompt(folder, "frame_pick")
    return knowledge.fill(text, transcript=project, count=len(fr), sheets=n_sheets,
                          last=fr[-1]["no"] if fr else 0,
                          times="\n".join(f"{f['no']}: {f['time']}" for f in fr))


def parse_numbers(reply: str, valid: set[int]) -> list[int]:
    """The numbers to remove from the model's reply: {"remove": [...]} or a plain list."""
    text = re.sub(r"^```\w*\n|```$", "", reply.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            nums = data.get("remove") if isinstance(data, dict) else None
            if isinstance(nums, list):
                return sorted({int(x) for x in nums if str(x).strip().isdigit() and int(x) in valid})
        except (ValueError, TypeError):
            pass
    m = re.search(r"\[([\d,\s]*)\]", text)
    src = m.group(1) if m else text
    return sorted({int(x) for x in re.findall(r"\d+", src) if int(x) in valid})


def llm_pick(project: str, sid: str, log=None) -> dict:
    """Ask the vision model (Settings › Screen descriptions) which frames repeat others.
    {keep: [ids], remove: [numbers], model, reply}."""
    import base64
    import image_notes
    import llm_api
    fr = frames(project, sid)
    if not fr:
        return {"keep": [], "remove": [], "model": "", "reply": ""}
    cfg = image_notes.vision_config()
    why = image_notes.vision_problem(cfg)
    if why:
        raise RuntimeError(why)
    sh = sheets(fr)
    prompt = prompt_for(project, fr, len(sh))
    content = [{"type": "text", "text": prompt}]
    for data, nums in sh:
        content.append({"type": "text", "text": f"Sheet with frames {nums[0]}–{nums[-1]}:"})
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"
                                                                  + base64.b64encode(data).decode()}})
    if log:
        log(f"Asking {cfg['model']} about {len(fr)} frames on {len(sh)} sheet(s)")
    try:
        reply = llm_api.stream(cfg, [{"role": "user", "content": content}])
    except Exception as e:
        raise RuntimeError(llm_api.explain(e)) from e
    remove = parse_numbers(reply, {f["no"] for f in fr})
    if len(remove) >= len(fr):
        raise RuntimeError("The model said to remove every frame; nothing was changed")
    return {"keep": [f["id"] for f in fr if f["no"] not in remove], "remove": remove,
            "model": f"{cfg['provider']} · {cfg['model']}", "reply": reply.strip(), "method": "llm"}


# ── Keeping ──────────────────────────────────────────────────────────────────

def keep_only(project: str, sid: str, keep: list[int]) -> dict:
    """Show exactly these frames, hide the others."""
    ids = {g["id"] for g in S.frame_groups(S.load_scenes(project, sid))}
    vis = S.load_visibility(project, sid)
    vis["frames"] = sorted(ids - {int(k) for k in keep})
    return S.save_visibility(project, sid, vis)


POLICIES = ("all", "auto", "similar-latest", "similar-richest", "llm")


def apply_policy(project: str, sid: str, policy: str, log=None) -> dict:
    """The batch queue's choice for a video. auto = similar-latest when there are too many.
    {line, kept, count}."""
    policy = policy if policy in POLICIES else "all"
    info = summary(project, sid)
    n = info["count"]
    if not n:
        return {"line": "No auto frames", "kept": 0, "count": 0}
    if policy == "auto":
        if not info["many"]:
            return {"line": f"{n} frames: not too many, all kept", "kept": info["visible"], "count": n}
        policy = "similar-latest"
    if policy == "all":
        return {"line": f"All {n} frames kept", "kept": info["visible"], "count": n}
    if log:
        log(f"Picking key frames of {n}")
    if policy == "llm":
        try:
            res = llm_pick(project, sid, log)
        except RuntimeError as e:
            if log:
                log(f"Vision model: {e}; grouping similar frames instead")
            res = suggest_similar(project, sid, "latest")
            res["fallback"] = str(e)
    else:
        res = suggest_similar(project, sid, policy.split("-", 1)[1])
    keep_only(project, sid, res["keep"])
    line = f"{len(res['keep'])} of {n} kept ({ {'llm': 'vision AI'}.get(res['method'], res['method'].replace('-', ', ')) })"
    if res.get("fallback"):
        line += f"; the vision model failed: {res['fallback']}"
    return {"line": line, "kept": len(res["keep"]), "count": n}
