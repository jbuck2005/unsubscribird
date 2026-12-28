import asyncio
import io
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
from starlette.requests import Request

from conftest import JPEG, pid, trace_of
from wbs import collector as col
from wbs import main
from wbs.config import settings

CRAFTED = {"Host": "x/static/?"}     # Starlette's request.url would read this as path /static/


def secure():
    os.environ["UNSUB_AUTH"] = "on"
    os.environ["UNSUB_ADMIN_PASSWORD"] = "hunter2-bird"


def teardown_function(_):
    os.environ["UNSUB_AUTH"] = "off"
    os.environ.pop("UNSUB_ADMIN_PASSWORD", None)


def anonymous():
    return TestClient(main.app, follow_redirects=False)


def logged_in():
    c = anonymous()
    assert c.post("/login", data={"password": "hunter2-bird"}).status_code == 303
    return c


def visit(trace, species, excluded=0):
    """A visit with a clip and one frame on disk."""
    when = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)   # today, never in the future
    main.db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": when.timestamp(), "time": when.isoformat()})
    d = settings.image_dir / "visits" / trace
    d.mkdir(parents=True, exist_ok=True)
    (d / "clip.mp4").write_bytes(b"clip")
    (d / "f.jpg").write_bytes(b"frame")
    (d / "other.jpg").write_bytes(b"not a frame")
    main.db.add_frame(trace, "clip", f"visits/{trace}/f.jpg", f"visits/{trace}/f.jpg", 1.0, 0.5, 10, 10)
    main.db.set_visit(trace, clip=f"visits/{trace}/clip.mp4", rec_species=species, rec_source="model", rec_at=1,
                      excluded=excluded)
    return when


# ---- the login can't be talked out of by the Host header ------------------------
def test_unknown_host_is_refused():
    secure()
    c = anonymous()
    assert c.get("/api/stats", headers=CRAFTED).status_code == 400
    assert c.put("/api/settings", headers=CRAFTED, json={}).status_code == 400
    assert c.get("/api/public/day", headers={"Host": "rebound.example"}).status_code == 400
    assert c.get("/api/public/day", headers={"Host": "192.0.2.10:8095"}).status_code == 200
    assert c.get("/api/public/day", headers={"Host": "localhost:8095"}).status_code == 200


def test_login_check_ignores_the_host_header_on_its_own():
    """The same attack straight at the login check, in case the host allowlist is ever loosened."""
    secure()
    scope = {"type": "http", "method": "GET", "path": "/api/stats", "raw_path": b"/api/stats", "query_string": b"",
             "headers": [(b"host", b"x/static/?")], "server": ("192.0.2.10", 8095), "scheme": "http"}
    request = Request(scope)
    # Starlette before 1.x rebuilt request.url from this Host header, giving "/static/": what made this exploitable.
    # Newer versions ignore a malformed Host, but the login check must not rely on that.
    assert request.url.path in ("/static/", "/api/stats")

    async def nxt(_):
        return PlainTextResponse("reached the route")
    assert asyncio.run(main.require_login(request, nxt)).status_code == 401


# ---- what the public can see ------------------------------------------------------
@pytest.mark.parametrize("trace,species,excluded,public", [
    ("pub-jay", "Blue Jay", 0, True),
    ("pub-squirrel", "Squirrel", 0, True),
    ("hid-uncertain", "Uncertain", 0, False),
    ("hid-unknown", "Unknown bird", 0, False),
    ("hid-other", "Other animal", 0, False),
    ("hid-freetext", "a person holding a sign", 0, False),
    ("hid-empty", "Empty", 0, False),
    ("hid-excluded", "Blue Jay", 1, False),
])
def test_public_footage_needs_a_named_species(trace, species, excluded, public):
    secure()
    when = visit(trace, species, excluded)
    c = anonymous()
    listed = [trace_of(v) for v in c.get(f"/api/public/day?day={when.date().isoformat()}").json()["visits"]]
    assert (trace in listed) == public
    # Any name is sent on to the clip's real one, but only after the access check: a hidden clip is a plain 404.
    assert c.get(f"/clips/{trace}/x.mp4", follow_redirects=True).status_code == (200 if public else 404)
    assert c.get(f"/img/visits/{trace}/f.jpg").status_code == (200 if public else 404)
    you = logged_in()                                     # the review pages still see everything
    assert you.get(f"/clips/{trace}/x.mp4", follow_redirects=True).status_code == 200
    assert you.get(f"/img/visits/{trace}/f.jpg").status_code == 200


