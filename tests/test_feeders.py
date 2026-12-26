"""Which feeder a visit came from: names matched by serial number, filters, counts, and nothing to see with one."""
import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from conftest import JPEG, trace_of
from wbs import backfill, collector, feeders, main, patterns
from wbs.collector import Collector
from wbs.config import Settings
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
    assert {trace_of(v): v["feeder"] for v in day["visits"]} == {"traceA001": 1, "traceA002": 1, "traceB001": 2}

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


# ---- each feeder on its own ----------------------------------------------------------------------------------------
NOON = datetime(2025, 3, 20, 13, 0).timestamp()


def two_weeks(db, serial, per_day, name=None):
    """`per_day` visits late each morning (inside the 3 hours before NOON) on the 14 days before."""
    for day in range(1, 15):
        for i in range(per_day):
            visit(db, f"{serial}-{day}-{i}", serial, name=name, ts=NOON - day * 86400 - 3600 - i * 60)


def recorder(db):
    sent = {}
    return main.Recognizer(main.settings, db, lambda t, p, retain: sent.__setitem__(t.split("/", 1)[1], p)), sent


def test_a_busy_feeder_does_not_hide_an_empty_one(db):
    two_weeks(db, A, 6, "Garden")
    two_weeks(db, B, 8, "Pond")
    visit(db, "now-garden", A, ts=NOON - 600)
    assert not patterns.feeder_quiet(db, 3, NOON)["quiet"]            # all together: looks fine
    q = patterns.feeders_quiet(db, 3, NOON)
    assert q["quiet"] and q["quiet_feeders"] == ["Pond"] and q["expected"] == 8.0 and q["recent"] == 0
    assert [(f["name"], f["quiet"], f["recent"]) for f in q["feeders"]] == [("Garden", False, 1), ("Pond", True, 0)]
    visit(db, "now-pond", B, ts=NOON - 500)
    q = patterns.feeders_quiet(db, 3, NOON)
    assert not q["quiet"] and q["quiet_feeders"] == []
    off = patterns.feeders_quiet(db, 0, NOON)                         # switched off: every sensor goes off
    assert not off["quiet"] and [f["quiet"] for f in off["feeders"]] == [False, False]


def test_two_slow_feeders_are_still_judged_together(db):
    two_weeks(db, A, 3, "Garden")
    two_weeks(db, B, 3, "Pond")
    q = patterns.feeders_quiet(db, 3, NOON)
    assert q["quiet"] and q["quiet_feeders"] == [] and q["expected"] == 6.0


def test_the_quiet_check_with_one_feeder_is_unchanged(db):
    two_weeks(db, A, 6, "Garden")
    assert patterns.feeders_quiet(db, 3, NOON) == patterns.feeder_quiet(db, 3, NOON)
    rec, sent = recorder(db)
    rec.publish_discovery()
    rec.publish_feeder(NOON)
    assert not [t for t in sent if "feeder_1" in t or t.startswith("feeders/")]


def test_quiet_sensors_in_home_assistant(db, monkeypatch):
    monkeypatch.setattr(main.settings, "feeder_quiet_h", 3)
    two_weeks(db, A, 6, "Garden")
    two_weeks(db, B, 8, "Pond")
    visit(db, "now-garden", A, ts=NOON - 600)
    rec, sent = recorder(db)
    rec.publish_feeder(NOON)
    assert json.loads(sent["feeders/1/feeder"])["quiet"] is False and json.loads(sent["feeders/2/feeder"])["quiet"] is True
    station = json.loads(sent["feeder"])
    assert station["quiet"] and station["quiet_feeders"] == ["Pond"] and "feeders" not in station
    sent.clear()
    rec.publish_feeder(NOON + 60)
    assert sent == {}                                                 # nothing changed
    visit(db, "now-pond", B, ts=NOON + 61)
    rec.publish_feeder(NOON + 120)
    assert json.loads(sent["feeders/2/feeder"])["quiet"] is False and json.loads(sent["feeder"])["quiet"] is False


