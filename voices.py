#!/usr/bin/env python3
"""Voice banks from the command line.

  voices.py list    [--bank DIR]                     people in a bank
  voices.py export  OUT.ushivoices [--bank DIR] [--people ID,ID] [--clips]
  voices.py import  FILE.ushivoices [--bank DIR] [--dry-run]
  voices.py identify PROJECT_DIR SID [--bank DIR] [--personal DIR] [--learn]
  voices.py rebuild TRANSCRIPTS_ROOT [--bank DIR] [--personal DIR] [--identify-only]
  voices.py eval    [--bank DIR] [--personal DIR] [--no-save]
  voices.py forget  SESSION_KEY|--origin BANK_ID [--bank DIR]

--bank defaults to the default project's bank (<data>/ushi/voices), --personal to the
personal bank (<data>/.webui/personal-voices, or $USHI_PERSONAL_VOICES).
"""

import argparse
import json
import sys
from pathlib import Path

import voicebank as VB
import voiceid as VI


def default_bank() -> Path:
    import sessions as S
    return VI.project_bank_dir(S.DATA_ROOT / "ushi")


def main():
    ap = argparse.ArgumentParser(description="Voice banks: list, export, import, identify, rebuild, eval",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("cmd", choices=["list", "export", "import", "identify", "rebuild", "eval", "forget"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--bank", default=None, help="Project voice bank folder")
    ap.add_argument("--personal", default=None, help="Personal voice bank folder ('' = none)")
    ap.add_argument("--people", default="", help="export: person ids, comma-separated (default: all named)")
    ap.add_argument("--clips", action="store_true", help="export: include the audio clips")
    ap.add_argument("--dry-run", action="store_true", help="import: only show what would happen")
    ap.add_argument("--learn", action="store_true", help="identify: also add the voices to the bank")
    ap.add_argument("--identify-only", action="store_true", help="rebuild: don't learn, only rename")
    ap.add_argument("--origin", default=None, help="forget: everything imported from this bank id")
    ap.add_argument("--no-save", action="store_true", help="eval: don't store the calibration")
    a = ap.parse_args()
    import native_helpers
    native_helpers.utf8_stdio()

    bank = VB.VoiceBank(Path(a.bank) if a.bank else default_bank(), "project")
    personal_dir = VB.personal_bank_dir() if a.personal is None else (Path(a.personal) if a.personal else None)
    banks = [bank] + ([VB.VoiceBank(personal_dir, "personal")] if personal_dir else [])

    if a.cmd == "list":
        for b in banks:
            pub = b.public()
            print(f"{b.kind} bank: {b.root} ({pub['samples']} samples, rev {pub['rev']})")
            for p in pub["people"] + pub["anonymous"]:
                print(f"  {p['name']:<28} {p['id']}  {p.get('seconds', 0) / 60:5.1f} min  "
                      f"{p.get('sessions', 0)} meetings  {p.get('manual', 0)}/{p.get('samples', 0)} confirmed"
                      + ("  (me)" if p.get("me") else "") + (f"  aka {', '.join(p['aliases'])}" if p.get("aliases") else ""))
            for s in pub["similar"]:
                print(f"  ! similar voices: {s['a_name']} ~ {s['b_name']} ({s['similarity']})")
    elif a.cmd == "export":
        if not a.args:
            sys.exit("export: give the output file")
        blob = bank.export([p for p in a.people.split(",") if p] or None, a.clips)
        Path(a.args[0]).write_bytes(blob)
        print(f"Wrote {a.args[0]} ({len(blob) // 1024} KB)")
    elif a.cmd == "import":
        if not a.args:
            sys.exit("import: give the .ushivoices file")
        blob = Path(a.args[0]).read_bytes()
        plan = bank.import_plan(blob)
        for e in plan["people"]:
            print(f"  {e['name']:<28} {e['action']:<6} {e.get('target_name') or '':<24} {e['reason']}")
        if not a.dry_run:
            with bank.edit():
                print(bank.import_apply(blob))
    elif a.cmd == "identify":
        if len(a.args) < 2:
            sys.exit("identify: give the transcript folder and the session id")
        pdir, sid = Path(a.args[0]), a.args[1]
        side = VI.identify(pdir, sid, banks)
        if not side:
            sys.exit("No speaker data in that session")
        if a.learn:
            print(VI.learn(pdir, sid, banks, side=side))
            side = VI.load_sidecar(pdir, sid)
        print(VI.console_table(side, banks))
    elif a.cmd == "rebuild":
        if not a.args:
            sys.exit("rebuild: give the folder with the transcripts (e.g. projects/)")
        root = Path(a.args[0])
        for pkl in sorted(root.glob("*/session_*.pkl")):
            pdir, sid = pkl.parent, pkl.stem[len("session_"):]
            try:
                side = VI.identify(pdir, sid, banks)
                if side and not a.identify_only:
                    VI.learn(pdir, sid, banks, side=side)
                    side = VI.load_sidecar(pdir, sid)
                named = {c: n["name"] for c, n in VI.names_for(side, banks).items() if n["name"]} if side else {}
                print(f"{pdir.name}/{sid}: {named or '-'}")
            except Exception as e:
                print(f"{pdir.name}/{sid}: failed: {e}")
    elif a.cmd == "eval":
        rep = VB.evaluate([b for b in banks if b.exists], save=not a.no_save)
        rep.pop("trials_detail", None)
        rep.pop("open_set_detail", None)
        print(json.dumps(rep, indent=1))
    elif a.cmd == "forget":
        if not a.args and not a.origin:
            sys.exit("forget: give the session key or --origin")
        with bank.edit():
            n = bank.forget(session=a.args[0] if a.args else None, origin=a.origin)
        print(f"Removed {n} samples")


if __name__ == "__main__":
    main()