def test_only_frames_are_public_under_img():
    secure()
    visit("pub-files", "Blue Jay")
    c = anonymous()
    assert c.get("/img/visits/pub-files/f.jpg").content == b"frame"
    assert c.get("/img/visits/pub-files/clip.mp4").status_code == 404     # clips go through /clips
    assert c.get("/img/visits/pub-files/other.jpg").status_code == 404
    assert logged_in().get("/img/visits/pub-files/other.jpg").status_code == 200


def test_img_stays_inside_the_image_folder():
    secure()
    outside = settings.image_dir.parent / "secret.txt"
    outside.write_text("no")
    you = logged_in()
    for path in ("/img/../secret.txt", "/img/%2e%2e/secret.txt", "/img/..%2fsecret.txt"):
        assert you.get(path).status_code == 404


# ---- MQTT input ---------------------------------------------------------------------
class FakeResponse:
    def __init__(self, status, body=b""):
        self.status_code, self.raw = status, io.BytesIO(body)


class FakeHttp:
    def __init__(self, response):
        self.response, self.calls = response, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return self.response


def clip_visit(trace, clip_url):
    main.db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": time.time() - 100, "time": "x",
                          "clip_url": clip_url})
    return main.db.one("SELECT * FROM visits WHERE trace_id=?", trace)


def collector_with(response):
    c = col.Collector(settings, main.db)
    c.http = FakeHttp(response)
    return c


def stored(trace):
    return main.db.one("SELECT * FROM visits WHERE trace_id=?", trace)


@pytest.mark.parametrize("url", ["@evil.example/x.mp4", "/local/../api/x.mp4", "/local/a.mp4?x=1", "/local/a.mp4\n",
                                 "/api/states.mp4", "http://evil.example/local/a.mp4"])
def test_clip_url_must_be_a_local_mp4(url):
    v = clip_visit(f"badurl{abs(hash(url))}", url)
    c = collector_with(FakeResponse(200))
    c.fetch_clip(v)
    assert c.http.calls == [] and "bad clip_url" in stored(v["trace_id"])["error"]


def test_clip_download_follows_no_redirects():
    v = clip_visit("redirect1", "/local/vicohome/redirect1.mp4")
    c = collector_with(FakeResponse(302))
    c.fetch_clip(v)
    url, kw = c.http.calls[0]
    assert url == f"{settings.ha_url}/local/vicohome/redirect1.mp4" and kw["allow_redirects"] is False
    assert "clip HTTP 302" in stored("redirect1")["error"]


def test_a_download_that_isnt_a_video_is_not_kept():
    v = clip_visit("notvideo", "/local/vicohome/notvideo.mp4")
    collector_with(FakeResponse(200, b'{"internal": "json"}')).fetch_clip(v)
    d = col.visit_dir(settings, "notvideo", v["ts"])
    assert not (d / "clip.mp4").exists() and not (d / "clip.part").exists()
    assert stored("notvideo")["clip"] is None and stored("notvideo")["attempts"] == 1


def test_a_real_clip_still_downloads(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(src)], check=True)
    v = clip_visit("0000000017939693", "/local/vicohome/0000000017939693.mp4")
    collector_with(FakeResponse(200, src.read_bytes())).fetch_clip(v)
    assert stored(v["trace_id"])["clip"].endswith("0000000017939693/clip.mp4")


def test_oversized_clip_is_abandoned(tmp_path, monkeypatch):
    monkeypatch.setattr(col, "MAX_CLIP_BYTES", 10)
    with pytest.raises(RuntimeError, match="clip is over"):
        col.save_capped(io.BytesIO(b"x" * 11), tmp_path / "clip.part")


