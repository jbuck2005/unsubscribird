"""Visits every signal gives the same name skip To review (autoconfirm.py). Made-up visits."""
import json
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from wbs import autoconfirm, main, triage
from wbs.config import settings

DAY = 86400
ON = replace(settings, auto_confirm=True, auto_confirm_min=0.95, auto_confirm_review_per_day=0)


def visit(trace, name="Blue Jay", conf=0.97, vlm=("Blue Jay", 0.9), bio=None, box=True, ts=None, rec=True, **fields):
    db = main.db
    db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": ts or time.time() - 600, "time": "t"})
    fid = db.add_frame(trace, "clip", f"visits/{trace}/f0.jpg", None, 0.0, 0.5, 10, 10)
    if vlm:
        db.add_suggestion(trace, fid, "vlm", "m", {"bird_present": vlm[0] is not None, "species": vlm[0],
                                                   "confidence": vlm[1]}, "")
    if bio:
        db.add_suggestion(trace, None, "bioclip", "bioclip-2", {"species": bio, "confidence": 0.7}, "")
    if name:
        db.add_suggestion(trace, None, "model", "v1", {"species": name, "confidence": conf}, "")
    if box:
        with db.tx() as c:
            c.execute("""INSERT INTO detections(frame_id, source, label, score, x1, y1, x2, y2, created)
                         VALUES (?, 'owlvit', 'bird', 0.2, 0.1, 0.1, 0.2, 0.2, 0)""", (fid,))
    db.set_visit(trace, status="prelabelled", **fields)
    if rec:
        d = main.recognizer.decide_visit(trace)[0]
        db.set_visit(trace, rec_species=d["species"], rec_source=d["source"], rec_conf=d["confidence"], rec_at=time.time(),
                     rec_also=json.dumps(d["also"]) if d["also"] else None)
    return trace


def state(trace):
    return main.db.one("SELECT triage FROM visits WHERE trace_id=?", trace)["triage"]


def run(s=ON, **kw):
    return triage.confirm_pass(s, main.db, main.recognizer, **kw)


def ids(c, queue):
    return {v["trace_id"] for v in c.get(f"/api/visits?queue={queue}&limit=100").json()["visits"]}


@pytest.fixture(autouse=True)
def station():
    """A model that learned Blue Jay from enough visits, and Northern Cardinal from too few."""
    with main.db.tx() as c:
        c.execute("DELETE FROM visits")
        c.execute("DELETE FROM models")
        c.execute("""INSERT INTO models(id, created, embedder, kind, classes, n_visits, n_frames, metrics, path, active)
                     VALUES (1, 0, 'e', 'k', '["Blue Jay", "Empty", "Northern Cardinal", "Person"]', 9, 9, '{}', '', 1)""")
    for sp, n in (("Blue Jay", autoconfirm.MIN_VISITS), ("Northern Cardinal", autoconfirm.MIN_VISITS - 1),
                  ("Person", 20), ("Empty", 20)):
        for i in range(n):
            t = f"ac-known-{sp}-{i}"
            main.db.upsert_visit({"trace_id": t, "serial": "cam", "timestamp": 1000 + i, "time": "t"})
            main.db.set_label(t, sp, [], None, "confirmed")
    yield
    with main.db.tx() as c:
        c.execute("DELETE FROM visits")
        c.execute("DELETE FROM models")


def test_only_visits_every_signal_agrees_on():
    visit("ac-sure")
    doubtful = [
        visit("ac-model-less-sure", conf=0.94),
        visit("ac-vlm-other", vlm=("House Finch", 0.7)),
        visit("ac-both-other", vlm=("House Finch", 0.7), bio="American Goldfinch"),
        visit("ac-vlm-new-species", vlm=("House Finch", 0.9), bio="Blue Jay"),      # a species the model never learned
        visit("ac-no-vlm", vlm=None),
        visit("ac-vlm-only", name=None),
        visit("ac-no-box", box=False),
        visit("ac-few-visits", name="Northern Cardinal", vlm=("Northern Cardinal", 0.95)),
        visit("ac-person", name="Person", vlm=("Person", 0.95)),
        visit("ac-empty", name="Empty", vlm=(None, 0.95)),
        visit("ac-flagged", flagged=time.time()),
        visit("ac-removal", removal=time.time()),
        visit("ac-withheld", withheld=1),
        visit("ac-lens", lens=1),
        visit("ac-quiet", quiet=1),
        visit("ac-never-counted", rec=False),
        visit("ac-excluded", excluded=1),
        visit("ac-kept", triage="kept"),
    ]
    assert run()["confirmed"] == 1
    assert state("ac-sure") == "auto"
    assert {t: state(t) for t in doubtful if t != "ac-kept"} == {t: None for t in doubtful if t != "ac-kept"}
    assert state("ac-kept") == "kept"


def test_bioclip_is_a_second_opinion_too():
    """LM Studio often names a close-up wrong: BioCLIP agreeing with the model is enough."""
    visit("ac-bio", vlm=("House Finch", 0.7), bio="blue jay")
    assert run()["confirmed"] == 1 and state("ac-bio") == "auto"
    main.db.add_suggestion("ac-bio", None, "bioclip", "bioclip-2", {"species": "House Finch", "confidence": 0.7}, "")
    assert run()["returned"] == 1 and state("ac-bio") is None


