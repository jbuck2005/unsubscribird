"""Which feeder a visit came from: names matched by serial number, filters, counts, and nothing to see with one."""
import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from wbs import feeders, main
from wbs.db import DB

A, B = "SERIALAAA111", "SERIALBBB222"


@pytest.fixture
def db(tmp_path, monkeypatch):
    fresh = DB(tmp_path / "f.db")
    for part in (main, main.collector, main.recognizer):
        monkeypatch.setattr(part, "db", fresh)
    return fresh


def visit(db, trace, serial, species="Blue Jay", name=None, ts=None):
    ts = ts or time.time() - 1
    db.upsert_visit({"trace_id": trace, "serial": serial, "timestamp": ts, "time": "t", "camera_name": name})
    db.set_visit(trace, status="prelabelled", rec_species=species, rec_source="model", rec_conf=0.9, rec_at=ts)


def names(db):
    return [f["name"] for f in feeders.listing(db)]


def client():
    return TestClient(main.app)


def test_an_older_database_gets_its_feeders(tmp_path):
    db = DB(tmp_path / "old.db")
    with db.tx() as c:
        c.execute("DROP TABLE feeders")
        c.execute("DROP INDEX visits_serial")
        for trace, serial, camera, ts in (("t1", B, "Old name", 10), ("t2", A, None, 20), ("t3", B, "New name", 30),
                                          ("t4", B, None, 40), ("t5", None, None, 50)):
            c.execute("INSERT INTO visits(trace_id, serial, camera, ts, created) VALUES (?,?,?,?,?)",
                      (trace, serial, camera, ts, ts))
    db = DB(tmp_path / "old.db")
    assert names(db) == ["New name", "Feeder 2"]           # oldest feeder first, its newest known name
    feeders.rename(db, 1, "Mine")
    assert names(DB(tmp_path / "old.db")) == ["Mine", "Feeder 2"]      # the next start changes nothing


def test_names_come_from_the_bridge_and_follow_a_rename(db):
    col = main.collector
    recent = {"recent": [{"trace_id": "traceA001", "time": "2026-11-05T08:05:00-05:00", "bird": "Blue Jay"}]}
    col.on_today(A, recent)                                 # the bridge's recent list has no camera name
    assert names(db) == ["Feeder 1"]
    last = {"trace_id": "traceA002", "timestamp": time.time(), "time": "t", "camera_name": " Garden\n feeder "}
    col.on_last(A, last)
    assert names(db) == ["Garden feeder"]
    col.on_last(A, {**last, "camera_name": "Pond feeder"})  # the same visit again, camera renamed in the app
    col.on_today(A, recent)
    assert names(db) == ["Pond feeder"]
    col.on_last(A, {**last, "camera_name": f"Camera {A}"})  # the bridge's stand-in name holds the serial number
    col.on_last(A, {**last, "camera_name": {"not": "a name"}})
    assert names(db) == ["Pond feeder"]


def test_own_name_wins_and_same_names_are_told_apart(db):
    visit(db, "traceA001", A, name="Bird Feeder")
    visit(db, "traceB001", B, name="Bird Feeder")
    assert names(db) == ["Bird Feeder", "Bird Feeder (2)"]
    assert feeders.rename(db, 2, "  Winter   feeder ")
    visit(db, "traceB002", B, name="Renamed in the app")
    assert names(db) == ["Bird Feeder", "Winter feeder"]
    feeders.rename(db, 2, "")
    assert names(db) == ["Bird Feeder", "Renamed in the app"]


def test_one_feeder_looks_as_before(db):
    visit(db, "traceA001", A, name="Garden")
    visit(db, "traceB001", B, name="Mistake")
    db.set_visit("traceB001", excluded=1)                   # a feeder with only excluded visits doesn't count
    c = client()
    day = c.get("/api/public/day").json()
    assert day["feeders"] == [] and [v["feeder"] for v in day["visits"]] == [None]
    assert c.get("/api/feeders").json() == {"feeders": []}
    assert c.get("/api/gallery").json()["feeders"] == []
    assert c.get("/api/visits/traceA001").json()["feeder"] is None
    assert "by_feeder" not in main.recognizer.today_summary()
    v = db.one("SELECT * FROM visits WHERE trace_id='traceA001'")
    assert "feeder" not in main.recognizer.payload(v, {"species": "x", "confidence": 1, "source": "", "guess": None}, None, None)