@pytest.mark.parametrize("trace", ["../../../../etc/x", "..", "a/b", "a\\b", "a.b", "a\n", "", "x" * 65, 7])
def test_bad_trace_ids_never_reach_the_filesystem(trace):
    assert not col.valid_trace(trace)
    with pytest.raises(ValueError):
        col.visit_dir(settings, trace, time.time())


def test_bad_trace_ids_are_dropped_on_arrival():
    c = col.Collector(settings, main.db)
    c.latest_image["cam"] = (b"attacker bytes", time.time())
    bad = "../../../escape"
    c.on_last("cam", {"trace_id": bad, "timestamp": time.time(), "time": "x"})
    c.on_today("cam", {"recent": [{"trace_id": bad, "time": "2026-11-06T09:00:00-05:00"}]})
    assert stored(bad) is None and "cam" not in c.latest_trace


def test_a_stored_bad_trace_id_doesnt_stop_the_queue():
    v = clip_visit("../stored", "/local/vicohome/x.mp4")
    collector_with(FakeResponse(200)).fetch_clip(v)
    assert "bad trace id" in stored("../stored")["error"]


# ---- clip retries wait out a Home Assistant restart ---------------------------------------
def test_clip_retries_back_off_for_15_minutes():
    assert col.CLIP_RETRY_AT_S[-1] == 15 * 60
    assert list(col.CLIP_RETRY_AT_S) == sorted(col.CLIP_RETRY_AT_S)
    v = {"attempts": 0, "created": 1000.0}
    assert col.clip_due(v, 1000)
    v["attempts"] = 3   # 4th try is due 40 s in
    assert not col.clip_due(v, 1039) and col.clip_due(v, 1040)
    v["attempts"] = col.MAX_CLIP_ATTEMPTS - 1   # last try at 15 min
    assert not col.clip_due(v, 1000 + 899) and col.clip_due(v, 1000 + 900)
    v["attempts"] = col.MAX_CLIP_ATTEMPTS
    assert not col.clip_due(v, 10**9)


def test_a_failed_clip_waits_for_its_next_try_then_gives_up_after_the_last():
    clip_visit("haoffline1", "/local/vicohome/haoffline1.mp4")
    c = collector_with(FakeResponse(502))
    mine = lambda: sum(url.endswith("/haoffline1.mp4") for url, _ in c.http.calls)   # other tests leave visits too
    c.process_pending()
    assert mine() == 1 and stored("haoffline1")["status"] == "new"
    c.process_pending()   # next try is 10 s after the visit arrived: not yet
    assert mine() == 1
    main.db.set_visit("haoffline1", created=time.time() - 15 * 60)   # 15 minutes later, HA still down
    for _ in range(col.MAX_CLIP_ATTEMPTS + 2):
        c.process_pending()
    assert mine() == col.MAX_CLIP_ATTEMPTS
    assert stored("haoffline1")["status"] == "failed"   # no snapshot either


def test_a_visit_that_arrives_hours_late_still_waits_for_its_clip():
    """The bridge passes a late visit on before its clip is made; the visit must not be given up on in between."""
    c = collector_with(FakeResponse(502))
    when = datetime.fromtimestamp(time.time() - 6 * 3600).astimezone().isoformat()
    late = {"trace_id": "latevisit1", "time": when, "bird": "Blue Jay"}
    c.on_today("cam", {"recent": [], "late": [late]})
    c.process_pending()
    assert stored("latevisit1")["status"] == "new"
    c.on_today("cam", {"recent": [], "late": [{**late, "clip_url": "/local/vicohome/latevisit1.mp4"}]})
    c.process_pending()
    assert any(url.endswith("/latevisit1.mp4") for url, _ in c.http.calls)
    main.db.set_visit("latevisit1", clip_url=None, attempts=0, created=time.time() - col.NO_CLIP_GRACE_S - 1)
    c.process_pending()
    assert stored("latevisit1")["status"] == "failed"   # no clip after half an hour here


