"""A second look at clips that seem empty (secondlook.py). All clips are made up."""
import json
import subprocess
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from test_mixed import Sink, mixed_visit
from test_train import CENTRES, DIM, RNG, FakeEmbedder, add_visit, unit
from wbs import birds, frames, main, secondlook, triage
from wbs import collector as col
from wbs.config import settings
from wbs.embed import EMBEDDER, to_blob
from wbs.recognition import Recognizer
from wbs.train import Trainer

JAY, CHICKADEE = "Blue Jay", "Black-capped Chickadee"
VIEW = np.random.default_rng(5).integers(60, 200, (18, 32)).astype(np.uint8).repeat(20, 0).repeat(20, 1)     # 640x360
START = (0.0, 0.15)            # when the bird is there, in seconds: gone before the picker's first moment


def make_clip(path, there=None, box=(260, 100, 380, 220), seconds=6, rate=15):
    """A feeder with a running clock in the corner, and a dark bird in `box` for the seconds `there`."""
    rng, out = np.random.default_rng(6), []
    for i in range(seconds * rate):
        f = VIEW.copy()
        f[16:28, 20:170] = rng.choice([40, 230], (3, 25)).astype(np.uint8).repeat(4, 0).repeat(6, 1)     # the clock's digits
        if there and there[0] <= i / rate < there[1]:
            x1, y1, x2, y2 = box
            f[y1:y2, x1:x2] = 10
        out.append(f)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "640x360", "-r", str(rate), "-i", "-",
                    "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", str(path)], input=np.array(out).tobytes(), check=True)
    return path


@pytest.mark.parametrize("there, box", [(START, (260, 100, 380, 220)), ((5.8, 6), (260, 100, 380, 220)),
                                        ((3.1, 3.3), (260, 100, 380, 220)), (START, (30, 0, 110, 60))])   # behind the clock
def test_finds_a_bird_that_was_there_for_a_moment(tmp_path, there, box):
    clip = make_clip(tmp_path / "clip.mp4", there, box)
    small, times = secondlook.every_frame(clip)
    assert len(small) == len(times) == 90 and times[0] == 0
    i, share, found = secondlook.clearest(small)
    assert there[0] - .01 <= times[i] < there[1] and share > frames.QUIET_BLOB
    assert found[0] * 640 < box[2] and found[2] * 640 > box[0] and found[1] * 360 < box[3] and found[3] * 360 > box[1]


def test_an_empty_clip_has_nothing(tmp_path):
    assert secondlook.clearest(secondlook.every_frame(make_clip(tmp_path / "clip.mp4"))[0]) is None


def visit_with_clip(trace, there, ts=None):
    ts = ts or time.time() - 60
    main.db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": ts, "time": "x", "clip_url": f"/local/{trace}.mp4"})
    main.db.set_visit(trace, clip_cut=0.0)
    return make_clip(col.visit_dir(settings, trace, ts) / "clip.mp4", there)


def brief_frames(trace):
    return main.db.q("SELECT * FROM frames WHERE trace_id=? AND brief>0 AND rejected=0", trace)


def test_nothing_moved_gets_a_second_look():
    c = col.Collector(settings, main.db)
    for trace, there, quiet in (("slbird", START, 0), ("slempty", None, 1)):
        visit_with_clip(trace, there)
        c.fetch_clip(main.db.one("SELECT * FROM visits WHERE trace_id=?", trace))
        v = main.db.one("SELECT * FROM visits WHERE trace_id=?", trace)
        assert (v["quiet"], v["status"]) == (quiet, "prelabelled" if quiet else "frames") and v["looked"], v["error"]
        assert len(brief_frames(trace)) == 1 - quiet
    f = brief_frames("slbird")[0]
    assert f["t"] < 0.15 and (settings.image_dir / f["path"]).exists() and (settings.image_dir / f["thumb"]).exists()
    assert json.loads(f["motion_box"])[0] == pytest.approx(260 / 640, abs=0.02)
    assert secondlook.look(main.db, settings.image_dir, "slbird") is None           # once
    # A clip that turns out longer gets new frames; the one found stays.
    c.repick_frames("slbird", settings.image_dir / main.db.one("SELECT clip FROM visits WHERE trace_id='slbird'")["clip"])
    assert [r["id"] for r in brief_frames("slbird")] == [f["id"]]