def test_each_feeder_is_a_device_in_home_assistant(db):
    visit(db, "traceA001", A, "Blue Jay", name="Garden", ts=time.time() - 1)
    db.set_label("traceA001", "Blue Jay", [], 1, "confirmed", train=False)
    rec, sent = recorder(db)
    rec.publish_discovery()
    before = set(sent)
    visit(db, "traceB001", B, "House Finch", name="Pond", ts=time.time() - 2)
    db.set_label("traceB001", "House Finch", [], 1, "confirmed", train=False)
    sent.clear()
    rec.publish_today()                                               # the second feeder appears by itself
    configs = {t: json.loads(p) for t, p in sent.items() if t.endswith("/config") and "/feeder_" in t}
    assert len(configs) == 12 and not before & set(configs)
    quiet = configs["binary_sensor/unsubscribird/feeder_2_quiet/config"]
    assert quiet["device"]["name"] == "Pond" and quiet["device"]["via_device"] == "unsubscribird"
    assert quiet["state_topic"] == "unsubscribird/feeders/2/feeder"
    assert quiet["default_entity_id"] == "binary_sensor.unsubscribird_feeder_2_quiet"
    station_ids = {b["unique_id"] for _, b in rec.discovery()}
    assert len({c["unique_id"] for c in configs.values()} | station_ids) == 12 + len(station_ids)
    assert json.loads(sent["feeders/1/last_bird"])["species"] == "Blue Jay"
    assert json.loads(sent["feeders/2/last_bird"])["species"] == "House Finch"
    assert json.loads(sent["feeders/2/today"])["by_species"] == {"House Finch": 1}
    assert json.loads(sent["today"])["bird_visits"] == 2              # the station's own: everything together
    assert not [t for t, p in sent.items() if A in t + str(p) or B in t + str(p)]

    feeders.rename(db, 2, "Back fence")
    sent.clear()
    rec.publish_today()
    renamed = [json.loads(p) for t, p in sent.items() if "/feeder_" in t]
    assert len(renamed) == 6 and {c["device"]["name"] for c in renamed} == {"Back fence"}

    db.set_visit("traceB001", excluded=1)                             # back to one feeder: both devices go
    sent.clear()
    rec.publish_today()
    gone = {t: p for t, p in sent.items() if "/feeder_" in t or t.startswith("feeders/")}
    assert len(gone) == 22 and set(gone.values()) == {""}


def test_a_new_visit_reaches_its_own_feeder_only(db):
    visit(db, "traceA001", A, "Blue Jay", name="Garden", ts=time.time() - 60)
    visit(db, "traceB001", B, "House Finch", name="Pond", ts=time.time() - 50)
    rec, sent = recorder(db)
    rec.publish_discovery()
    visit(db, "traceB002", B, "Blue Jay")
    db.set_label("traceB002", "Blue Jay", [], 1, "confirmed", train=False)
    sent.clear()
    rec.recognize(db.one("SELECT * FROM visits WHERE trace_id='traceB002'"))
    assert json.loads(sent["last_visit"])["trace_id"] == json.loads(sent["feeders/2/last_bird"])["trace_id"] == "traceB002"
    assert "feeders/1/last_visit" not in sent and "feeders/1/last_bird" not in sent


def test_patterns_cards_book_and_status_per_feeder(db):
    visit(db, "traceA001", A, name="Garden")
    visit(db, "traceA002", A, "Northern Cardinal")
    visit(db, "traceB001", B, name="Pond")
    c = client()
    total = lambda url: {s: sum(n) for s, n in c.get(url).json()["hours"]["counts"].items()}   # noqa: E731
    assert total("/api/patterns") == {"Blue Jay": 2, "Northern Cardinal": 1}
    assert total("/api/patterns?feeder=2") == {"Blue Jay": 1}
    assert sum(c.get("/api/patterns?feeder=1").json()["weeks"]["counts"]["Blue Jay"]) == 1
    card = "/api/public/species-card?species=Blue+Jay"
    assert c.get(card).json()["all_time"] == 2 and c.get(card + "&feeder=2").json()["all_time"] == 1
    book = "/api/public/collection"
    assert len(c.get(book).json()["found"]) == 2 and c.get(book).json()["feeders"] == [{"id": 1, "name": "Garden"}, {"id": 2, "name": "Pond"}]
    pond = c.get(book + "?feeder=2").json()
    assert [b["species"] for b in pond["found"]] == ["Blue Jay"] and "Northern Cardinal" in pond["to_find"]
    for url in ("/api/patterns?feeder=99", card + "&feeder=99", book + "?feeder=99"):
        assert c.get(url).status_code == 404
    assert c.get("/api/stats").json()["feeders"] == [{"name": "Garden", "visits": 2}, {"name": "Pond", "visits": 1}]