# ---- after logging in, only paths on this site ------------------------------------
@pytest.mark.parametrize("target", ["//evil.example/x", "/\\evil.example/x", "/\\/evil.example", "https://evil.example",
                                    "/admin\r\nSet-Cookie: x=1", "admin"])
def test_login_never_redirects_off_the_site(target):
    secure()
    r = anonymous().post("/login", data={"password": "hunter2-bird", "next": target})
    assert r.status_code == 303 and r.headers["location"] == "/admin"


def test_login_keeps_a_plain_path():
    secure()
    r = anonymous().post("/login", data={"password": "hunter2-bird", "next": "/admin/dataset?q=1"})
    assert r.headers["location"] == "/admin/dataset?q=1"


def test_wrong_passwords_are_limited_and_a_good_login_waits_too():
    secure()
    c = anonymous()
    for _ in range(10):
        assert c.post("/login", data={"password": "wrong"}).status_code == 401
    assert c.post("/login", data={"password": "wrong"}).status_code == 429
    r = c.post("/login", data={"password": "hunter2-bird"})   # even the right one, until the window passes
    assert r.status_code == 429 and "wbs_session" not in r.cookies


def test_rate_limit_window_slides_and_forgets_clients():
    from wbs.auth import RateLimit
    rl = RateLimit(2, 60)
    rl.hit("a", now=100)
    rl.hit("a", now=110)
    assert rl.blocked("a", now=120) and not rl.blocked("b", now=120)
    assert not rl.blocked("a", now=161)       # the first hit has left the window
    rl.MAX_CLIENTS = 3
    for i in range(10):
        rl.hit(f"c{i}", now=200)
    assert len(rl._hits) <= 3


# ---- what shows without a login, requests from other sites, response headers ---------------------------------
def _visit(trace, rec_species=None, label=None):
    main.db.upsert_visit({"trace_id": trace, "timestamp": time.time(), "time": datetime.now().isoformat()})
    main.db.set_visit(trace, rec_species=rec_species)
    if label:
        main.db.set_label(trace, label, [], None, "confirmed", {}, [], train=False)


def test_confirmed_only_hides_visits_nobody_has_looked_at(monkeypatch):
    _visit("pubrec0001", rec_species="Blue Jay")
    _visit("pubcon0001", rec_species="Blue Jay", label="Blue Jay")
    assert main.public_visit("pubrec0001") and main.public_visit("pubcon0001")
    monkeypatch.setattr(settings, "public_footage", "confirmed")
    assert not main.public_visit("pubrec0001")
    assert main.public_visit("pubcon0001")
    shown = [trace_of(v) for v in TestClient(main.app).get("/api/public/day").json()["visits"]]
    assert "pubcon0001" in shown and "pubrec0001" not in shown


def test_login_for_every_page(monkeypatch):
    secure()
    c = TestClient(main.app, follow_redirects=False)
    assert c.get("/").status_code == 200
    monkeypatch.setattr(settings, "public_footage", "login")
    assert c.get("/").status_code == 303 and "/login" in c.get("/").headers["location"]
    assert c.get("/api/public/day").status_code == 401
    assert c.get("/clips/x/y.mp4").status_code == 303
    assert c.get("/login").status_code == 200 and c.get("/healthz").status_code == 200
    assert c.get("/static/style.css").status_code == 200


@pytest.mark.parametrize("headers, ok", [
    ({}, True),                                                           # curl, Home Assistant, scripts
    ({"Origin": "http://testserver"}, True),                              # our own page
    ({"Origin": "http://testserver:8095", "Host": "testserver:8095"}, True),
    ({"Origin": "https://birds.example", "X-Forwarded-Host": "birds.example", "X-Forwarded-Proto": "https"}, True),   # behind a proxy
    ({"Origin": "https://birds.example", "X-Forwarded-Host": "birds.example"}, False),  # a proxy that doesn't say https
    ({"Origin": "https://testserver"}, False),                            # the same name over https is another site
    ({"Origin": "http://testserver", "X-Forwarded-Proto": "https"}, False),             # and so is plain http for an https site
    ({"Origin": "http://evil.example"}, False),
    ({"Origin": "http://testserver:9000"}, False),                        # another app on the same computer
    ({"Origin": "null"}, False),
])
def test_changes_must_come_from_our_own_pages(headers, ok):
    r = TestClient(main.app).post("/api/visits/nosuchvisit/keep", headers=headers)
    assert (r.status_code != 403) == ok


