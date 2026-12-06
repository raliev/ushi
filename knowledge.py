"""Facts, summaries and project knowledge.

Per session (sessions/<sid>/ of a transcript):
  facts.md     who said what, when and in what context: one entry per fact, with tags (Extract facts)
  summary.md   a short summary of the session (Generate only summary)
  insights.json  when each was made, and from what (to tell when it is out of date)

Per project folder, <folder>/ushi/knowledge/ (see sessions.py) - every Beautify in the project reads
all of it:
  notes.md               the project's notes: corrections and who's who for all its transcripts
                         (Notes → "Send to project knowledge"); new transcripts start with a copy
  <transcript>.facts.md  the facts of all sessions of one transcript, put together
  anything else          files the user puts there (Markdown / text)

Extract facts on the Projects page visits the transcripts whose sessions have no facts yet (or
out-of-date ones: new speech, a new Beautified version) and rebuilds their knowledge file; a file
edited by hand there is left alone unless asked to. The prompts are editable per project folder
(<folder>/ushi/prompts/<name>.txt), on the prompts page.

  python knowledge.py <folder id> [--force T ...]           # extract a project's facts
  python knowledge.py --session <transcript> <sid> facts|summary
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import claude_cli
import llm_api
import sessions as S

STATE_FILE = ".extracted.json"
TEXT_SUFFIXES = (".md", ".txt")
CHUNK_CHARS = 120_000            # source text per model call; a longer session is done in parts
MAX_CONTEXT_CHARS = 120_000      # knowledge sent inline to an API model (Beautify)
KINDS = ("facts", "summary")

TYPE_TAGS = ("as-is-fact", "pain-point", "requirement", "decision", "constraint", "metric", "feedback",
             "action-item", "open-question", "idea")

FACTS_PROMPT = """\
Extract the facts from the recorded session below into a Markdown fact sheet. Its purpose: anyone can later \
find out quickly WHO said WHAT, WHEN and in WHAT CONTEXT, without going back to the recording. The sheet joins \
the knowledge base of the project "{folder}": people search it by speaker, topic and tag, and other recordings \
are compared with it.

Session: transcript "{transcript}", {date}, {time_range}.
{part_note}
## Who is who
Name people as the notes, the project knowledge and the session itself tell (introductions, how people \
address each other, meeting account names). If the notes say who "we" are (the team that records), our \
team's questions, proposals and hypotheses are not facts on their own: put them into "Context", and record \
what the OTHER side answered, confirmed, corrected or rejected. If nothing says who "we" are, treat all \
speakers alike.

## Format (follow it exactly: a program reads it)
---
title: "<meeting title>"
date: "<YYYY-MM-DD or unknown>"
transcript: "{transcript}"
session: "{sid}"
recording: "<named-speakers | diarized | single-mic>"
participants:
  - name: "<Name>"
    org: "<organization, or unknown>"
    role: "<role, or unknown>"
tags_used: ["type/...", "topic/..."]
facts_count: <N>
---

# <Meeting title>

## Overview
- **Topics:** <the main topics, comma-separated>
- **Key takeaways:**
  - <the most important points, decisions and numbers>
- **Transcription notes:** <speech-to-text errors you corrected, passages that were unclear>

## 1. <Topic>

### [F01] <Short self-contained title>
- **Speaker:** <Name> (<organization>)
- **Timestamp:** `HH:MM:SS` or `HH:MM:SS–HH:MM:SS` (several ranges separated by commas)
- **Context:** <the question or situation that led to it and who raised it; `[Implied]` if the speaker raised it unprompted>
- **Statement:** <what was said, complete and self-contained: every number, name, rule, exception and workaround>
- **Quote:** *"<the key sentence, verbatim>"*
- **Tags:** `#type/...` `#topic/...`

## Open items
| ID | Owner | Item | Timestamp |
|---|---|---|---|
| F07 | <Name> | <what was promised, or the question left open> | `HH:MM:SS` |

