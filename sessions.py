"""Project / session helpers shared by the web UI server and beautify.py.

A *session* is one recording: projects/<project>/transcripts/transcript_<sid>.txt
(sid = YYYYMMDD_HHMMSS). Web-UI artefacts for a session (beautified versions,
chat history, events) live in projects/<project>/sessions/<sid>/.

Naming: what the UI calls a *transcript* is a `project` here (a folder of sessions, as it
always was). What the UI calls a *project* is a *project folder* ("folder" here): any folder
on disk, one per client say, holding transcripts in <folder>/ushi/transcripts/<project>/ and
what is known across them in <folder>/ushi/knowledge/. The default folder is the data folder
itself: its transcripts stay in projects/, its knowledge is in ushi/knowledge/. Transcript
names are unique across all folders, so a transcript is still found by its name alone.
"""

import hashlib
import json
import os
import re
import sys
import time
from time import time_ns
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Where projects/ and .webui/ live: the code folder by default; the macOS app
# (app/main.js) points it at a writable folder outside the read-only bundle.
DATA_ROOT = Path(os.environ.get("VOICE_REC_DATA") or ROOT).expanduser().resolve()
PROJECTS_DIR = DATA_ROOT / "projects"
WEBUI_DIR = DATA_ROOT / ".webui"

LINE_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]\s?(.*)$")
SPEAKER_RE = re.compile(r"^\[Speaker (\d+)\]\s?(.*)$", re.S)
CHANNEL_RE = re.compile(r"^\[(Me|Them)\]\s?(.*)$", re.S)   # app+mic recordings: mic / the app
# Imported transcripts (Teams .vtt, ...): "[HH:MM:SS] [Jane Doe] text" - a real name, no colon in it
NAMED_RE = re.compile(r"^\[([^\[\]:]{1,80})\]\s(.*)$", re.S)
SHOT_RE = re.compile(r"^\[screenshot: (.+)\]$")
SEL_RE = re.compile(r"^\[selection: (.*)\]$", re.S)
SHOT_NAME_RE = re.compile(r"(?:screenshot|frame)_(\d{8})_(\d{6})")

DEFAULT_SETTINGS = {
    "voice_bank": True,               # name the speakers by voice (project + personal voice banks)
    "voice_learn": True,              # add each session's recognized voices to the banks
    "voice_learn_beautify": False,    # learn from Beautify's speaker names without a confirmation
    "beautify_engine": "claude",      # claude (Claude Code CLI) | api (Gemini/OpenAI)
    "beautify_model": "opus",
    "chat_model": "sonnet",
    "api_provider": "gemini",         # api engine: gemini | openai | anthropic | openrouter | custom (llm_api.py)
    "api_model": "",                  # for the api engine; empty = provider default
    "api_chat_model": "",             # api engine, chat only; empty = api_model
    "api_base_url": "",               # empty = the provider's; required for custom
    "api_thinking": True,             # local servers (Ollama, LM Studio): let the model think
    "api_endpoints": {},              # OpenAI-compatible endpoints ("custom", "custom-2", ...): {id: {name,
                                      # base_url, model, chat_model, thinking}}; their keys: secrets.json
    "api_layout": "model",            # api engine: model (writes the whole document) | app (writes the
                                      # conversation; the app builds head, header and footer - for small models)
    "ai_setup_done": False,           # the first-run AI setup dialog was answered
    "auto_final_beautify": True,      # offer (ask) to build the final version when recording stops
    "engine": "whisper",              # ASR engine: whisper | gigaam | parakeet
    "lang": "auto",
    "speakers": "auto",
    "minutes": 180,
    "pause": 1.5,
    "save_audio": False,
    "auto_frames": False,             # automatic screen frames (autoframes.py) from the start
    "source": "mic",                  # what to transcribe: mic | app+mic | app | file (main.py --source)
    "source_app": "",                 # bundle id of the app for app / app+mic
    "frames_l1": True,                # auto frames Level 1 (frames_l1.py, CLIP); off = Level 0 only
    "recorder_python": "",            # empty = same interpreter as server.py
    "device": "auto",                 # Whisper / speaker model: auto (cuda when available) | cpu | cuda
    "last_project": "",
    "last_folder": "default",         # project folder chosen in the main window
    "extra_engines": "",              # ASR engines run alongside `engine` (comma list), for Beautify to compare
    "batch_parallel": 3,              # batch queue: YouTube downloads at once
    "vision_provider": "",            # Describe (image_notes.py): openai | gemini | anthropic | openrouter; empty = auto
    "vision_model": "",               # empty = the provider's default vision model
}

DEFAULT_PROJECT_SETTINGS = {
    "context_dir": "",        # folder where Claude Code runs (claude-context MCP lives there)
    "style_reference": "",    # HTML whose style to copy; empty = built-in template
    "notes": "",              # legacy: migrated to notes.md (see load_notes)
}