def test_reading_is_not_held_to_an_origin():
    assert TestClient(main.app).get("/healthz", headers={"Origin": "http://evil.example"}).status_code == 200


def test_every_answer_carries_the_security_headers():
    c = TestClient(main.app)
    for path in ("/", "/healthz", "/static/style.css", "/api/nosuch"):
        h = c.get(path).headers
        assert "default-src 'self'" in h["content-security-policy"] and "frame-ancestors 'self'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff"


def test_a_new_password_ends_old_sessions():
    secure()
    old = main.auth.make_cookie()
    assert main.auth.valid(old)
    os.environ["UNSUB_ADMIN_PASSWORD"] = "another-password"
    assert not main.auth.valid(old)


def test_portrait_refuses_a_made_up_species():
    _visit("pubpor0001", rec_species="Blue Jay", label="Blue Jay")
    assert TestClient(main.app).get("/api/public/portrait/pubpor0001?species=No+such+bird").status_code == 404


def test_temperature_sensor_must_be_an_entity_id():
    from wbs import prefs
    p = prefs.BY_KEY["temp_sensor"]
    assert prefs.clean(p, "sensor.outdoor_temperature") == "sensor.outdoor_temperature"
    for bad in ("sensor.x/../../config", "../config", "sensor.x?y=1", "Sensor.Outdoor"):
        with pytest.raises(ValueError):
            prefs.clean(p, bad)


# ---- a person at the feeder stays private (0.32) -------------------------------------
def _person_visit(trace, rec_species="Blue Jay"):
    when = visit(trace, rec_species)
    fid = main.db.one("SELECT id FROM frames WHERE trace_id=?", trace)["id"]
    return when, fid


def _is_public(trace, fid):
    c = TestClient(main.app)
    shown = [trace_of(v) for v in c.get("/api/public/day").json()["visits"]]
    answers = {c.get(f"/clips/{trace}/x.mp4", follow_redirects=True).status_code,
               c.get(f"/clips/{pid(trace)}/x.mp4", follow_redirects=True).status_code,
               c.get(f"/img/visits/{trace}/f.jpg").status_code,
               c.get(f"/api/public/picture/{fid}").status_code}
    assert answers in ({200}, {404}) and (trace in shown) == (answers == {200})
    return answers == {200}


@pytest.mark.parametrize("mode", ["recognised", "confirmed"])
def test_a_visit_labelled_person_is_never_public(mode, monkeypatch):
    secure()
    monkeypatch.setattr(settings, "public_footage", mode)
    trace = f"person-{mode}"
    _, fid = _person_visit(trace)
    you = logged_in()
    own = {"Origin": "http://testserver"}
    assert you.post(f"/api/visits/{trace}/label", headers=own, json={"species": "Blue Jay", "frame_ids": [fid]}).status_code == 200
    assert _is_public(trace, fid)                                # a labelled bird shows in both settings
    assert you.post(f"/api/visits/{trace}/label", headers=own, json={"species": "Person", "frame_ids": [fid]}).status_code == 200
    assert not _is_public(trace, fid)
    assert trace not in main.portal.wanted()                     # so the portal drops it at its next pass
    assert you.get(f"/clips/{trace}/x.mp4", follow_redirects=True).status_code == 200     # with the login it is all there
    assert TestClient(main.app).post(f"/api/public/flag/{trace}", json={}).status_code == 404
    assert TestClient(main.app).get(f"/api/public/portrait/{trace}").status_code == 404


