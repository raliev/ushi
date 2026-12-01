"""Import an existing transcript (a meeting tool's export) as an ushi transcript, so it can be
beautified, summarized and mined for facts like a recording.

  .vtt   WebVTT (Microsoft Teams, Zoom, ...): <v Name> voice tags become speakers
  .srt   SubRip subtitles
  .docx  Microsoft Teams transcript ("Jane Doe   0:03" followed by what was said)
  .txt   the same Teams text, or an ushi / "[HH:MM:SS] Name: text" transcript

Each file becomes a session: <transcript>/transcripts/transcript_<sid>.txt with lines
"[HH:MM:SS] [Jane Doe] text" (times are positions in the meeting). The original is kept in
<transcript>/imported/. sid = the meeting date from the file name when it has one, else the
file's modification time.

  python imports.py <file>... [--folder <project folder id>] [--transcript <name>]
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import external
import sessions as S

SUFFIXES = (".vtt", ".srt", ".docx", ".txt")
MAX_BYTES = external.MAX_BYTES

STAMPED_RE = re.compile(r"^\[(\d{1,2}:\d{2}:\d{2})\]\s*(.*)$")
NAMED_RE = re.compile(r"^([^\[\]:]{1,80}):\s+(.*)$")           # "Jane Doe: text" after the time
# Teams: "Jane Doe   0:03" on its own line, or with what was said right after it ("Jane Doe   0:13Thank you")
TEAMS_RE = re.compile(r"^([^\d\s].{0,79}?)\s{2,}(\d{1,2}:\d{2}(?::\d{2})?)(?:\.\d+)?(.*)$")
TEAMS_DATE_RE = re.compile(r"^([A-Z][a-z]+ \d{1,2}, 20\d{2}),? (\d{1,2}:\d{2}\s*[AP]M)", re.M)
DATE_RES = [
    re.compile(r"(?<!\d)(20\d{2})[-._ ]?([01]\d)[-._ ]?([0-3]\d)(?:[-._ T]?([0-2]\d)[-._:]?([0-5]\d)(?:[-._:]?([0-5]\d))?)?(?!\d)"),
]


def _hms(t: str) -> str:
    parts = [int(x) for x in t.split(":")]
    parts = [0] * (3 - len(parts)) + parts
    return "{:02d}:{:02d}:{:02d}".format(*parts)


TEAMS_NOISE_RE = re.compile(r"\s*\b[^.!?]{1,80}\b(?:started|stopped) transcription\s*$")


def _line(t: str, speaker: str, text: str) -> str:
    text = TEAMS_NOISE_RE.sub("", " ".join(text.split()))
    speaker = " ".join(speaker.replace("[", "(").replace("]", ")").replace(":", " ").split())[:80]
    return f"[{t}] [{speaker}] {text}\n" if speaker else f"[{t}] {text}\n"


def _from_stamped(text: str) -> str:
    """'[HH:MM:SS] Name: text' (external.normalize of a .vtt) or ushi lines → ushi lines."""
    out = []
    for raw in text.splitlines():
        m = STAMPED_RE.match(raw.strip())
        if not m:
            if out and raw.strip():          # a continuation line
                out[-1] = out[-1].rstrip("\n") + " " + raw.strip() + "\n"
            continue
        t, body = _hms(m.group(1)), m.group(2)
        if body.startswith("["):              # already ushi: [Speaker N] / [Me] / [Jane] / [screenshot: ...]
            out.append(f"[{t}] {body}\n")
            continue
        n = NAMED_RE.match(body)
        out.append(_line(t, n.group(1), n.group(2)) if n else _line(t, "", body))
    return "".join(out)


def _from_teams(text: str) -> str:
    """Teams .docx / .txt: a 'Name   0:03' line, then what was said (one or more lines)."""
    out, cur = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = TEAMS_RE.match(line)
        if m and not m.group(1).endswith((".", "!", "?")):
            if cur and cur[2]:
                out.append(_line(*cur[:2], " ".join(cur[2])))
            cur = [_hms(m.group(2)), m.group(1).strip(), [m.group(3).strip()] if m.group(3).strip() else []]
        elif cur:
            cur[2].append(line)
    if cur and cur[2]:
        out.append(_line(*cur[:2], " ".join(cur[2])))
    return "".join(out)


def to_ushi(filename: str, data: bytes) -> str:
    """A transcript file → ushi transcript lines; ValueError when nothing with times is in it."""
    return _convert(filename, data)[0]


def _convert(filename: str, data: bytes) -> tuple[str, str]:
    """(ushi lines, the file's plain text)."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUFFIXES:
        raise ValueError(f"Not a transcript file: {Path(filename).name} (use {', '.join(SUFFIXES)})")
    if not data:
        raise ValueError("The file is empty")
    if len(data) > MAX_BYTES:
        raise ValueError("The file is too large")
    text = external.normalize(filename, data)        # .vtt / .srt → "[HH:MM:SS] Name: text"; .docx → text
    if suffix == ".srt" and not STAMPED_RE.match(text.lstrip()):
        text = external._from_vtt(text)
    out = _from_stamped(text) if any(STAMPED_RE.match(l.strip()) for l in text.splitlines()[:50]) else _from_teams(text)
    if not out.strip():
        raise ValueError(f"No timed lines found in {Path(filename).name}: expected a meeting transcript "
                         "(.vtt, .srt, a Teams .docx, or lines like \"[00:01:02] Name: text\")")
    return out, text


def session_id(filename: str, mtime: float | None = None, text: str = "") -> str:
    """The meeting's date (and time) from the file name, or from a Teams header ("September 14,
    2026, 7:02PM"), else the file's modification time."""
    m = TEAMS_DATE_RE.search(text[:2000])
    if m:
        try:
            return datetime.strptime(f"{m.group(1)} {m.group(2).replace(' ', '')}", "%B %d, %Y %I:%M%p").strftime("%Y%m%d_%H%M%S")
        except ValueError:
            pass
    stem = Path(filename).stem
    for rx in DATE_RES:
        m = rx.search(stem)
        if m:
            y, mo, d, h, mi, s = (m.group(i) for i in range(1, 7))
            try:
                return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0)).strftime("%Y%m%d_%H%M%S")
            except ValueError:
                pass
    when = datetime.fromtimestamp(mtime) if mtime else datetime.now()
    return when.strftime("%Y%m%d_%H%M%S")