## Rules
- Number the facts F01, F02, … in order; facts_count is their number. Quote is optional.
- One fact is one idea (a requirement, a pain point, a decision, a number…). A speaker's explanation spread \
over several short turns is one fact with a time range; different ideas are different facts.
- Keep every number, date, name, system and term exactly. Fix obvious speech-to-text errors only where the \
context makes them certain (list them in Transcription notes); keep a doubtful word as heard, marked [?].
- Nothing invented: only what was said or shown. Leave out small talk and logistics.
- Tags: at least one #type/ tag from: {type_tags}; plus #topic/<short-kebab-name> tags for what the fact is \
about (systems, products, processes, areas, places). Reuse the tags the project already uses where they fit, \
and make new ones only when needed:
{known_tags}
- Write in the language of the speech; quotes stay verbatim.
Reply with the Markdown only.

## Notes (authoritative for names and terms)
{notes}

## Source
{text}
"""

SUMMARY_PROMPT = """\
Write a summary of the recorded session below, in Markdown, in the language of the speech.

Session: transcript "{transcript}", {date}, {time_range}.
{part_note}
# <Meeting title>
**Date:** <date> · **Participants:** <Name (role, organization)>, …

## In short
<two to four sentences: what it was about and how it ended>

## Agreed and decided
- <decision or agreement> - <who>

## Discussed
- <topic>: <the gist, a line or two>

## New and important
- <surprises, risks, numbers, changed positions>

## Who said what
- **<Name>**: <their main points and positions>

## Next steps
- **<Who>** - <what> - <by when, if said>

## Open questions
- <question>

Leave out a section that would be empty. Only what was actually said; no filler. Use the notes for names \
and terms. Reply with the Markdown only.

## Notes
{notes}

## Source
{text}
"""

FRAME_PICK_PROMPT = """\
The images below are contact sheets of {count} frames captured from the screen during the recording \
"{transcript}": the frames are numbered 1 to {last} in the order they were shown (the red number in the \
corner of each), on {sheets} sheet(s), left to right, top to bottom.

They will illustrate a written version of the recording, and the reader wants each thing shown once. \
Name the frames to REMOVE:
- duplicates: the same slide, page or picture again, also with a pointer, a highlight or a tooltip over it;
- intermediate steps: when a slide, diagram, table or page is built up step by step (lines, arrows, \
numbers added one after another), keep only the most complete step, usually the last one;
- frames with nothing useful: empty or nearly empty screens, transitions, a person on camera with \
nothing else.
Keep every frame that shows something new: another slide, other text, other numbers, another diagram. \
When unsure, keep it.

Shown at (frame: time):
{times}

Answer with JSON only: {"remove": [numbers]}
"""

MERGE_SUMMARY = """\
The session was long, so it was summarized in parts. Merge these partial summaries into ONE summary in the \
same format and language: one title, one list per section, no repetitions, keep every decision, number, \
name and next step.