def test_a_broken_clip_leaves_the_visit_as_it_was():
    clip = visit_with_clip("slbroken", START)
    main.db.add_frame("slbroken", "clip", str((clip.parent / "f0010.jpg").relative_to(settings.image_dir)), None, 1.0, .1, 640, 360)
    clip.write_bytes(b"no video")
    assert secondlook.look(main.db, settings.image_dir, "slbroken") is None and not brief_frames("slbroken")


@pytest.fixture(scope="module")
def trainer(tmp_path_factory):
    main.embed_worker.embedder = FakeEmbedder()
    for i in range(5):
        for s in (CHICKADEE, JAY, "Empty"):
            add_visit(f"sl{s[:3]}{i}", s)
    t = Trainer(main.db, main.embed_worker, tmp_path_factory.mktemp("models"))
    t.train()
    yield t
    with main.db.tx() as c:
        for table in ("labels", "models", "visits"):
            c.execute(f"DELETE FROM {table}")


def embed(fid, species):
    views = unit(CENTRES[species] + RNG.normal(scale=0.2, size=(4, DIM)))
    with main.db.tx() as c:
        c.execute("INSERT INTO embeddings(frame_id, embedder, views, dim, data, created, version) VALUES (?,?,4,?,?,?,2)",
                  (fid, EMBEDDER, DIM, to_blob(views), time.time()))
        c.execute("INSERT INTO detections(frame_id, source, x1, y1, x2, y2, created) VALUES (?,'motion',.4,.3,.6,.6,0)", (fid,))


def seems_empty(trace, there):
    _, ids = mixed_visit(trace, "Empty", "Empty", n_main=0, n_other=3)
    make_clip(settings.image_dir / main.db.one("SELECT clip FROM visits WHERE trace_id=?", trace)["clip"], there)
    return ids


def answer(trace):
    return main.db.one("SELECT species FROM suggestions WHERE trace_id=? AND source='model'", trace)


def test_the_models_empty_waits_for_a_second_look(trainer):
    seems_empty("slwait", (3.1, 3.3))
    main.embed_worker.suggest_visit("slwait")
    rec = Recognizer(settings, main.db, Sink(), canonical=lambda n: n)
    (f,) = brief_frames("slwait")
    assert answer("slwait") is None and not rec.ready(main.db.one("SELECT * FROM visits WHERE trace_id='slwait'"), True)
    embed(f["id"], CHICKADEE)
    main.embed_worker.suggest_visit("slwait")
    v = main.db.one("SELECT * FROM visits WHERE trace_id='slwait'")
    assert answer("slwait")["species"] == "Empty" and rec.ready(v, True)                 # three empty frames outvote it
    d = rec.recognize(v)
    assert (d["species"], d["guess"], d["also"]) == ("Uncertain", CHICKADEE, [])
    assert rec.best_frame("slwait")["id"] == f["id"]
    main.db.add_suggestion("slwait", None, "vlm", "m", {"bird_present": False, "confidence": .95}, "")
    assert not triage.sure_empty(main.db, v, True)
    assert TestClient(main.app).get("/api/visits/slwait").json()["best"]["species"] == CHICKADEE


def test_an_empty_visit_stays_empty(trainer):
    seems_empty("slnone", None)
    main.embed_worker.suggest_visit("slnone")
    assert answer("slnone")["species"] == "Empty" and not brief_frames("slnone")
    # Something small moved, and the model is sure that it is nothing.
    seems_empty("slshade", (3.1, 3.3))
    main.embed_worker.suggest_visit("slshade")
    embed(brief_frames("slshade")[0]["id"], "Empty")
    main.embed_worker.suggest_visit("slshade")
    with main.db.tx() as c:
        c.execute("UPDATE frame_birds SET confidence=.99 WHERE species='Empty'")
        c.execute("UPDATE frames SET brief=.002 WHERE brief>0")
    rec = Recognizer(settings, main.db, Sink(), canonical=lambda n: n)
    assert rec.decide_visit("slnone")[0]["species"] == rec.decide_visit("slshade")[0]["species"] == "Empty"
    card = TestClient(main.app).get("/api/visits/slshade").json()
    assert card["best"]["species"] == "Empty" and not card["glimpse"]