CORRECTION_RE = re.compile(r'^\s*[-*]\s*"(.+?)"\s*(?:→|->)\s*"(.+?)"')
CORRECTIONS_HEADING = "## Corrections"
SPEAKERS_HEADING = "## Who said it"
SPEAKER_NOTE_RE = re.compile(r'^\s*(?:[-*]\s*)?".+?"\s*<--\s*(.+?)(?:\s{2,}\(at [\d:]+\))?\s*$')


def _read_json(path: Path, default):
    try:
        return {**default, **json.loads(path.read_text(encoding="utf-8"))}
    except Exception:
        return dict(default)


def _write_json(path: Path, data, mode: int | None = None):
    """Atomic write. mode (e.g. 0o600 for secrets) is set when the file is created, so the
    content is never readable by others, not even for a moment."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if mode is None:
        tmp.write_text(text, encoding="utf-8")
    else:
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8") as f:
            f.write(text)
    for attempt in range(5):
        try:
            tmp.replace(path)
            return
        except PermissionError:      # Windows: the target is open in another thread/process for a moment
            if attempt == 4:
                raise
            time.sleep(0.05)


# ── Settings ────────────────────────────────────────────────────────────────

def load_settings() -> dict:
    return _read_json(WEBUI_DIR / "settings.json", DEFAULT_SETTINGS)


def _check_setting(key: str, value):
    """Values come from the browser: keep each one the type of its default, and only
    accept a Python interpreter as the recorder's (server.py runs it)."""
    default = DEFAULT_SETTINGS[key]
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise ValueError(f"{key}: expected an object")
        return value
    if isinstance(default, bool):
        return bool(value)
    if isinstance(default, (int, float)):
        try:
            return type(default)(float(value))
        except (TypeError, ValueError):
            raise ValueError(f"{key}: expected a number")
    value = "" if value is None else str(value).strip()
    if key == "recorder_python" and value:
        exe = Path(value).expanduser()
        if not exe.is_file() or not exe.name.lower().startswith("python"):
            raise ValueError("Python: expected the path of a python executable")
    if key == "device" and value not in ("auto", "cpu", "cuda"):
        raise ValueError("device: auto, cpu or cuda")
    if key == "api_layout" and value not in ("model", "app"):
        raise ValueError("api_layout: model or app")
    return value


def save_settings(data: dict) -> dict:
    merged = {**load_settings(), **{k: _check_setting(k, v) for k, v in data.items() if k in DEFAULT_SETTINGS}}
    _write_json(WEBUI_DIR / "settings.json", merged)
    return merged


def safe_name(name: str) -> str:
    name = (name or "").strip()
    if not name or not re.fullmatch(r"[A-Za-z0-9._ -]+", name) or name.startswith("."):
        raise ValueError(f"Invalid name: {name!r}")
    return name


# ── Project folders ─────────────────────────────────────────────────────────

DEFAULT_FOLDER = "default"
FOLDERS_FILE = WEBUI_DIR / "folders.json"
_folders_cache: dict = {"mtime": None, "folders": []}


def load_folders() -> list[dict]:
    """The default folder first, then the ones added in the UI: {id, name, path, default}."""
    try:
        mtime = FOLDERS_FILE.stat().st_mtime
    except OSError:
        mtime = None
    if mtime != _folders_cache["mtime"] or not _folders_cache["folders"]:
        data = _read_json(FOLDERS_FILE, {"default_name": "", "folders": []})
        out = [{"id": DEFAULT_FOLDER, "name": data.get("default_name") or "Default", "path": str(DATA_ROOT),
                "default": True}]
        for f in data.get("folders") or []:
            if f.get("id") and f.get("path") and f["id"] != DEFAULT_FOLDER:
                out.append({"id": f["id"], "name": f.get("name") or f["id"], "path": f["path"], "default": False})
        _folders_cache.update(mtime=mtime, folders=out)
    return [dict(f) for f in _folders_cache["folders"]]


def _save_folders(folders: list[dict]):
    default = next(f for f in folders if f["default"])
    _write_json(FOLDERS_FILE, {"default_name": default["name"] if default["name"] != "Default" else "",
                               "folders": [{k: f[k] for k in ("id", "name", "path")} for f in folders if not f["default"]]})
    _folders_cache["mtime"] = None


def get_folder(folder_id: str | None) -> dict:
    fid = folder_id or DEFAULT_FOLDER
    for f in load_folders():
        if f["id"] == fid:
            return f
    raise ValueError(f"No such project: {fid}")


def transcripts_root(folder: dict) -> Path:
    """Where a folder's transcripts (the code's projects) live."""
    return PROJECTS_DIR if folder["default"] else Path(folder["path"]) / "ushi" / "transcripts"