def test_the_notification_names_the_quiet_feeders():
    """The example automation: once when the sensor turns on, again only when another feeder goes quiet."""
    from pathlib import Path
    from types import SimpleNamespace as NS

    import jinja2
    text = (Path(__file__).parent.parent / "deploy/ha/unsubscribird.yaml").read_text()
    block = text.split("id: unsubscribird_feeder_quiet")[1]
    env = jinja2.Environment()
    cond = env.from_string(block.split("value_template: >-")[1].split("actions:")[0])
    state = lambda s, *q: NS(state=s, attributes={"quiet_feeders": list(q)} if q else {})   # noqa: E731
    fires = lambda old, new: cond.render(trigger=NS(from_state=old, to_state=new)).strip() == "True"   # noqa: E731
    assert fires(state("off"), state("on")) and fires(state("off"), state("on", "Pond"))
    assert fires(state("on", "Pond"), state("on", "Garden", "Pond"))
    assert not fires(state("on", "Garden", "Pond"), state("on", "Pond")) and not fires(state("on"), state("on"))
    assert not fires(state("unavailable"), state("on", "Pond")) and not fires(None, state("on"))
    assert not fires(state("on", "Pond"), state("off"))
    title = env.from_string(block.split("title: >-")[1].split("message:")[0])
    assert title.render(state_attr=lambda *_: ["Garden", "Pond"]).split() == ["🪶", "Garden,", "Pond:", "quiet"]
    assert title.render(state_attr=lambda *_: None).split() == ["🪶", "The", "feeder", "is", "quiet"]


# ---- a station that collects only some feeders (UNSUB_FEEDERS) ------------------------------------------

def station(db, tmp_path, chosen, **more):
    return Collector(Settings(data_dir=tmp_path, image_dir=tmp_path / "images", feeders=chosen, **more), db)


def last(trace, name):
    return {"trace_id": trace, "timestamp": time.time(), "time": "t", "camera_name": name}


RECENT = {"recent": [{"trace_id": "traceR001", "time": "2026-11-05T08:05:00-05:00", "bird": "Blue Jay"}]}


def stored(db):
    return {(r["trace_id"], r["serial"]) for r in db.q("SELECT trace_id, serial FROM visits")}


def test_without_a_choice_every_feeder_is_collected(db, tmp_path):
    for value in ("", " , "):
        col = station(db, tmp_path, value)
        col.on_last(A, last("traceA001", "Garden"))
        col.on_last(B, last("traceB001", None))
        assert stored(db) == {("traceA001", A), ("traceB001", B)}
        assert feeders.choice(db, col.wanted) is None


def test_only_the_chosen_feeder_is_collected(db, tmp_path):
    col = station(db, tmp_path, "  garden   FEEDER ")
    for serial in (A, B):
        col.on_today(serial, RECENT)        # no name yet: nothing is kept on a guess
        col.on_image(serial, JPEG)
    assert stored(db) == set()
    col.on_last(B, last("traceB001", "Pond feeder"))
    assert stored(db) == set() and B not in col.latest_image and not (tmp_path / "images").exists()
    col.on_last(A, last("traceA001", "Garden feeder"))
    col.on_today(A, RECENT)
    col.on_today(B, {"recent": [{**RECENT["recent"][0], "trace_id": "traceB002"}]})
    assert stored(db) == {("traceA001", A), ("traceR001", A)}
    assert db.one("SELECT snapshot FROM visits WHERE trace_id='traceA001'")["snapshot"]
    assert names(db) == ["Garden feeder"]