def test_spot_result_keeps_what_the_station_had_said():
    c = TestClient(main.app)
    for t in ("ac-sr-1", "ac-sr-2"):
        visit(t, vlm=("House Finch", 0.7), bio="Blue Jay")
        main.db.set_visit(t, triage="spot")
        c.post(f"/api/visits/{t}/label", json={"species": "Blue Jay", "frame_ids": [], "train": False})
        assert state(t) == "spot-right"
    c.post("/api/visits/ac-sr-2/label", json={"species": "Blue Jay", "frame_ids": [], "count": 2, "train": False})
    assert state("ac-sr-2") == "spot-right"
    c.post("/api/visits/ac-sr-2/label", json={"species": "House Finch", "frame_ids": [], "train": False})
    assert state("ac-sr-2") == "spot-wrong"
    auto = c.get("/api/stats").json()["triage"]["auto"]
    assert (auto["spots_checked"], auto["spots_right"]) == (2, 1)
    now = time.time()      # labelled spot checks still count as that day's
    visit("ac-sr-3", ts=now - 700)
    main.db.set_visit("ac-sr-3", triage="auto")
    assert autoconfirm.spot_check(main.db, 2, now - 800, now, now) == 0


def test_a_second_species_waits_for_a_person(monkeypatch):
    visit("ac-two")
    real = main.recognizer.decide_visit
    monkeypatch.setattr(main.recognizer, "decide_visit", lambda t: ({**real(t)[0], "maybe": ["Squirrel"]}, *real(t)[1:]))
    assert run()["confirmed"] == 0


def test_queue_no_label_and_not_for_everyone(monkeypatch):
    """It leaves To review, but no label is saved: no training data, and not a confirmed visit for the privacy setting."""
    c = TestClient(main.app)
    visit("ac-q")
    labels = main.db.one("SELECT COUNT(*) n FROM labels")["n"]
    assert "ac-q" in ids(c, "review")
    run()
    assert "ac-q" not in ids(c, "review") and ids(c, "auto") == {"ac-q"}
    v = c.get("/api/visits/ac-q").json()
    assert v["label"] is None and v["best"]["species"] == "Blue Jay" and v["rec_species"] == "Blue Jay"
    assert main.db.one("SELECT COUNT(*) n FROM labels")["n"] == labels
    monkeypatch.setattr(settings, "public_footage", "recognised")
    assert main.public_visit("ac-q")
    monkeypatch.setattr(settings, "public_footage", "confirmed")
    assert not main.public_visit("ac-q")


def test_back_to_review_and_removed_label_stay_there():
    c = TestClient(main.app)
    visit("ac-back"), visit("ac-label")
    run()
    assert c.post("/api/visits/ac-back/unfile").status_code == 200
    assert c.post("/api/visits/ac-back/unfile").status_code == 404
    assert c.post("/api/visits/ac-label/label", json={"species": "House Finch", "frame_ids": [], "train": False}).status_code == 200
    assert "ac-label" not in ids(c, "auto")
    c.delete("/api/visits/ac-label/label")
    run()
    assert state("ac-back") == state("ac-label") == "kept"
    assert {"ac-back", "ac-label"} <= ids(c, "review")


def test_no_longer_sure_goes_back():
    visit("ac-r-removal")
    for t in ("ac-r-flag", "ac-r-model", "ac-r-same", "ac-r-limit"):
        visit(t, conf=0.96 if t == "ac-r-limit" else 0.99)
    assert run()["confirmed"] == 5
    assert run() == {"confirmed": 0, "spots": 0, "returned": 0}
    main.db.set_visit("ac-r-flag", flagged=time.time())
    main.db.set_visit("ac-r-removal", removal=time.time())
    main.db.add_suggestion("ac-r-model", None, "model", "v2", {"species": "House Finch", "confidence": 0.99}, "")
    main.db.add_suggestion("ac-r-same", None, "model", "v2", {"species": "Blue Jay", "confidence": 0.99}, "")
    assert run()["returned"] == 3 and state("ac-r-removal") is None
    assert [state(t) for t in ("ac-r-flag", "ac-r-model", "ac-r-same", "ac-r-limit")] == [None, None, "auto", "auto"]
    r = run(replace(ON, auto_confirm_min=0.98), everything=True)
    assert r["returned"] == 1 and state("ac-r-limit") is None and state("ac-r-same") == "auto"


def test_spot_checks_once_a_day_least_sure_first():
    now = time.time()
    noon = triage.day_start(now) - DAY / 2
    for t, conf in (("ac-s-1", 0.99), ("ac-s-2", 0.96), ("ac-s-3", 0.97)):
        visit(t, conf=conf, ts=noon)
    visit("ac-s-today", conf=0.95, ts=now - 1)
    s = replace(ON, auto_confirm_review_per_day=2)
    assert run(s, now=now)["spots"] == 2
    assert [state(t) for t in ("ac-s-1", "ac-s-2", "ac-s-3", "ac-s-today")] == ["auto", "spot", "spot", "auto"]
    assert run(s, now=now)["spots"] == 0
    c = TestClient(main.app)
    assert {"ac-s-2", "ac-s-3"} <= ids(c, "review")
    c.post("/api/visits/ac-s-2/label", json={"species": "Blue Jay", "frame_ids": [], "train": False})
    c.post("/api/visits/ac-s-3/label", json={"species": "House Finch", "frame_ids": [], "train": False})
    auto = c.get("/api/stats").json()["triage"]["auto"]
    assert (auto["confirmed"], auto["spots_checked"], auto["spots_right"]) == (2, 2, 1)


def test_spots_cover_each_species_first():
    rows = [{"trace_id": t, "ts": 0, "rec_species": s, "rec_conf": c}
            for t, s, c in (("a", "X", 0.95), ("b", "X", 0.96), ("c", "Y", 0.99))]
    assert autoconfirm.pick_spots(rows, 2) == ["a", "c"]
    assert autoconfirm.pick_spots(rows, 9) == ["a", "c", "b"]


def test_turned_off_puts_them_back():
    visit("ac-off")
    run()
    assert state("ac-off") == "auto"
    assert run(replace(ON, auto_confirm=False))["returned"] == 1 and state("ac-off") is None