{text}
"""

TEMPLATES = {
    "facts": {
        "title": "Extract facts", "default": FACTS_PROMPT,
        "help": "Who said what, when and in what context: the Facts tab of a session and the project knowledge.",
        "placeholders": {
            "folder": "project name", "transcript": "transcript name", "sid": "session id",
            "date": "session date", "time_range": "first–last time of the session",
            "part_note": "for a long session: which part this is (empty otherwise)",
            "type_tags": "the #type/ tags", "known_tags": "tags already used in the project, most used first",
            "notes": "the transcript's notes", "text": "the source: the Beautified document as text, else the transcript",
        },
    },
    "summary": {
        "title": "Summary", "default": SUMMARY_PROMPT,
        "help": "Generate only summary: the Summary tab of a session.",
        "placeholders": {
            "transcript": "transcript name", "date": "session date", "time_range": "first–last time",
            "part_note": "for a long session: which part this is (empty otherwise)",
            "notes": "the transcript's notes", "text": "the source: the Beautified document as text, else the transcript",
        },
    },
    "frame_pick": {
        "title": "Key frames", "default": FRAME_PICK_PROMPT,
        "help": "Frames → Choose key frames → Ask the vision model, and the batch's “Key frames: vision AI”: "
                "which auto frames repeat others. The frames go to the model as numbered contact sheets.",
        "placeholders": {
            "transcript": "transcript name", "count": "how many frames", "last": "the last frame's number",
            "sheets": "how many contact sheets", "times": "“number: time” of every frame, one a line",
        },
    },
}
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def fill(template: str, **values) -> str:
    return PLACEHOLDER_RE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), template)


# ── Prompts (per project folder) ─────────────────────────────────────────────

def prompts_dir(folder: dict) -> Path:
    return S.ushi_dir(folder) / "prompts"


def load_prompt(folder: dict, name: str) -> str:
    p = prompts_dir(folder) / f"{name}.txt"
    return p.read_text(encoding="utf-8") if p.is_file() else TEMPLATES[name]["default"]


def save_prompt(folder: dict, name: str, text: str | None):
    """The project's own version; None (or the default text) goes back to the default."""
    if name not in TEMPLATES:
        raise ValueError(f"Unknown prompt: {name}")
    p = prompts_dir(folder) / f"{name}.txt"
    if text is None or text.strip() == TEMPLATES[name]["default"].strip():
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def prompts_payload(folder: dict) -> list[dict]:
    """Same shape as beautify.prompts_payload (the prompts page shows both)."""
    out = []
    for name, t in TEMPLATES.items():
        text = load_prompt(folder, name)
        used = set(PLACEHOLDER_RE.findall(text))
        out.append({"name": name, "title": t["title"], "help": t["help"], "default": t["default"], "text": text,
                    "custom": (prompts_dir(folder) / f"{name}.txt").is_file(), "placeholders": t["placeholders"],
                    "missing": [k for k in t["placeholders"] if k not in used and f"{{{k}}}" in t["default"]]})
    return out


# ── Knowledge files ──────────────────────────────────────────────────────────

def _safe_file(folder: dict, name: str) -> Path:
    name = (name or "").strip()
    if (not name or "/" in name or "\\" in name or name.startswith(".")
            or Path(name).suffix.lower() not in TEXT_SUFFIXES):
        raise ValueError(f"Invalid file name: {name!r} (a .md or .txt file in the knowledge folder)")
    return S.knowledge_dir(folder) / name


def list_files(folder: dict) -> list[dict]:
    d = S.knowledge_dir(folder)
    state = load_state(folder)
    owners = {v.get("file"): k for k, v in state.items()}
    out = []
    for p in sorted(d.glob("*")) if d.is_dir() else []:
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        st = p.stat()
        project = owners.get(p.name)
        out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                    "kind": "notes" if p.name == "notes.md" else "facts" if project else "file",
                    "transcript": project or "",
                    "edited": bool(project and abs(st.st_mtime - state[project].get("mtime", 0)) > 1)})
    out.sort(key=lambda f: (f["kind"] != "notes", f["kind"] != "facts", f["name"].lower()))
    return out


def read_file(folder: dict, name: str) -> str:
    p = _safe_file(folder, name)
    if not p.is_file():
        raise ValueError(f"No such file: {name}")
    return p.read_text(encoding="utf-8", errors="replace")