def test_a_person_beside_a_bird_keeps_the_visit_private():
    secure()
    _, fid = _person_visit("person-also")
    main.db.set_label("person-also", "Blue Jay", [fid], None, "confirmed", also_seen=["Person"])
    assert not _is_public("person-also", fid)
    _, fid = _person_visit("person-frame")
    d = settings.image_dir / "visits" / "person-frame"
    (d / "g.jpg").write_bytes(b"frame")
    second = main.db.add_frame("person-frame", "clip", "visits/person-frame/g.jpg", "visits/person-frame/g.jpg", 2.0, 0.5, 10, 10)
    main.db.set_label("person-frame", "Blue Jay", [fid, second], None, "confirmed", frame_species={second: "Person"})
    assert not _is_public("person-frame", fid)


def test_a_person_the_model_named_is_not_public_either():
    secure()
    _, fid = _person_visit("person-model", rec_species="Person")
    assert not _is_public("person-model", fid)
    _, fid = _person_visit("person-model-also")
    main.db.set_visit("person-model-also", rec_also='["Person"]')
    assert not _is_public("person-model-also", fid)


def test_person_is_on_old_species_lists_too_and_not_on_the_kids_picker(tmp_path):
    from wbs.db import DB
    old = DB(tmp_path / "old.sqlite3")
    with old.tx() as c:
        c.execute("DELETE FROM species WHERE name='Person'")
    again = DB(tmp_path / "old.sqlite3")
    assert again.one("SELECT kind FROM species WHERE name='Person'")["kind"] == "other"
    with again.tx() as c:                                        # someone's own "person" is kept, not doubled
        c.execute("UPDATE species SET name='person' WHERE name='Person'")
    assert [r["name"] for r in DB(tmp_path / "old.sqlite3").q("SELECT name FROM species WHERE LOWER(name)='person'")] == ["person"]
    assert "Person" not in [s["name"] for s in TestClient(main.app).get("/api/public/species").json()]
    assert "Person" in [s["name"] for s in TestClient(main.app).get("/api/species").json()]
    assert TestClient(main.app).get("/api/public/species-card?species=Person").status_code == 404


# ---- public pages know a visit by a random id, not the camera cloud's (0.32) ---------
def test_public_answers_hold_no_trace_id():
    secure()
    visit("cloudid0000000001", "Blue Jay")
    main.db.set_label("cloudid0000000001", "Blue Jay", [], None, "confirmed")
    c = anonymous()
    for url in ("/api/public/day", "/api/public/collection", "/api/public/species-card?species=Blue%20Jay"):
        assert "cloudid" not in c.get(url).text, url
    tile = next(v for v in c.get("/api/public/day").json()["visits"] if trace_of(v) == "cloudid0000000001")
    assert len(tile["id"]) == 16 and tile["clip"].startswith(f"/clips/{tile['id']}/")
    assert c.get(tile["clip"]).status_code == 200 and c.get(tile["poster"]).content == b"frame"
    old = c.get("/clips/cloudid0000000001/x.mp4")               # a link from before still plays: sent on to the new one
    assert old.status_code == 302 and old.headers["location"] == tile["clip"]
    assert c.post(f"/api/public/flag/{tile['id']}", json={}).status_code == 200


def test_old_visits_get_a_public_id(tmp_path):
    from wbs.db import DB
    db = DB(tmp_path / "ids.sqlite3")
    for t in ("idsold1", "idsold2"):
        db.upsert_visit({"trace_id": t, "timestamp": 1.0})
    with db.tx() as c:
        c.execute("UPDATE visits SET pid=NULL")
    ids = [r["pid"] for r in DB(tmp_path / "ids.sqlite3").q("SELECT pid FROM visits")]
    assert len(set(ids)) == 2 and all(len(i) == 16 for i in ids)


