"""The voice bank endpoints of server.py on a scratch data folder (synthetic voices)."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(tempfile.mkdtemp(prefix="voices-api-"))
os.environ["VOICE_REC_DATA"] = str(DATA)
os.environ["USHI_PERSONAL_VOICES"] = str(DATA / "personal-voices")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fastapi.testclient import TestClient  # noqa: E402

import server  # noqa: E402
import sessions as S  # noqa: E402
from test_voicebank import make_session  # noqa: E402

client = TestClient(server.app, base_url="http://127.0.0.1:8765")


@pytest.fixture(scope="module")
def meeting():
    assert S.DATA_ROOT == DATA.resolve()
    pdir = S.create_project("meeting")
    make_session(pdir, "20261201_100000", [("anna", 12), ("boris", 12), ("anna", 6)], seed=1)
    make_session(pdir, "20261202_100000", [("boris", 10), ("anna", 10), ("carl", 10)], seed=2)
    return pdir


def test_session_speakers_flow(meeting):
    r = client.get("/api/projects/meeting/sessions/20261201_100000/speakers")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["available"] and set(d["sidecar"]["clusters"]) == {"1", "2"}
    r = client.post("/api/projects/meeting/sessions/20261201_100000/speakers",
                    json={"op": "new_person", "cluster": "1", "name": "Anna"})
    assert r.status_code == 200, r.text
    r = client.post("/api/projects/meeting/sessions/20261201_100000/speakers",
                    json={"op": "me", "cluster": "2", "name": "Boris"})
    d = r.json()
    assert {p["name"]: p["bank"] for p in d["people"]} == {"Anna": "project", "Boris": "personal"}
    # The transcript view shows names
    s = client.get("/api/projects/meeting/sessions/20261201_100000").json()
    assert {e["speaker"] for e in s["entries"] if e["kind"] == "speech"} == {"Anna", "Boris"}
    assert s["voices"]["1"]["name"] == "Anna"
    # The second meeting is identified from the banks
    d = client.post("/api/projects/meeting/sessions/20261202_100000/speakers/identify", json={}).json()
    names = {c: n["name"] for c, n in d["names"].items()}
    assert names["1"] == "Boris" and names["2"] == "Anna" and names["3"] is None
    assert client.post("/api/projects/meeting/sessions/20261202_100000/speakers",
                       json={"op": "assign", "cluster": "9", "person": "x"}).status_code == 400


def test_bank_pages_export_import(meeting):
    v = client.get("/api/voices").json()
    assert [p["name"] for p in v["project"]["people"]] == ["Anna"]
    assert [p["name"] for p in v["personal"]["people"]] == ["Boris"] and v["personal"]["people"][0]["me"]
    anna = v["project"]["people"][0]["id"]
    r = client.post("/api/voices/people", json={"op": "rename", "person": anna, "name": "Anna Petrova"})
    assert r.status_code == 200 and r.json()["project"]["people"][0]["aliases"] == ["Anna"]
    blob = client.get("/api/voices/export?bank=project").content
    assert blob[:2] == b"PK"
    # Into a second project folder: a new bank, merge plan, apply
    S.add_folder("Other", str(DATA / "other"))
    fid = [f for f in S.load_folders() if f["name"] == "Other"][0]["id"]
    plan = client.put(f"/api/voices/import?folder={fid}", content=blob).json()
    assert plan["people"][0]["action"] == "add"
    res = client.post("/api/voices/import/apply", json={"token": plan["token"]}).json()
    assert res["added"] == 1 and res["samples"] > 0
    assert client.get(f"/api/voices?folder={fid}").json()["project"]["people"][0]["name"] == "Anna Petrova"
    # Move Anna to the personal bank
    r = client.post("/api/voices/people", json={"op": "move", "person": anna})
    assert r.status_code == 200, r.text
    assert {p["name"] for p in r.json()["personal"]["people"]} == {"Anna Petrova", "Boris"}
    assert client.delete("/api/voices/samples").status_code == 400
    r = client.get("/api/voices/eval?save=0")
    assert r.status_code == 200 and "trials" in r.json()


def test_rebuild_job(meeting):
    import time
    r = client.post("/api/voices/rebuild", json={"mode": "identify"})
    assert r.status_code == 200 and r.json()["total"] == 2
    for _ in range(100):
        job = client.get("/api/voices").json()["job"]
        if job and job["status"] == "done":
            break
        time.sleep(0.05)
    assert job["status"] == "done" and not job["errors"], job