def test_a_chosen_feeder_stays_when_it_is_renamed_until_the_list_changes(db, tmp_path):
    station(db, tmp_path, "Garden").on_last(A, last("traceA001", "Garden"))
    col = station(db, tmp_path, "Garden")                       # a restart
    col.on_last(A, last("traceA002", "New name"))
    assert ("traceA002", A) in stored(db)
    col = station(db, tmp_path, "Pond")
    col.on_last(A, last("traceA003", "New name"))
    assert ("traceA003", A) not in stored(db) and len(stored(db)) == 2     # what it had stays
    station(db, tmp_path, "").on_last(A, last("traceA003", "New name"))
    assert ("traceA003", A) in stored(db)


def test_choosing_by_serial_number_or_own_name(db, tmp_path):
    col = station(db, tmp_path, f"{A.lower()}")
    col.on_today(A, RECENT)                                     # the serial number is known at once
    col.on_last(B, last("traceB001", "Pond"))
    assert stored(db) == {("traceR001", A)}
    feeders.rename(db, 1, "Mine")
    col = station(db, tmp_path, "mine")
    col.on_last(A, last("traceA001", "Garden"))
    assert ("traceA001", A) in stored(db)


def test_a_name_that_matches_nothing_shows_without_giving_it_away(db, tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    col = station(db, tmp_path, f"Garden, {B}, Typo")
    col.on_last(A, last("traceA001", "Garden"))
    for trace in ("traceC001", "traceC002"):
        col.on_last("SERIALCCC333", last(trace, "Pond"))
    col.on_last("SERIALCCC333", last("traceC003", "Camera SERIALCCC333"))
    monkeypatch.setattr(main, "collector", col)
    text = client().get("/api/stats").text
    assert json.loads(text)["chosen_feeders"] == {"listed": 3, "found": 1, "not_found": [2, 3]}
    assert B not in text and B.lower() not in text and "SERIALCCC333" not in caplog.text
    assert caplog.text.count("'Pond': it isn't in UNSUB_FEEDERS") == 1


def test_a_feeder_no_longer_collected_is_not_quiet(db, tmp_path):
    now = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    for day in range(1, 15):
        for i in range(8):
            visit(db, f"tA{day}x{i}", A, name="Garden", ts=now - day * 86400 - i * 600)
            visit(db, f"tB{day}x{i}", B, name="Pond", ts=now - day * 86400 - i * 600)
    for i in range(8):
        visit(db, f"tAnow{i}", A, name="Garden", ts=now - 60 - i * 600)
    assert patterns.feeders_quiet(db, 3, now)["quiet_feeders"] == ["Pond"]
    station(db, tmp_path, "Garden")
    state = patterns.feeders_quiet(db, 3, now)
    assert not state["quiet"] and state["quiet_feeders"] == [] and state["expected"] == 8
    assert [f["quiet"] for f in state["feeders"]] == [False, False]
    station(db, tmp_path, "")
    assert patterns.feeders_quiet(db, 3, now)["quiet_feeders"] == ["Pond"]


def test_each_station_has_its_own_name_at_the_broker(db, tmp_path, monkeypatch):
    used = []
    class Client:
        def __init__(self, version, client_id): used.append(client_id)
        def __getattr__(self, name): return lambda *a, **k: None
    monkeypatch.setattr(collector.mqtt, "Client", Client)
    monkeypatch.setattr(collector.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    station(db, tmp_path, "").start()
    station(db, tmp_path, "", ha_id="second_station").start()
    assert used == ["unsubscribird", "second_station"]          # the first is what it always was


def test_clips_without_a_feeder_are_not_seeded_into_a_chosen_station(db, monkeypatch):
    monkeypatch.setattr(backfill, "settings", Settings(feeders="Garden"))
    monkeypatch.setattr("sys.argv", ["backfill"])
    with pytest.raises(SystemExit, match="nothing was added"):
        backfill.main()