def test_a_frame_that_already_shows_it_is_marked(trainer):
    """The picker's own frame has it, but the model calls it Empty and the others outvote it anyway."""
    ids = seems_empty("slsame", None)
    with main.db.tx() as c:
        c.execute("UPDATE frames SET t=1.9 WHERE id=?", (ids[2],))
    make_clip(settings.image_dir / main.db.one("SELECT clip FROM visits WHERE trace_id='slsame'")["clip"], (1.9, 2.0))
    main.embed_worker.suggest_visit("slsame")
    assert [f["id"] for f in brief_frames("slsame")] == [ids[2]] and answer("slsame")["species"] == "Empty"
    d = Recognizer(settings, main.db, Sink(), canonical=lambda n: n).decide_visit("slsame")[0]
    assert (d["species"], d["guess"]) == ("Uncertain", None)
    card = TestClient(main.app).get("/api/visits/slsame").json()      # Confirm all must not save it as Empty
    assert card["glimpse"] and card["best"] is None


def test_the_picture_is_the_moment_that_was_found(trainer, monkeypatch):
    """By the frame's number: times can be off by one, and a frame the visit has can show the moment just after the bird."""
    from PIL import Image
    ids = seems_empty("slexact", (3.1, 3.19))      # one frame of the clip, at 3.13 s
    with main.db.tx() as c:
        c.execute("UPDATE frames SET t=3.15 WHERE id=?", (ids[2],))       # shows the next one, at 3.2 s
    real = secondlook.every_frame
    monkeypatch.setattr(secondlook, "every_frame", lambda clip: (real(clip)[0], [t + .01 for t in real(clip)[1]]))
    fid = secondlook.look(main.db, settings.image_dir, "slexact")
    assert fid not in ids
    f = main.db.one("SELECT * FROM frames WHERE id=?", fid)
    for path, size in ((f["path"], (640, 360)), (f["thumb"], (480, 270))):
        img = Image.open(settings.image_dir / path).convert("L")
        assert img.size == size and img.getpixel((size[0] // 2, int(size[1] * .44))) < 40       # the dark bird


def test_a_retrain_and_known_visits_get_no_second_look(trainer):
    seems_empty("slold", (3.1, 3.3))
    trainer.predict_all()
    assert answer("slold")["species"] == "Empty" and not brief_frames("slold")
    main.db.set_visit("slold", rec_at=time.time())
    main.embed_worker.suggest_visit("slold")
    assert not brief_frames("slold")


def row(species, conf, by="model", frame=1, brief=.002, boxed=False, score=0):
    return {"frame": frame, "n": 0, "by": by, "species": species, "confidence": conf, "boxed": boxed, "brief": brief, "score": score}


def test_brief_animal():
    look, R = birds.brief_animal, birds.RULE
    assert look([]) is None and look([row(JAY, 1, brief=0)]) is None and look([row("Empty", R.empty)]) is None
    assert look([row(JAY, .6), row(CHICKADEE, .7)]) == (CHICKADEE, .7)
    assert look([row("Empty", .56)]) == look([row(JAY, .4)]) == (None, None)             # too blurred to name
    assert look([row("Empty", 1, boxed=True, score=R.box)]) == (None, None)
    assert look([row("Empty", 1, boxed=True, score=.15)]) is None                        # a perch
    assert look([row("Empty", 1, brief=R.change)]) == (None, None)                       # big enough, whatever the model says
    e = {"species": "Empty", "source": "lmstudio", "confidence": .9, "guess": None}
    assert birds.add_others(e, {}, None, (JAY, .7)) == {"species": "Uncertain", "source": "uncertain", "confidence": .7,
                                                        "guess": JAY, "also": [], "maybe": []}
    u = {"species": "Uncertain", "source": "uncertain", "confidence": .6, "guess": "Empty"}
    assert birds.add_others(u, {}, None, (JAY, .7))["guess"] == JAY and birds.add_others(u, {}, None, None)["guess"] == "Empty"
    j = {"species": JAY, "source": "model", "confidence": .9, "guess": None}
    assert birds.add_others(j, {}, None, (CHICKADEE, 1))["species"] == JAY


def grows(trace, seconds=10, there=(9.8, 10)):
    """Home Assistant has a longer clip now, with a bird as it ends."""
    clip = settings.image_dir / main.db.one("SELECT clip FROM visits WHERE trace_id=?", trace)["clip"]
    make_clip(clip, there, seconds=seconds)
    col.Collector(settings, main.db).repick_frames(trace, clip)
    return main.db.one("SELECT * FROM visits WHERE trace_id=?", trace)


@pytest.mark.parametrize("quiet", [0, 1])
def test_a_clip_that_grew_is_looked_at_again(trainer, quiet, monkeypatch):
    """The visit was called Empty and filed; the part that came later shows a bird."""
    trace = f"slgrew{quiet}"
    seems_empty(trace, None)
    if quiet:
        main.db.add_suggestion(trace, None, "motion", "frame-picker", {"bird_present": False, "species": "Empty", "confidence": .9}, "")
        secondlook.look(main.db, settings.image_dir, trace)
    else:
        main.embed_worker.suggest_visit(trace)
    # Two days old: recognition itself only takes visits of the last hours.
    then = time.time() - 2 * 86400
    main.db.set_visit(trace, quiet=quiet, rec_species="Empty", rec_at=then, ts=then, triage="filed")
    assert not brief_frames(trace)
    v = grows(trace)
    (f,) = brief_frames(trace)
    assert f["t"] > 9.7 and (v["quiet"], v["status"], v["rec_at"], v["triage"]) == (0, "frames", then, None)
    rec = Recognizer(settings, main.db, Sink(), canonical=lambda n: n)
    monkeypatch.setattr(rec, "best_frame", lambda *a: None)      # the trainer's visits have no pictures
    main.db.set_visit(trace, status="prelabelled")
    rec.run_once()                                       # not before the model has seen the new frames
    assert main.db.one("SELECT rec_species FROM visits WHERE trace_id=?", trace)["rec_species"] == "Empty"
    for r in main.db.q("SELECT id FROM frames WHERE trace_id=? AND kind='clip' AND rejected=0", trace):
        embed(r["id"], CHICKADEE if r["id"] == f["id"] else "Empty")
    main.embed_worker.suggest_visit(trace)
    rec.run_once()
    v = main.db.one("SELECT * FROM visits WHERE trace_id=?", trace)
    assert (v["rec_species"], v["rec_guess"]) == ("Uncertain", CHICKADEE) and v["rec_at"] > v["looked"]
    assert not [t for t, p in rec.publish.msgs if t.endswith(("/event", "/sighting")) and trace in str(p)]          # not announced again
    # It grows once more, with nothing new in it: the visit is left alone.
    assert grows(trace, 11, (9.8, 10))["status"] == "prelabelled" and len(brief_frames(trace)) == 1


def test_a_visit_confirmed_during_the_second_look_is_left_alone(trainer, monkeypatch):
    ids = seems_empty("slrace", None)
    main.embed_worker.suggest_visit("slrace")
    main.db.set_visit("slrace", rec_species="Empty", rec_at=5, triage="kept")

    def look(db, folder, trace):
        db.set_label(trace, "Empty", ids, None, "confirmed")
        return ids[0]
    monkeypatch.setattr(secondlook, "look", look)
    before = main.db.one("SELECT quiet, status, rec_at, triage FROM visits WHERE trace_id='slrace'")
    col.Collector(settings, main.db).look_again("slrace")
    after = main.db.one("SELECT quiet, status, rec_at, triage FROM visits WHERE trace_id='slrace'")
    assert tuple(after) == tuple(before) and answer("slrace")


def test_a_clip_that_grew_with_nothing_in_it_stays_empty(trainer):
    seems_empty("slgrewno", None)
    main.embed_worker.suggest_visit("slgrewno")
    main.db.set_visit("slgrewno", rec_species="Empty", rec_at=5, triage="filed")
    v = grows("slgrewno", there=None)
    assert (v["rec_at"], v["triage"]) == (5, "filed") and v["looked"] and not brief_frames("slgrewno")


def test_a_moment_the_model_already_saw_does_not_wait_for_it(trainer, monkeypatch):
    ids = seems_empty("slseen", None)
    main.embed_worker.suggest_visit("slseen")
    main.db.set_visit("slseen", rec_species="Empty", rec_at=5)
    monkeypatch.setattr(secondlook, "look", lambda db, folder, trace: ids[0])
    col.Collector(settings, main.db).look_again("slseen")
    v = main.db.one("SELECT * FROM visits WHERE trace_id='slseen'")
    assert v["looked"] > v["rec_at"] == 5 and answer("slseen")["species"] == "Empty"
    main.db.set_visit("slseen", status="prelabelled")
    assert Recognizer(settings, main.db, Sink(), canonical=lambda n: n).ready(main.db.one("SELECT * FROM visits WHERE trace_id='slseen'"), True)