def ushi_dir(folder: dict) -> Path:
    return DATA_ROOT / "ushi" if folder["default"] else Path(folder["path"]) / "ushi"


def knowledge_dir(folder: dict) -> Path:
    return ushi_dir(folder) / "knowledge"


def folder_notes_path(folder: dict) -> Path:
    """The project's own notes (corrections, who's who for all its transcripts). They live in
    the knowledge folder, so every Beautify in the project reads them."""
    return knowledge_dir(folder) / "notes.md"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "project"


def add_folder(name: str, path: str) -> dict:
    """Register a project folder (created if missing). Its transcripts go to <path>/ushi/transcripts/."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the project a name")
    raw = (path or "").strip()
    if not raw:
        raise ValueError("Choose the project's folder")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise ValueError("The folder must be an absolute path")
    p = p.resolve()
    if p.exists() and not p.is_dir():
        raise ValueError(f"Not a folder: {p}")
    folders = load_folders()
    for f in folders:
        other = Path(f["path"]).resolve()
        if f["default"]:
            if p == other or p.is_relative_to(PROJECTS_DIR.resolve()):
                raise ValueError("That is the default project's folder")
        elif p == other or p.is_relative_to(other) or other.is_relative_to(p):
            raise ValueError(f"The project “{f['name']}” already uses {other}")
        if f["name"].lower() == name.lower():
            raise ValueError(f"A project named “{name}” already exists")
    ids = {f["id"] for f in folders}
    fid, n = _slug(name), 2
    while fid in ids or fid == DEFAULT_FOLDER:
        fid, n = f"{_slug(name)}-{n}", n + 1
    folder = {"id": fid, "name": name, "path": str(p), "default": False}
    transcripts_root(folder).mkdir(parents=True, exist_ok=True)
    knowledge_dir(folder).mkdir(parents=True, exist_ok=True)
    _save_folders(folders + [folder])
    return folder


def update_folder(folder_id: str, name: str) -> dict:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the project a name")
    folders = load_folders()
    target = next((f for f in folders if f["id"] == folder_id), None)
    if not target:
        raise ValueError(f"No such project: {folder_id}")
    if any(f["name"].lower() == name.lower() and f["id"] != folder_id for f in folders):
        raise ValueError(f"A project named “{name}” already exists")
    target["name"] = name
    _save_folders(folders)
    return target


def remove_folder(folder_id: str) -> dict:
    """Forget a project folder; nothing on disk is touched (add it again to get it back)."""
    if folder_id == DEFAULT_FOLDER:
        raise ValueError("The default project can't be removed")
    folders = load_folders()
    target = next((f for f in folders if f["id"] == folder_id), None)
    if not target:
        raise ValueError(f"No such project: {folder_id}")
    _save_folders([f for f in folders if f["id"] != folder_id])
    if load_settings().get("last_folder") == folder_id:
        save_settings({"last_folder": DEFAULT_FOLDER})
    return target


def folder_of(project: str) -> dict:
    """The project folder a transcript lives in (the first one that has it); the default
    folder for a name that doesn't exist yet."""
    name = safe_name(project)
    folders = load_folders()
    for f in folders:
        if (transcripts_root(f) / name).is_dir():
            return f
    return folders[0]


def project_dir(project: str) -> Path:
    return transcripts_root(folder_of(project)) / safe_name(project)


def create_project(project: str, folder_id: str | None = None) -> Path:
    """A new transcript in a project folder. Its notes start as a copy of the project's notes."""
    name = safe_name(project)
    folder = get_folder(folder_id)
    for f in load_folders():
        if (transcripts_root(f) / name).is_dir():
            if f["id"] == folder["id"]:
                return transcripts_root(f) / name
            raise ValueError(f"A transcript named “{name}” already exists in the project “{f['name']}”")
    pdir = transcripts_root(folder) / name
    for sub in ("transcripts", "screenshots", "docs"):
        (pdir / sub).mkdir(parents=True, exist_ok=True)
    shared = folder_notes_path(folder)
    if shared.is_file() and shared.read_text(encoding="utf-8").strip():
        (pdir / "notes.md").write_text(shared.read_text(encoding="utf-8"), encoding="utf-8")
    return pdir


def ensure_project(project: str, folder_id: str | None = None) -> Path:
    """The transcript's folder: an existing one wherever it is, else a new one in folder_id."""
    name = safe_name(project)
    for f in load_folders():
        if (transcripts_root(f) / name).is_dir():
            return transcripts_root(f) / name
    return create_project(name, folder_id)


def load_project_settings(project: str) -> dict:
    return _read_json(project_dir(project) / "project.json", DEFAULT_PROJECT_SETTINGS)