def _free_sid(project: str, sid: str) -> str:
    dt = S.sid_datetime(sid) or datetime.now()
    while S.transcript_path(project, dt.strftime("%Y%m%d_%H%M%S")).exists():
        dt += timedelta(seconds=1)
    return dt.strftime("%Y%m%d_%H%M%S")


def transcript_name(filename: str) -> str:
    import batch
    return batch.project_from_name(Path(filename).stem)


def import_file(filename: str, data: bytes, folder_id: str | None = None, project: str | None = None,
                mtime: float | None = None, new_transcript: bool = True) -> dict:
    """Import one file. project: the transcript to add it to (a session); None = named after the file.
    new_transcript: when the name is taken, make "<name> 2" instead of adding a session to it."""
    lines, plain = _convert(filename, data)
    name = S.safe_name(project or transcript_name(filename))
    if new_transcript and not project:
        base, n = name, 2
        while any((S.transcripts_root(f) / name).exists() for f in S.load_folders()):
            name, n = f"{base} {n}", n + 1
    pdir = S.ensure_project(name, folder_id)
    sid = _free_sid(name, session_id(filename, mtime, plain))
    path = S.transcript_path(name, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(lines, encoding="utf-8")
    keep = pdir / "imported" / Path(filename).name
    keep.parent.mkdir(exist_ok=True)
    keep.write_bytes(data)
    S._write_json(S.session_dir(name, sid) / "import.json",
                  {"source": Path(filename).name, "kept": str(keep), "imported": datetime.now().isoformat(timespec="seconds")})
    entries = S.parse_transcript(lines)
    speakers = list(dict.fromkeys(e["speaker"] for e in entries if isinstance(e.get("speaker"), str)))
    return {"project": name, "sid": sid, "folder": S.folder_of(name)["id"], "lines": len(entries),
            "speakers": speakers, "t_last": entries[-1]["time"] if entries else ""}


def main():
    import native_helpers
    native_helpers.utf8_stdio()
    ap = argparse.ArgumentParser(description="Import meeting transcripts (.vtt, .srt, Teams .docx/.txt) as ushi transcripts")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--folder", default="", help="Project folder id (default: the default project)")
    ap.add_argument("--transcript", default="", help="Add the file(s) as sessions of this transcript")
    a = ap.parse_args()
    for f in a.files:
        p = Path(f)
        try:
            r = import_file(p.name, p.read_bytes(), a.folder or None, a.transcript or None, p.stat().st_mtime)
            print(f"{p.name} → {r['project']} / {r['sid']}: {r['lines']} lines, speakers: {', '.join(r['speakers']) or '-'}")
        except Exception as e:
            print(f"{p.name}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