def write_file(folder: dict, name: str, text: str) -> Path:
    p = _safe_file(folder, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return p


def delete_file(folder: dict, name: str):
    p = _safe_file(folder, name)
    if not p.is_file():
        raise ValueError(f"No such file: {name}")
    p.unlink()
    state = load_state(folder)
    for k in [k for k, v in state.items() if v.get("file") == name]:
        state.pop(k)      # rebuilt from the sessions' facts on the next Extract facts
    save_state(folder, state)


def context_files(folder: dict, exclude_project: str = "") -> list[Path]:
    """The knowledge files Beautify reads, without the facts of the transcript being beautified
    (they were made from it: comparing with them would make everything look confirmed)."""
    d = S.knowledge_dir(folder)
    if not d.is_dir():
        return []
    own = load_state(folder).get(exclude_project, {}).get("file", facts_name(exclude_project)) if exclude_project else None
    return [p for p in sorted(d.glob("*")) if p.is_file() and not p.name.startswith(".")
            and p.suffix.lower() in TEXT_SUFFIXES and p.name != own and p.stat().st_size]


def context_text(files: list[Path], limit: int = MAX_CONTEXT_CHARS) -> str:
    """The files' contents for an API prompt, cut at `limit` characters in all."""
    out, used = [], 0
    for p in files:
        body = p.read_text(encoding="utf-8", errors="replace").strip()
        if used + len(body) > limit:
            body = body[:max(0, limit - used)] + "\n[… cut: the knowledge base is longer]"
        out.append(f"--- {p.name} ---\n{body}")
        used += len(body)
        if used >= limit:
            break
    return "\n\n".join(out)


def known_tags(folder: dict, limit: int = 80) -> list[str]:
    """Tags already used in the project's facts, most used first (so new facts reuse them)."""
    counts: Counter = Counter()
    d = S.knowledge_dir(folder)
    for p in d.glob("*.facts.md") if d.is_dir() else []:
        counts.update(re.findall(r"#((?:type|topic)/[a-z0-9][a-z0-9._-]*)", p.read_text(encoding="utf-8", errors="replace")))
    return [t for t, _ in counts.most_common(limit) if not t.startswith("type/")]


# ── Project notes ────────────────────────────────────────────────────────────

def merge_notes(folder: dict, text: str) -> tuple[str, int]:
    """Add notes lines to the project's notes.md, each under the same '#' heading it has in the
    source (the heading is created when missing); lines already there are skipped.
    Returns (the new notes, number of lines added)."""
    path = S.folder_notes_path(folder)
    have = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = have.rstrip("\n").split("\n") if have.strip() else []
    present = {l.strip() for l in lines if l.strip()}
    added = 0
    heading = None
    key = lambda h: re.sub(r"\s*\(.*\)\s*$", "", h.strip()).lower()
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("#"):
            heading = line.strip()
            continue
        if not line.strip() or line.strip() in present:
            continue
        if heading:
            at = next((i for i, l in enumerate(lines) if l.strip().startswith("#") and key(l) == key(heading)), None)
            if at is None:
                if lines:
                    lines.append("")
                lines += [heading, line]
            else:
                end = at + 1
                while end < len(lines) and not lines[end].lstrip().startswith("#"):
                    end += 1
                while end > at + 1 and not lines[end - 1].strip():
                    end -= 1
                lines.insert(end, line)
        else:
            # Lines before any heading go before the first heading
            first = next((i for i, l in enumerate(lines) if l.lstrip().startswith("#")), len(lines))
            while first > 0 and not lines[first - 1].strip():
                first -= 1
            lines.insert(first, line)
        present.add(line.strip())
        added += 1
    out = "\n".join(lines).strip("\n") + "\n" if lines else ""
    if added:
        write_file(folder, "notes.md", out)
    return out, added


# ── Session facts and summary ────────────────────────────────────────────────

def insight_path(project: str, sid: str, kind: str) -> Path:
    if kind not in KINDS:
        raise ValueError(f"Unknown kind: {kind}")
    return S.session_dir(project, sid) / f"{kind}.md"


def _meta_path(project: str, sid: str) -> Path:
    return S.session_dir(project, sid) / "insights.json"


def session_signature(project: str, sid: str) -> str:
    """Changes when the session gets new speech or a new Beautified version."""
    lines = sum(1 for l in S.read_transcript(project, sid).splitlines() if S.LINE_RE.match(l))
    latest = S.latest_version(S.load_manifest(project, sid))
    return f"{lines}:{latest['v'] if latest else 0}"


def session_insights(project: str, sid: str) -> dict:
    """{facts: {at, stale, count, url} | None, summary: {...} | None}"""
    meta = S._read_json(_meta_path(project, sid), {})
    sig = None
    out = {}
    for kind in KINDS:
        p = insight_path(project, sid, kind)
        if not p.is_file():
            out[kind] = None
            continue
        m = meta.get(kind) or {}
        if sig is None:
            sig = session_signature(project, sid)
        text = p.read_text(encoding="utf-8", errors="replace")
        out[kind] = {"at": m.get("at", ""), "stale": m.get("sig") != sig, "edited": bool(m.get("edited")),
                     "model": m.get("model", ""), "url": S.file_url(p), "size": len(text),
                     "count": len(FACT_RE.findall(text)) if kind == "facts" else None}
    return out


def read_insight(project: str, sid: str, kind: str) -> str:
    p = insight_path(project, sid, kind)
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""


def write_insight(project: str, sid: str, kind: str, text: str, by_hand: bool = True):
    p = insight_path(project, sid, kind)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text.rstrip() + "\n", encoding="utf-8")
    meta = S._read_json(_meta_path(project, sid), {})
    m = meta.setdefault(kind, {})
    if by_hand:
        m["edited"] = True
    S._write_json(_meta_path(project, sid), meta)
    if kind == "facts":
        rebuild_knowledge(project)