def save_project_settings(project: str, data: dict) -> dict:
    data = {k: str(v or "").strip() for k, v in data.items() if k in DEFAULT_PROJECT_SETTINGS}
    style = data.get("style_reference")
    if style and Path(style).expanduser().suffix.lower() not in (".html", ".htm"):
        raise ValueError("Style reference: expected an .html file")   # it is sent to the LLM in full
    merged = {**load_project_settings(project), **data}
    _write_json(project_dir(project) / "project.json", merged)
    return merged


# ── Notes (one file per project, sent to every LLM request) ────────────────

def notes_path(project: str) -> Path:
    return project_dir(project) / "notes.md"


def load_notes(project: str) -> str:
    path = notes_path(project)
    if path.exists():
        return path.read_text(encoding="utf-8")
    legacy = load_project_settings(project).get("notes", "").strip()
    if legacy:  # migrate the old settings field so notes live in one place
        save_notes(project, legacy + "\n")
        save_project_settings(project, {"notes": ""})
        return legacy + "\n"
    return ""


def save_notes(project: str, text: str):
    path = notes_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _clean(t: str) -> str:
    return " ".join(t.split()).replace('"', "'")


def _append_under(project: str, heading: str, heading_line: str, line: str) -> str:
    """Append a line at the end of the '## heading' section of the notes (creating the section)."""
    text = load_notes(project).rstrip("\n")
    lines = text.split("\n") if text else []
    try:
        start = next(i for i, l in enumerate(lines) if l.strip().lower().startswith(heading.lower()))
        end = start + 1
        while end < len(lines) and not lines[end].startswith("#"):
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, line)
    except StopIteration:
        if lines:
            lines.append("")
        lines += [heading_line, line]
    text = "\n".join(lines) + "\n"
    save_notes(project, text)
    return text


def add_correction(project: str, original: str, fixed: str, comment: str = "") -> str:
    """Append '- "original" → "fixed"' under the Corrections heading."""
    line = f'- "{_clean(original)}" → "{_clean(fixed)}"' + (f"  ({_clean(comment)})" if comment.strip() else "")
    return _append_under(project, CORRECTIONS_HEADING, CORRECTIONS_HEADING + " (speech-to-text: heard → meant)", line)


def add_speaker(project: str, quote: str, speaker: str, time: str = "") -> str:
    """Append '- "quote" <-- Speaker' under the Speakers heading."""
    line = f'- "{_clean(quote)}" <-- {_clean(speaker)}' + (f"  (at {time})" if time else "")
    return _append_under(project, SPEAKERS_HEADING, SPEAKERS_HEADING + " (quote <-- who said it)", line)


def known_speakers(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(1).strip() for m in (SPEAKER_NOTE_RE.match(l) for l in text.splitlines()) if m))


def parse_corrections(text: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in (CORRECTION_RE.match(l) for l in text.splitlines()) if m]


# ── Projects & sessions ─────────────────────────────────────────────────────

def list_projects(folder_id: str | None = None) -> list[dict]:
    """Transcripts (the code's projects) of one project folder, or of all of them."""
    out = []
    seen = set()
    for f in load_folders():
        root = transcripts_root(f)
        if not root.exists():
            continue
        for d in root.iterdir():
            if not d.is_dir() or d.name.startswith(".") or d.name in seen:
                continue
            seen.add(d.name)      # a name in two folders: the first one wins (see folder_of)
            if folder_id and f["id"] != folder_id:
                continue
            transcripts = [x for x in (d / "transcripts").glob("transcript_*.txt")
                           if not x.name.endswith(".raw.txt")] if (d / "transcripts").exists() else []
            mtime = max([x.stat().st_mtime for x in transcripts] + [d.stat().st_mtime])
            out.append({"name": d.name, "sessions": len(transcripts), "mtime": mtime, "folder": f["id"]})
    out.sort(key=lambda p: -p["mtime"])
    return out


_TITLE_CACHE: dict[str, tuple[float, str]] = {}
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)


def doc_title(path: Path) -> str:
    """The heading of a Beautified document: its <h1> (else its <title>), as plain text."""
    import html as _html
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    hit = _TITLE_CACHE.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    text = path.read_text(encoding="utf-8", errors="replace")
    m = _H1_RE.search(text) or _TITLE_RE.search(text)
    title = " ".join(_html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).split()) if m else ""
    _TITLE_CACHE[str(path)] = (mtime, title)
    return title