def test_public_pictures_are_only_kept_frames_of_public_visits():
    secure()
    visit("pic-hidden", "Uncertain")
    visit("pic-shown", "Blue Jay")
    hidden = main.db.one("SELECT id FROM frames WHERE trace_id='pic-hidden'")["id"]
    shown = main.db.one("SELECT id FROM frames WHERE trace_id='pic-shown'")["id"]
    c = anonymous()
    assert c.get(f"/api/public/picture/{hidden}").status_code == 404 and c.get("/api/public/picture/999999").status_code == 404
    assert c.get(f"/api/public/picture/{shown}").status_code == 200
    with main.db.tx() as cx:
        cx.execute("UPDATE frames SET rejected=1 WHERE id=?", (shown,))
    assert c.get(f"/api/public/picture/{shown}").status_code == 404


# ---- request size, logout, caches, limits (0.32) --------------------------------------
def test_an_oversized_request_is_refused_before_it_is_read():
    secure()
    visit("big-body", "Blue Jay")
    c = anonymous()
    big = b'{"note": "' + b"A" * (main.MAX_BODY + 10) + b'"}'
    json_type = {"Content-Type": "application/json"}
    assert c.post("/api/public/flag/big-body", content=big, headers=json_type).status_code == 413
    assert c.post("/api/public/flag/big-body", content=iter([big[:1000], big[1000:]]), headers=json_type).status_code == 413  # no length given
    assert c.post("/login", data={"password": "B" * (main.MAX_BODY + 10)}).status_code == 413
    assert main.db.one("SELECT flagged FROM visits WHERE trace_id='big-body'")["flagged"] is None
    assert c.post("/api/public/flag/big-body", content=iter([b'{"note":', b' "jay"}']), headers=json_type).status_code == 200
    assert c.post("/api/public/flag/big-body", json={"note": "x" * 5000}).status_code == 422