def delete_insight(project: str, sid: str, kind: str):
    insight_path(project, sid, kind).unlink(missing_ok=True)
    meta = S._read_json(_meta_path(project, sid), {})
    meta.pop(kind, None)
    S._write_json(_meta_path(project, sid), meta)
    if kind == "facts":
        rebuild_knowledge(project)


def html_to_text(html: str) -> str:
    """A Beautified document as plain text: sections, speaker turns with times, callouts."""
    html = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", "", html)
    html = re.sub(r"(?is)<figure\b.*?</figure>", "", html)          # screenshots: their captions are noise here
    html = re.sub(r"(?i)<br\s*/?>", "\n", html)
    html = re.sub(r"(?i)</(p|div|li|h[1-6]|aside|section|header|footer|tr)>", "\n", html)
    html = re.sub(r"(?i)<(li)\b[^>]*>", "- ", html)
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", html))
    lines = [" ".join(l.split()) for l in text.splitlines()]
    return "\n".join(l for l in lines if l)


def session_source(project: str, sid: str) -> tuple[str, str]:
    """(text, what it is): the latest Beautified version as text when there is one (speakers named,
    terms corrected, frames described), else the transcript."""
    latest = S.latest_version(S.load_manifest(project, sid))
    doc = S.session_dir(project, sid) / latest["html"] if latest and latest.get("html") else None
    if doc and doc.is_file():
        return html_to_text(doc.read_text(encoding="utf-8", errors="replace")), f"Beautified document v{latest['v']}"
    return S.beautify_text(project, sid, frames=False), "speech-to-text transcript"


def _split(text: str, budget: int = CHUNK_CHARS) -> list[str]:
    if len(text) <= budget * 1.2:
        return [text]
    parts, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > budget and cur:
            parts.append(cur)
            cur = ""
        cur += line
    if cur:
        parts.append(cur)
    return parts


def _ask(prompt: str, settings: dict) -> str:
    """One text reply from the Beautify engine (Claude Code without tools, or the API)."""
    if settings.get("beautify_engine") == "api":
        return llm_api.stream(llm_api.config(settings), [{"role": "user", "content": prompt}])
    exe = claude_cli.claude_binary()
    if not exe:
        raise RuntimeError("Claude Code CLI ('claude') not found in PATH")
    r = subprocess.run([exe, "-p", "--output-format", "text", "--model", settings.get("beautify_model") or "opus",
                        "--tools", ""], input=prompt, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=str(S.DATA_ROOT), timeout=1800)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or f"claude exit code {r.returncode}")
    return r.stdout