def project_overview(project: str) -> dict:
    """A project for the Manage page: its sessions with their times and Beautified versions,
    and the title of the latest Beautified document."""
    pdir = project_dir(project)
    sessions = []
    for s in list_sessions(project):
        manifest = load_manifest(project, s["sid"])
        versions = []
        for v in manifest["versions"]:
            if v.get("status") != "done" or not v.get("html"):
                continue
            path = session_dir(project, s["sid"]) / v["html"]
            if not path.exists():
                continue
            versions.append({"v": v.get("v"), "mode": v.get("mode") or "", "created": v.get("created") or "",
                             "url": file_url(path), "title": doc_title(path),
                             "docs_url": file_url(v["docs_copy"]) if v.get("docs_copy") and Path(v["docs_copy"]).exists() else None})
        sessions.append({k: s[k] for k in ("sid", "date", "start", "end", "lines")} | {"versions": versions})
    latest = max((v | {"sid": s["sid"]} for s in sessions for v in s["versions"]),
                 key=lambda v: (v["created"], v["sid"]), default=None)
    dates = sorted(s["date"] for s in sessions if s["date"])
    return {"name": project, "url": file_url(pdir), "sessions": sessions, "folder": folder_of(project)["id"],
            "title": latest["title"] if latest else "", "title_url": latest["url"] if latest else None,
            "first": dates[0] if dates else "", "last": dates[-1] if dates else "",
            "mtime": pdir.stat().st_mtime if pdir.exists() else 0}


_TEXT_SUFFIXES = {".json", ".jsonl", ".txt", ".md", ".log"}


def rename_project(old: str, new: str) -> str:
    """Rename a project folder. Transcripts, manifests and frame lists keep absolute paths of
    screenshots and frames, so those are rewritten to the new folder too."""
    old, new = safe_name(old), safe_name(new)
    src = project_dir(old)
    dst = src.parent / new
    if not src.is_dir():
        raise ValueError("No such project")
    if new == old:
        return new
    if new.lower() != old.lower() and any((transcripts_root(f) / new).exists() for f in load_folders()):
        raise ValueError(f"A transcript named “{new}” already exists")    # a case-only rename is the same folder on macOS
    tmp = src.with_name(f".rename-{old}-{int(time.time())}")
    src.rename(tmp)    # via a temporary name, so a case-only rename works on case-insensitive disks
    try:
        tmp.rename(dst)
    except OSError:
        tmp.rename(src)
        raise
    prefixes = {f"{p}{os.sep}": f"{q}{os.sep}" for p, q in ((src, dst), (src.resolve(), dst.resolve()))}
    for f in dst.rglob("*"):
        if f.suffix.lower() not in _TEXT_SUFFIXES or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        out = text
        for a, b in prefixes.items():
            out = out.replace(a, b)
            if os.sep == "\\":     # JSON escapes backslashes
                out = out.replace(json.dumps(a)[1:-1], json.dumps(b)[1:-1])
        if out != text:
            f.write_text(out, encoding="utf-8")
    if load_settings().get("last_project") == old:
        save_settings({"last_project": new})
    return new


def trash_project(project: str) -> Path:
    """Move a project folder to the system Trash (macOS) or to .webui/trash/, never delete it outright."""
    project = safe_name(project)
    src = project_dir(project)
    if not src.is_dir():
        raise ValueError("No such project")
    trash = Path.home() / ".Trash"
    if sys.platform != "darwin" or not trash.is_dir():
        trash = WEBUI_DIR / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    dst = trash / project
    if dst.exists():
        dst = trash / f"{project} {datetime.now().strftime('%Y-%m-%d %H.%M.%S')}"
    import shutil
    shutil.move(str(src), str(dst))
    if load_settings().get("last_project") == project:
        save_settings({"last_project": ""})
    return dst


def transcript_path(project: str, sid: str) -> Path:
    return project_dir(project) / "transcripts" / f"transcript_{safe_name(sid)}.txt"


def session_dir(project: str, sid: str) -> Path:
    return project_dir(project) / "sessions" / safe_name(sid)