def test_two_feeders_are_named_counted_and_filtered(db):
    visit(db, "traceA001", A, name="Garden")
    visit(db, "traceA002", A, "Northern Cardinal")
    visit(db, "traceA003", A, "Empty")
    visit(db, "traceB001", B, name="Pond")
    c = client()
    day = c.get("/api/public/day").json()
    assert day["counts"] == {"Blue Jay": 2, "Northern Cardinal": 1}           # combined, as before
    assert day["feeders"] == [{"id": 1, "name": "Garden", "visits": 2}, {"id": 2, "name": "Pond", "visits": 1}]
    assert {v["trace_id"]: v["feeder"] for v in day["visits"]} == {"traceA001": 1, "traceA002": 1, "traceB001": 2}

    gallery = c.get("/api/gallery?feeder=2").json()
    assert [v["trace_id"] for v in gallery["visits"]] == ["traceB001"] and gallery["counts"] == {"Blue Jay": 1}
    assert [f["visits"] for f in gallery["feeders"]] == [2, 1]                # the whole day, whichever is chosen
    assert gallery["visits"][0]["feeder"] == {"id": 2, "name": "Pond"}
    assert c.get("/api/gallery?feeder=99").json()["visits"] == []

    for queue in ("review", "disagree"):
        assert c.get(f"/api/visits?queue={queue}&feeder=99").json() == {"total": 0, "visits": []}
    r = c.get("/api/visits?queue=review&feeder=1").json()
    assert r["total"] == 3 and {v["feeder"]["name"] for v in r["visits"]} == {"Garden"}
    assert c.get("/api/visits?queue=review").json()["total"] == 4

    today = main.recognizer.today_summary()
    assert today["by_feeder"] == {"Garden": 2, "Pond": 1} and sum(today["by_feeder"].values()) == today["bird_visits"]
    v = db.one("SELECT * FROM visits WHERE trace_id='traceB001'")
    d = {"species": "Blue Jay", "confidence": 1, "source": "model", "guess": None}
    assert main.recognizer.payload(v, d, None, None)["feeder"] == "Pond"


def test_rename_from_settings(db):
    visit(db, "traceA001", A, name="Garden")
    visit(db, "traceB001", B, name="Pond")
    c = client()
    r = c.put("/api/feeders/2", json={"name": "Back fence"}).json()
    assert r["feeders"][1] == {"id": 2, "name": "Back fence", "bridge_name": "Pond", "own_name": "Back fence"}
    assert c.get("/api/visits/traceB001").json()["feeder"]["name"] == "Back fence"     # an old visit
    assert c.put("/api/feeders/2", json={"name": "x" * 61}).status_code == 400
    assert c.put("/api/feeders/99", json={"name": "x"}).status_code == 404


def test_renaming_needs_a_login(db, monkeypatch):
    visit(db, "traceA001", A)
    visit(db, "traceB001", B)
    monkeypatch.setenv("UNSUB_AUTH", "on")
    monkeypatch.setenv("UNSUB_ADMIN_PASSWORD", "hunter2-bird")
    assert client().put("/api/feeders/1", json={"name": "x"}).status_code == 401
    assert client().get("/api/feeders").status_code == 401


def test_serial_numbers_never_leave_the_station(db):
    visit(db, "traceA001", A, name=f"Camera {A}")
    visit(db, "traceB001", B)
    db.set_visit("traceB001", flagged=time.time())
    c = client()
    day = datetime.now().date().isoformat()
    pages = [f"/api/public/day?day={day}", "/api/public/collection", "/api/public/species-card?species=Blue+Jay",
             "/api/gallery", "/api/visits?queue=all", "/api/visits/traceA001", "/api/feeders", "/api/stats",
             "/api/patterns", "/api/ebird", "/api/feederwatch", "/", "/admin", "/admin/gallery", "/admin/settings"]
    for url in pages:
        r = c.get(url)
        assert r.status_code == 200, url
        assert A not in r.text and B not in r.text, url
    assert A not in json.dumps(main.recognizer.today_summary())