def _model(settings: dict) -> str:
    return llm_api.config(settings)["model"] if settings.get("beautify_engine") == "api" else settings.get("beautify_model") or "opus"


def _strip_fences(text: str) -> str:
    text = text.strip()
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", text, re.S)
    return m.group(1).strip() if m else text


FACT_RE = re.compile(r"^### \[F(\d+)\]", re.M)
TAG_RE = re.compile(r"#((?:[a-z]+)/[a-z0-9][a-z0-9._-]*)")
FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n?", re.S)


def tidy_facts(md: str) -> str:
    """Make the sheet consistent whatever the model did: facts numbered F01… in order, and
    facts_count / tags_used in the front matter matching the body."""
    n = [0]
    ids: dict[str, str] = {}

    def renum(m):
        n[0] += 1
        ids.setdefault(f"F{int(m.group(1)):02d}", f"F{n[0]:02d}")
        return f"### [F{n[0]:02d}]"
    body_start = FRONT_RE.match(md).end() if FRONT_RE.match(md) else 0
    head, body = md[:body_start], FACT_RE.sub(renum, md[body_start:])
    # Open items point at facts by id
    body = re.sub(r"(?m)^\|\s*F(\d+)\s*\|", lambda m: f"| {ids.get(f'F{int(m.group(1)):02d}', m.group(0)[1:-1].strip())} |", body)
    tags = sorted(set(TAG_RE.findall(body)))
    if head:
        fm = head[4:].rsplit("\n---", 1)[0]
        fm = re.sub(r"(?m)^facts_count:.*$", f"facts_count: {n[0]}", fm) if "facts_count:" in fm else fm + f"\nfacts_count: {n[0]}"
        tags_yaml = "tags_used: [" + ", ".join(f'"{t}"' for t in tags) + "]"
        fm = re.sub(r"(?ms)^tags_used:.*?(?=^\w[\w_]*:|\Z)", tags_yaml + "\n", fm) if "tags_used:" in fm else fm + "\n" + tags_yaml
        head = "---\n" + fm.strip("\n") + "\n---\n"
    return head + body


def _merge_fact_parts(parts: list[str]) -> str:
    """Parts of a long session: the first part's front matter and overview, then every part's facts."""
    out = parts[0].rstrip()
    for p in parts[1:]:
        first = re.search(r"(?m)^## (?!Overview\b)", p)       # its topic sections (and Open items)
        p = p[first.start():] if first else FRONT_RE.sub("", p, count=1)
        out += "\n\n" + p.strip()
    # one Open items table at the end
    items = re.findall(r"(?ms)^## Open items\s*\n(.*?)(?=^## |\Z)", out)
    if len(items) > 1:
        rows = [l for t in items for l in t.splitlines() if l.startswith("|") and not re.match(r"^\|\s*(ID|-)", l)]
        out = re.sub(r"(?ms)^## Open items\s*\n.*?(?=^## |\Z)", "", out).rstrip()
        out += "\n\n## Open items\n| ID | Owner | Item | Timestamp |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"
    return out