def sid_datetime(sid: str) -> datetime | None:
    try:
        return datetime.strptime(sid, "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def list_sessions(project: str) -> list[dict]:
    tdir = project_dir(project) / "transcripts"
    out = []
    if not tdir.exists():
        return out
    for f in tdir.glob("transcript_*.txt"):
        if f.name.endswith(".raw.txt"):
            continue
        sid = f.stem[len("transcript_"):]
        dt = sid_datetime(sid)
        text = f.read_text(encoding="utf-8", errors="replace")
        times = [m.group(1) for m in (LINE_RE.match(l) for l in text.splitlines()) if m]
        manifest = load_manifest(project, sid)
        latest = latest_version(manifest)
        out.append({
            "sid": sid,
            "date": dt.strftime("%Y-%m-%d") if dt else "",
            "start": times[0] if times else (dt.strftime("%H:%M:%S") if dt else ""),
            "end": times[-1] if times else "",
            "lines": len(times),
            "size": f.stat().st_size,
            "diarized": f.with_suffix(".raw.txt").exists(),
            "versions": len([v for v in manifest["versions"] if v.get("status") == "done"]),
            "final": bool(latest and latest.get("mode") == "final"),
            "mtime": f.stat().st_mtime,
        })
    out.sort(key=lambda s: s["sid"], reverse=True)
    return out


# ── Transcript parsing ──────────────────────────────────────────────────────

def parse_transcript(text: str) -> list[dict]:
    """Parse transcript lines into entries. Unprefixed lines (multi-line
    selections) are appended to the previous entry."""
    entries: list[dict] = []
    for raw in text.splitlines():
        m = LINE_RE.match(raw)
        if not m:
            if entries and raw.strip():
                entries[-1]["text"] += "\n" + raw
            continue
        time, body = m.group(1), m.group(2).rstrip()
        entry = {"time": time, "kind": "speech", "speaker": None, "text": body}
        sm = SPEAKER_RE.match(body)
        cm = CHANNEL_RE.match(body)
        if sm:
            entry["speaker"] = int(sm.group(1))
            entry["text"] = sm.group(2)
        elif cm:
            entry["speaker"] = cm.group(1)
            entry["text"] = cm.group(2)
        elif NAMED_RE.match(body) and not body.startswith(("[screenshot: ", "[selection: ")):
            nm = NAMED_RE.match(body)
            entry["speaker"] = nm.group(1).strip()
            entry["text"] = nm.group(2)
        elif SHOT_RE.match(body):
            entry["kind"] = "screenshot"
            entry["path"] = SHOT_RE.match(body).group(1)
            entry["text"] = ""
        elif body.startswith("[selection: "):
            entry["kind"] = "selection"
            entry["text"] = body[len("[selection: "):]
        entries.append(entry)
    for e in entries:
        if e["kind"] == "selection" and e["text"].endswith("]"):
            e["text"] = e["text"][:-1]
        e["key"] = line_key(e)
    return entries


def line_key(e: dict) -> str:
    """Stable id of a transcript line for hiding: time + text hash (screenshots: file name)."""
    if e.get("kind") == "screenshot":
        return Path(e.get("path", "")).name
    return f'{e["time"]}|{hashlib.sha1(e.get("text", "").strip().encode("utf-8")).hexdigest()[:10]}'


def shot_time(path: str) -> str:
    m = SHOT_NAME_RE.search(Path(path).name)
    if not m:
        return ""
    t = m.group(2)
    return f"{t[:2]}:{t[2:4]}:{t[4:6]}"


def file_url(path: str | Path) -> str | None:
    """/files/<transcript>/<path inside it> (server.py finds the transcript's folder by name)."""
    p = Path(path).resolve()
    for f in load_folders():
        try:
            rel = p.relative_to(transcripts_root(f).resolve())
        except ValueError:
            continue
        return "/files/" + rel.as_posix()
    return None


def files_path(url_path: str) -> Path | None:
    """The file behind a /files/ URL path (without the /files/ prefix); None outside any transcript."""
    parts = [x for x in url_path.split("/") if x]
    if not parts:
        return None
    try:
        pdir = project_dir(parts[0]).resolve()
    except ValueError:
        return None
    p = pdir.joinpath(*parts[1:]).resolve()
    return p if p == pdir or p.is_relative_to(pdir) else None


# ── Alternative recognitions (main.py --extra-engines) ──────────────────────

def alt_dir(project: str) -> Path:
    return project_dir(project) / "transcripts" / "alt"


def alt_transcripts(project: str, sid: str) -> list[Path]:
    """Other engines' transcripts of the same session: transcripts/alt/<sid>.<engine>.txt."""
    d = alt_dir(project)
    return sorted(p for p in d.glob(f"{safe_name(sid)}.*.txt") if p.stat().st_size) if d.is_dir() else []


def screenshot_info(path: str, manifest: dict | None = None) -> dict:
    p = Path(path)
    txt = p.with_suffix(".txt")
    info = {
        "path": str(p),
        "name": p.name,
        "time": shot_time(path),
        "url": file_url(p),
        "exists": p.exists(),
        "captured": True,
        "logged": True,
        "ocr": txt.exists(),
        "ocr_chars": txt.stat().st_size if txt.exists() else 0,
        "described": p.with_suffix(".desc.md").exists(),
        "beautified": None,     # version number that included it
        "in_doc": False,        # referenced by that version's HTML
    }
    if manifest:
        for v in manifest["versions"]:
            if v.get("status") == "done" and p.name in v.get("screenshots", []):
                info["beautified"] = v["v"]
                info["in_doc"] = p.name in v.get("referenced", [])
    return info


def drop_deleted_screenshots(text: str) -> str:
    """Remove [screenshot: …] lines whose image was deleted (moved to .trash)."""
    out = []
    for line in text.splitlines(keepends=True):
        m = LINE_RE.match(line.rstrip("\n"))
        if m:
            sm = SHOT_RE.match(m.group(2).rstrip())
            if sm and not Path(sm.group(1)).exists():
                continue
        out.append(line)
    return "".join(out)


def read_transcript(project: str, sid: str) -> str:
    path = transcript_path(project, sid)
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    return drop_deleted_screenshots(text)


def delete_screenshot(project: str, path: str) -> Path:
    """Move a screenshot (and its OCR text) into screenshots/.trash/."""
    shots = (project_dir(project) / "screenshots").resolve()
    p = Path(path).resolve()
    if p.parent != shots or not p.name.startswith("screenshot_") or p.suffix != ".png":
        raise ValueError("Not a screenshot of this project")
    trash = shots / ".trash"
    trash.mkdir(exist_ok=True)
    for f in (p, p.with_suffix(".txt")):
        if f.exists():
            f.replace(trash / f.name)
    return trash / p.name


# ── Auto frames + visibility ────────────────────────────────────────────────
# Lines, screenshots and auto frames can be hidden ("not needed") in the UI. The transcript
# itself is never changed: hidden items live in sessions/<sid>/visibility.json and are left
# out of what Beautify gets. Visible auto frames are added to it as screenshots.

def frames_dir(project: str, sid: str) -> Path:
    return project_dir(project) / "frames" / safe_name(sid)


def load_scenes(project: str, sid: str) -> list[dict]:
    p = frames_dir(project, sid) / "scenes.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))["scenes"]
    except Exception:
        return []


def visibility_path(project: str, sid: str) -> Path:
    return session_dir(project, sid) / "visibility.json"


def load_visibility(project: str, sid: str) -> dict:
    v = _read_json(visibility_path(project, sid), {"lines": [], "shots": [], "frames": []})
    return {"lines": list(v.get("lines", [])), "shots": list(v.get("shots", [])),
            "frames": [int(x) for x in v.get("frames", [])]}


def save_visibility(project: str, sid: str, vis: dict) -> dict:
    vis = {"lines": sorted(set(vis["lines"])), "shots": sorted(set(vis["shots"])),
           "frames": sorted({int(x) for x in vis["frames"]})}
    _write_json(visibility_path(project, sid), vis)
    return vis


def set_hidden(project: str, sid: str, kind: str, key, hidden: bool) -> dict:
    field = {"line": "lines", "shot": "shots", "frame": "frames"}[kind]
    vis = load_visibility(project, sid)
    key = int(key) if kind == "frame" else str(key)
    items = set(vis[field])
    if hidden:
        items.add(key)
    else:
        items.discard(key)
    vis[field] = list(items)
    return save_visibility(project, sid, vis)


def set_hidden_many(project: str, sid: str, kind: str, keys: list, hidden: bool) -> tuple[dict, list]:
    """Hide/show several items; returns (visibility, keys whose state actually changed)."""
    field = {"line": "lines", "shot": "shots", "frame": "frames"}[kind]
    vis = load_visibility(project, sid)
    items = set(vis[field])
    keys = [int(k) if kind == "frame" else str(k) for k in keys]
    changed = [k for k in keys if (k in items) != hidden]
    items = items | set(keys) if hidden else items - set(keys)
    vis[field] = list(items)
    return save_visibility(project, sid, vis), changed


def frame_groups(scenes: list[dict]) -> list[dict]:
    """One entry per distinct image: revisits (same_as) are folded into their original."""
    groups = {s["id"]: {**s, "shows": [[s["wall_start"], s["wall_end"]]]} for s in scenes if not s.get("same_as")}
    for s in scenes:
        g = groups.get(s.get("same_as"))
        if g:
            g["shows"].append([s["wall_start"], s["wall_end"]])
    return list(groups.values())


def visible_frames(project: str, sid: str) -> list[dict]:
    """Auto frames not hidden in the UI, in time order: {id, path, time, title, first_path}
    (path = the state shown last)."""
    hidden = set(load_visibility(project, sid)["frames"])
    out = []
    for g in sorted(frame_groups(load_scenes(project, sid)), key=lambda g: g["wall_start"]):
        path = g.get("last_path") or g["path"]
        if g["id"] in hidden or not Path(path).exists():
            continue
        out.append({"id": g["id"], "path": path, "time": g["wall_start"][11:19],
                    "title": g.get("title") or g.get("caption") or "", "first_path": g["path"]})
    return out


def beautify_text(project: str, sid: str, frames: bool = True) -> str:
    """The transcript as Beautify should see it: hidden lines and screenshots removed,
    visible auto frames (unless frames=False) inserted as "[HH:MM:SS] [screenshot: path]" at their time."""
    vis = load_visibility(project, sid)
    hidden_lines, hidden_shots = set(vis["lines"]), set(vis["shots"])
    blocks: list[tuple[str, str]] = []   # (time, text incl. continuation lines)
    for raw in read_transcript(project, sid).splitlines():
        m = LINE_RE.match(raw)
        if m:
            blocks.append((m.group(1), raw))
        elif blocks:
            blocks[-1] = (blocks[-1][0], blocks[-1][1] + "\n" + raw)
    kept = []
    for t, text in blocks:
        e = parse_transcript(text)
        e = e[0] if e else None
        if e and (e["key"] in hidden_lines or (e["kind"] == "screenshot" and e["key"] in hidden_shots)):
            continue
        kept.append((t, text))
    for f in reversed(visible_frames(project, sid) if frames else []):
        t, path = f["time"], f["path"]
        pos = next((i for i, (bt, _) in enumerate(kept) if bt > t), len(kept))
        kept.insert(pos, (t, f"[{t}] [screenshot: {path}]"))
    return "".join(text + "\n" for _, text in kept)


# ── The user's own comments on a session: kept apart from the transcript (Summary, facts and
# the Beautify model never see them); Beautify puts them into the document as callouts. ──

def comments_path(project: str, sid: str) -> Path:
    return session_dir(project, sid) / "comments.json"


def load_comments(project: str, sid: str) -> list[dict]:
    items = _read_json(comments_path(project, sid), {"comments": []})["comments"]
    return sorted((c for c in items if isinstance(c, dict) and c.get("id") and c.get("text")),
                  key=lambda c: (c.get("time") or "", c.get("created") or ""))


def _save_comments(project: str, sid: str, items: list[dict]) -> list[dict]:
    _write_json(comments_path(project, sid), {"comments": items})
    return load_comments(project, sid)


def add_comment(project: str, sid: str, text: str, time: str = "", quote: str = "") -> list[dict]:
    text = text.strip()
    if not text:
        raise ValueError("The comment is empty")
    if time and not re.fullmatch(r"\d{2}:\d{2}:\d{2}", time):
        raise ValueError("Bad time")
    now = datetime.now().isoformat(timespec="seconds")
    item = {"id": hashlib.sha1(f"{now}{time}{text}{time_ns()}".encode()).hexdigest()[:10],
            "time": time, "quote": re.sub(r"\s+", " ", quote).strip()[:400], "text": text,
            "created": now, "updated": now}
    return _save_comments(project, sid, load_comments(project, sid) + [item])


def update_comment(project: str, sid: str, cid: str, text: str) -> list[dict]:
    """New text for a comment; an empty text deletes it."""
    items = load_comments(project, sid)
    if not any(c["id"] == cid for c in items):
        raise ValueError("No such comment")
    text = text.strip()
    if not text:
        return _save_comments(project, sid, [c for c in items if c["id"] != cid])
    now = datetime.now().isoformat(timespec="seconds")
    return _save_comments(project, sid, [{**c, "text": text, "updated": now} if c["id"] == cid else c for c in items])


def load_session(project: str, sid: str) -> dict:
    path = transcript_path(project, sid)
    entries = parse_transcript(read_transcript(project, sid))
    manifest = load_manifest(project, sid)
    shots = [screenshot_info(e["path"], manifest) for e in entries if e["kind"] == "screenshot"]
    return {
        "project": project,
        "sid": sid,
        "transcript_path": str(path),
        "entries": entries,
        "screenshots": shots,
        "diarized": path.with_suffix(".raw.txt").exists(),
        "manifest": public_manifest(project, sid, manifest),
        "visibility": load_visibility(project, sid),
        "comments": load_comments(project, sid),
    }


# ── Beautify manifest ───────────────────────────────────────────────────────

def load_manifest(project: str, sid: str) -> dict:
    return _read_json(session_dir(project, sid) / "manifest.json", {"versions": []})


def save_manifest(project: str, sid: str, manifest: dict):
    _write_json(session_dir(project, sid) / "manifest.json", manifest)


def latest_version(manifest: dict, lang: str | None = None) -> dict | None:
    """The newest done version; with lang, the newest in that output language ("" = the speech's own)."""
    done = [v for v in manifest["versions"] if v.get("status") == "done"
            and (lang is None or v.get("lang", "") == lang)]
    return done[-1] if done else None


def public_manifest(project: str, sid: str, manifest: dict) -> dict:
    versions = []
    for v in manifest["versions"]:
        v = dict(v)
        if v.get("html"):
            v["url"] = file_url(session_dir(project, sid) / v["html"])
        if v.get("docs_copy"):
            v["docs_url"] = file_url(v["docs_copy"])
        for k in ("log", "prompt_file"):
            if v.get(k) and (session_dir(project, sid) / v[k]).exists():
                v[k + "_url"] = file_url(session_dir(project, sid) / v[k])
        v["frame_count"] = len(v.pop("frames", None) or [])   # the list is for insert_frames only
        versions.append(v)
    return {"versions": versions}