def test_logging_out_ends_the_session_for_copies_of_the_cookie_too():
    secure()
    you = logged_in()
    copy = you.cookies.get(main.COOKIE)
    other = logged_in()                                          # another device stays logged in
    assert you.get("/logout").status_code == 303                 # a link, as another site could make you follow
    assert you.get("/api/stats").status_code == 200              # ...logs nobody out
    assert you.post("/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert you.get("/api/stats").status_code == 200
    assert 'method="post" action="/logout"' in you.get("/admin").text
    assert you.post("/logout").status_code == 303                # only the button does
    thief = anonymous()
    thief.cookies.set(main.COOKIE, copy)
    assert thief.get("/api/stats").status_code == 401
    assert other.get("/api/stats").status_code == 200
    before = dict(main.auth.ended())
    main.auth.end("not-a-cookie")                                # only our own cookies are noted
    main.auth.end(main.auth.make_cookie(now=time.time() - main.MAX_AGE - 5))
    assert main.auth.ended() == before
    fresh = type(main.auth)(settings.data_dir)                   # the list is on disk: a restart keeps it
    assert not fresh.valid(copy) and fresh.valid(other.cookies.get(main.COOKIE))


def test_a_cookie_without_a_session_number_is_not_accepted():
    import base64
    import hashlib
    import hmac
    secure()
    msg = f"admin|{int(time.time()) + 3600}".encode()            # the form before 0.32
    old = base64.urlsafe_b64encode(msg + b"|" + hmac.new(main.auth.key(), msg, hashlib.sha256).digest()).decode()
    assert not main.auth.valid(old)


def test_nothing_behind_the_login_may_be_kept_by_a_cache():
    secure()
    visit("cache-hidden", "Uncertain")
    visit("cache-shown", "Blue Jay")
    you, anyone = logged_in(), anonymous()
    for url in ("/api/stats", "/admin", "/api/visits?queue=all"):
        assert you.get(url).headers["cache-control"] == "private, no-store", url
    assert anyone.get("/api/stats").headers["cache-control"] == "private, no-store"      # the refusal too
    for url in ("/img/visits/cache-hidden/f.jpg", f"/clips/{pid('cache-hidden')}/x.mp4"):
        assert you.get(url, follow_redirects=True).headers["cache-control"] == "private", url
    for url in ("/", "/api/public/day", "/static/style.css", "/img/visits/cache-shown/f.jpg"):
        assert "private" not in anyone.get(url).headers.get("cache-control", ""), url


def test_queue_pages_and_names_have_limits():
    for i in range(3):
        visit(f"lim{i}", "Blue Jay")
    c = TestClient(main.app)
    assert c.get("/api/visits?queue=all&limit=-1").json()["visits"] == []
    assert len(c.get("/api/visits?queue=all&limit=2&offset=-5").json()["visits"]) == 2
    assert c.post("/api/visits/more", json={"loaded": [], "queue": "all", "limit": -1}).json()["visits"] == []
    assert c.post("/api/species", json={"name": "x" * 81}).status_code == 422
    assert c.post("/api/species", json={"name": "Limpkin", "scientific": "x" * 121}).status_code == 422


def test_public_answers_are_kept_for_a_few_seconds(monkeypatch):
    visit("kept1", "Blue Jay")
    monkeypatch.setattr(main.public_cache, "seconds", 60.0)
    main.public_cache.clear()
    c = TestClient(main.app)
    count = lambda: c.get("/api/public/day").json()["counts"].get("Blue Jay", 0)  # noqa: E731
    n = count()
    visit("kept2", "Blue Jay")                                   # the camera brought one in: shows a moment later
    assert count() == n
    for odd in ("No such bird", "Another one"):                  # made-up names share one kept answer
        assert c.get(f"/api/public/day?species={odd}").json() == {**c.get("/api/public/day?species=x").json(), "species": odd}
    assert len(main.public_cache._kept) == 2
    assert c.post("/api/visits/kept2/exclude", json={"excluded": False}).status_code == 200    # a change through the site
    assert count() == n + 1
    monkeypatch.setattr(settings, "public_footage", "confirmed")  # the setting is part of what is kept
    assert count() < n                                           # kept1 has no label
    main.public_cache.clear()


def test_a_snapshot_must_be_a_picture():
    assert col.is_picture(JPEG)
    for bad in (b"", b"\xff\xd8not really", b"<html><script>alert(1)</script>", b"GIF89a" + b"\0" * 50):
        assert not col.is_picture(bad)
    assert not col.is_picture(JPEG + b"\0" * col.MAX_SNAPSHOT_BYTES)
    c = main.collector
    c.latest_image.pop("camsnap", None)
    c.on_image("camsnap", b"<html>")
    assert "camsnap" not in c.latest_image
    c.on_image("camsnap", JPEG)
    assert c.latest_image["camsnap"][0] == JPEG
    c.latest_image.pop("camsnap", None)


def test_csv_cells_cannot_be_formulas():
    from wbs import ebird, feederwatch
    assert feederwatch.plain_cell("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    assert [feederwatch.plain_cell(v) for v in ("+1", "-1", "@x", "Blue Jay", -75.7, 3)] == ["'+1", "'-1", "'@x", "Blue Jay", "-75.7", "3"]
    assert ebird.clean("=1+1, \"x\"") == "'=1+1 x" and ebird.clean(-75.7) == "-75.7"
    out = feederwatch.to_csv({"days": ["2026-01-01"], "species": [
        {"species": "=cmd", "max": 2, "days": {"2026-01-01": 2}, "visits": 1, "source": "label"}]})
    assert "\n'=cmd,2,2,1,label" in out.replace("\r", "")


def test_the_server_takes_no_forwarding_headers_on_trust(monkeypatch, tmp_path):
    from wbs import start
    seen = []
    monkeypatch.setattr(start, "MEMINFO", tmp_path / "missing")
    monkeypatch.setattr(start.os, "environ", {})
    monkeypatch.setattr(start.os, "execvp", lambda f, args: seen.extend(args))
    start.main()
    assert "--no-proxy-headers" in seen and "--proxy-headers" not in seen and "--forwarded-allow-ips" not in seen


def test_review_saves_a_person_at_once():
    """"Human (h)" on Review saves the label right away, button and key: a person isn't shown until Confirm."""
    js = (Path(main.__file__).parent / "static" / "app.js").read_text()
    assert 'if (a === "Person") this.save(v, el);' in js
    assert 'else if (k === "h") { this.pickSpecies(v, el, "Person"); this.save(v, el); }' in js