def generate(project: str, sid: str, kind: str, settings: dict | None = None, on_step=None) -> Path:
    """Extract the facts of a session, or write its summary (sessions/<sid>/<kind>.md)."""
    if kind not in KINDS:
        raise ValueError(f"Unknown kind: {kind}")
    settings = settings or S.load_settings()
    step = on_step or (lambda _t: None)
    folder = S.folder_of(project)
    text, what = session_source(project, sid)
    if not text.strip():
        raise ValueError("The session has no speech yet")
    times = re.findall(r"(?m)^\[(\d{2}:\d{2}:\d{2})\]", S.read_transcript(project, sid))
    dt = S.sid_datetime(sid)
    values = {"folder": folder["name"], "transcript": project, "sid": sid,
              "date": dt.strftime("%Y-%m-%d") if dt else "date unknown",
              "time_range": f"{times[0]}–{times[-1]}" if times else "",
              "type_tags": ", ".join(TYPE_TAGS),
              "known_tags": "\n".join(f"  #{t}" for t in known_tags(folder)) or "  (none yet)",
              "notes": S.load_notes(project).strip() or "(none)"}
    template = load_prompt(folder, kind)
    parts = _split(text)
    replies = []
    start = 1
    for k, part in enumerate(parts, 1):
        step(f"part {k} of {len(parts)}" if len(parts) > 1 else "asking the model")
        note = ""
        if len(parts) > 1:
            note = (f"The session is long: this is part {k} of {len(parts)}. Work on this part only"
                    + (f"; number its facts from F{start:02d}" if kind == "facts" else "") + ".\n")
        prompt = fill(template, **values, part_note=note, text=f"({what})\n{part}")
        if "{text}" not in template:
            prompt += f"\n\n## Source ({what})\n{part}"
        reply = _strip_fences(_ask(prompt, settings))
        replies.append(reply)
        start += len(FACT_RE.findall(reply))
    if kind == "facts":
        body = tidy_facts(_merge_fact_parts(replies) if len(replies) > 1 else replies[0])
    elif len(replies) > 1:
        step("merging the parts")
        body = _strip_fences(_ask(fill(MERGE_SUMMARY, text="\n\n---\n\n".join(replies)), settings))
    else:
        body = replies[0]
    p = insight_path(project, sid, kind)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body.strip() + "\n", encoding="utf-8")
    meta = S._read_json(_meta_path(project, sid), {})
    meta[kind] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "sig": session_signature(project, sid),
                  "model": _model(settings), "source": what}
    S._write_json(_meta_path(project, sid), meta)
    if kind == "facts":
        step("updating the project knowledge")
        rebuild_knowledge(project)
    return p


# ── Transcript knowledge files (<transcript>.facts.md) ───────────────────────

def load_state(folder: dict) -> dict:
    p = S.knowledge_dir(folder) / STATE_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(folder: dict, state: dict):
    S._write_json(S.knowledge_dir(folder) / STATE_FILE, state)


def facts_name(project: str) -> str:
    return f"{project}.facts.md"      # never notes.md, whatever the transcript is called


def _knowledge_body(project: str) -> tuple[str, list[str]]:
    sids = [s["sid"] for s in sorted(S.list_sessions(project), key=lambda x: x["sid"])
            if insight_path(project, s["sid"], "facts").is_file()]
    return "\n\n".join(read_insight(project, sid, "facts").strip() for sid in sids), sids


def rebuild_knowledge(project: str, force: bool = False) -> Path | None:
    """<transcript>.facts.md = the facts of all its sessions. Left alone when edited by hand
    (unless force). None when there is nothing (the file is removed)."""
    folder = S.folder_of(project)
    state = load_state(folder)
    rec = state.get(project) or {}
    path = S.knowledge_dir(folder) / (rec.get("file") or facts_name(project))
    if path.is_file() and rec and abs(path.stat().st_mtime - rec.get("mtime", 0)) > 1 and not force:
        return path               # edited by hand
    body, sids = _knowledge_body(project)
    if not body:
        if path.is_file() and rec:
            path.unlink()
        state.pop(project, None)
        save_state(folder, state)
        return None
    head = (f"<!-- ushi: facts of the transcript “{project}” ({len(sids)} session{'s' if len(sids) != 1 else ''}), "
            f"put together from its sessions' Facts. Edit freely: then Extract facts leaves this file alone "
            f"(Re-extract replaces it). -->\n\n")
    write_file(folder, path.name, head + body + "\n")
    state[project] = {"file": path.name, "sessions": sids, "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                      "mtime": path.stat().st_mtime}
    save_state(folder, state)
    return path


def rename_transcript(folder: dict, old: str, new: str):
    """A transcript was renamed: its knowledge file and record follow it."""
    state = load_state(folder)
    rec = state.pop(old, None)
    if not rec:
        return
    src = S.knowledge_dir(folder) / rec.get("file", "")
    dst = S.knowledge_dir(folder) / facts_name(new)
    if src.is_file() and src.name == facts_name(old) and not dst.exists():
        src.replace(dst)
        rec.update(file=dst.name, mtime=dst.stat().st_mtime)
    state[new] = rec
    save_state(folder, state)


def transcripts_status(folder: dict) -> list[dict]:
    """Each transcript of the project with its facts status:
    new (no facts) · changed (a session without facts or with out-of-date ones) · done ·
    edited (its knowledge file was changed by hand; Extract leaves it alone) · empty (no speech)."""
    state = load_state(folder)
    out = []
    for p in S.list_projects(folder["id"]):
        name = p["name"]
        sessions = [s for s in S.list_sessions(name) if s["lines"]]
        rec = state.get(name)
        file = S.knowledge_dir(folder) / (rec.get("file") if rec else facts_name(name))
        todo = [s["sid"] for s in sessions if _session_todo(name, s["sid"])]
        if not sessions:
            status = "empty"
        elif rec and file.is_file() and abs(file.stat().st_mtime - rec.get("mtime", 0)) > 1:
            status = "edited"
        elif len(todo) == len(sessions):
            status = "new"
        elif todo or not file.is_file():
            status = "changed"
        else:
            status = "done"
        out.append({"name": name, "status": status, "sessions": len(sessions), "todo": len(todo),
                    "file": file.name if file.is_file() else "", "extracted": rec.get("at", "") if rec else ""})
    return out


def _session_todo(project: str, sid: str) -> bool:
    if not insight_path(project, sid, "facts").is_file():
        return True
    m = S._read_json(_meta_path(project, sid), {}).get("facts") or {}
    return not m.get("edited") and m.get("sig") != session_signature(project, sid)


def pending(folder: dict, force: list[str] | None = None) -> list[str]:
    """Transcripts Extract facts would visit: new and changed ones, plus `force` (any status but empty)."""
    force = set(force or [])
    return [t["name"] for t in transcripts_status(folder)
            if t["status"] in ("new", "changed") or (t["name"] in force and t["status"] != "empty")]


def extract(folder: dict, project: str, settings: dict | None = None, on_step=None, force: bool = False) -> Path | None:
    """The facts of a transcript: its sessions that need them (all when force), then its knowledge file."""
    step = on_step or (lambda _t: None)
    sids = [s["sid"] for s in sorted(S.list_sessions(project), key=lambda x: x["sid"])
            if s["lines"] and (force or _session_todo(project, s["sid"]))]
    for k, sid in enumerate(sids, 1):
        label = f"session {k} of {len(sids)}" if len(sids) > 1 else ""
        generate(project, sid, "facts", settings,
                 on_step=lambda t: step(f"{label}: {t}" if label else t))
    return rebuild_knowledge(project, force=force)


def main():
    import native_helpers
    native_helpers.utf8_stdio()
    ap = argparse.ArgumentParser(description="Facts and summaries of transcripts; a project's knowledge")
    ap.add_argument("folder", nargs="?", default=S.DEFAULT_FOLDER, help="Project folder id (default: default)")
    ap.add_argument("--force", nargs="*", metavar="TRANSCRIPT", help="Also re-extract these (edited ones too)")
    ap.add_argument("--session", nargs=3, metavar=("TRANSCRIPT", "SID", "KIND"), help="One session: facts or summary")
    a = ap.parse_args()
    if a.session:
        print(generate(*a.session, on_step=lambda t: print(f"  {t}")))
        return
    folder = S.get_folder(a.folder)
    force = set(a.force or [])
    todo = pending(folder, list(force))
    print(f"{folder['name']}: {len(todo)} transcript(s) → {S.knowledge_dir(folder)}")
    for name in todo:
        try:
            path = extract(folder, name, on_step=lambda t: print(f"  {name}: {t}"), force=name in force)
            print(f"  {name}: {path.name if path else '-'}")
        except Exception as e:
            print(f"  {name}: FAILED: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
