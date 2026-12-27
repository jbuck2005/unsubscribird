import os
import time
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from wbs import auth, main
from conftest import trace_of
from wbs.config import settings


def secure(password="hunter2-bird"):
    os.environ["UNSUB_AUTH"] = "on"
    os.environ["UNSUB_ADMIN_PASSWORD"] = password


def teardown_function(_):
    os.environ["UNSUB_AUTH"] = "off"
    os.environ.pop("UNSUB_ADMIN_PASSWORD", None)


def test_settings_need_login_but_the_kids_page_does_not():
    secure()
    c = TestClient(main.app, follow_redirects=False)
    for path in ("/admin", "/admin/dataset", "/admin/model", "/admin/patterns", "/admin/gallery", "/admin/status"):
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    assert c.get("/api/visits").status_code == 401
    assert c.post("/api/model/train").status_code == 401
    assert c.post("/api/visits/x/label", json={"species": "Blue Jay", "frame_ids": [1]}).status_code == 401
    assert c.get("/").status_code == 200 and "Who came to the feeder" in c.get("/").text
    assert c.get("/api/public/day").status_code == 200
    assert c.get("/static/kids.js").status_code == 200
    assert c.get("/login").status_code == 200


def test_login_cookie_and_logout():
    secure()
    c = TestClient(main.app, follow_redirects=False)
    bad = c.post("/login", data={"password": "nope", "next": "/admin/model"})
    assert bad.status_code == 401 and "main.auth" not in bad.text
    ok = c.post("/login", data={"password": "hunter2-bird", "next": "/admin/model"})
    assert ok.status_code == 303 and ok.headers["location"] == "/admin/model"
    assert c.get("/admin/model").status_code == 200 and c.get("/api/stats").status_code == 200
    evil = c.post("/login", data={"password": "hunter2-bird", "next": "//evil.example"})
    assert evil.headers["location"] == "/admin"                         # no off-site redirect
    c.post("/logout")
    c.cookies.clear()
    assert c.get("/api/stats").status_code == 401


def test_two_stations_on_one_computer_keep_their_own_logins(monkeypatch, tmp_path):
    assert auth.COOKIE == auth.cookie_name("unsubscribird") == "wbs_session"      # one station: as before
    second = auth.cookie_name("second station")
    assert second == "wbs_session_second_station"
    secure()
    other = auth.Auth(tmp_path).make_cookie()                 # the first station's login, same password
    for part in (main, auth):
        monkeypatch.setattr(part, "COOKIE", second)
    c = TestClient(main.app, follow_redirects=False)
    c.cookies.set("wbs_session", other)
    assert c.get("/api/stats").status_code == 401             # it doesn't open the second...
    ok = c.post("/login", data={"password": "hunter2-bird", "next": "/admin"})
    assert ok.headers["set-cookie"].startswith(f"{second}=") and c.get("/api/stats").status_code == 200
    out = c.post("/logout").headers.get_list("set-cookie")     # ...and logging out of the second leaves it alone
    assert out and all(h.startswith(f"{second}=") for h in out)
    c = TestClient(main.app, follow_redirects=False)
    c.cookies.set("wbs_session", main.auth.make_cookie())     # this station's login from before the name changed
    assert c.get("/api/stats").status_code == 200
    assert {h.split("=")[0] for h in c.post("/logout").headers.get_list("set-cookie")} == {second, "wbs_session"}


def test_cookie_signature_and_expiry():
    a = main.auth
    good = a.make_cookie()
    assert a.valid(good)
    assert not a.valid(good[:-4] + "AAAA")                              # tampered
    assert not a.valid(a.make_cookie(now=time.time() - 31 * 86400))     # expired
    assert not a.valid("garbage") and not a.valid(None)


def test_no_password_means_locked():
    os.environ["UNSUB_AUTH"] = "on"
    os.environ.pop("UNSUB_ADMIN_PASSWORD", None)
    c = TestClient(main.app, follow_redirects=False)
    assert "isn't set up yet" in c.get("/login").text
    assert c.post("/login", data={"password": "", "next": "/admin"}).status_code == 401


def test_old_links_redirect():
    c = TestClient(main.app, follow_redirects=False)
    assert c.get("/?visit=abc").headers["location"] == "/admin?visit=abc"
    assert c.get("/gallery?species=Blue%20Jay").headers["location"] == "/?species=Blue%20Jay"
    assert c.get("/dataset").headers["location"] == "/admin/dataset"


def test_public_day_lists_bird_clips_newest_first():
    # The first seconds of today. Anything later would be "the future" for a test that runs just after midnight
    # and treats the newest visit as its own (test_recognition's today summary), as happened on CI at 00:06.
    noon = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    def mk(trace, when, species):
        main.db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": when.timestamp(), "time": when.isoformat()})
        p = settings.image_dir / "visits" / trace
        p.mkdir(parents=True, exist_ok=True)
        main.db.add_frame(trace, "clip", f"visits/{trace}/f.jpg", f"visits/{trace}/f_thumb.jpg", 1.0, 0.5, 10, 10)
        main.db.set_visit(trace, clip=f"visits/{trace}/clip.mp4", rec_species=species, rec_source="model", rec_at=1)
    mk("kid1", noon, "Blue Jay")
    mk("kid2", noon + timedelta(seconds=1), "Uncertain")
    main.db.set_label("kid2", "Unknown bird", [], None, "confirmed")     # a human looked: a mystery bird is fine
    mk("kid3", noon + timedelta(seconds=2), "Empty")
    d = TestClient(main.app).get(f"/api/public/day?day={noon.date().isoformat()}").json()
    mine = [v for v in d["visits"] if trace_of(v).startswith("kid")]
    assert [trace_of(v) for v in mine] == ["kid2", "kid1"]             # newest first, no Empty
    assert mine[0]["species"] == "Mystery bird" and mine[1]["clip"].endswith("_blue-jay.mp4")
    assert "trace_id" not in mine[1] and "kid1" not in str(mine[1])      # nothing of the camera's in a public answer
    assert mine[1]["poster"].startswith("/api/public/picture/") and mine[1]["dot"]
    # Somewhere to read about each species; none for a mystery bird.
    assert d["about"]["Blue Jay"] == {"Wikipedia": "https://en.wikipedia.org/wiki/Cyanocitta_cristata",
                                      "All About Birds": "https://www.allaboutbirds.org/guide/Blue_Jay"}
    assert "Mystery bird" not in d["about"]


def test_public_day_shows_visits_without_a_clip():
    """Most visits have no clip when the camera bridge can't fetch one. Home still shows them (with their snapshot)
    so its count matches the gallery; only the clip link is missing."""
    when = datetime.now().replace(hour=0, minute=0, second=3, microsecond=0)
    trace = "kid-noclip"
    main.db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": when.timestamp(), "time": when.isoformat()})
    p = settings.image_dir / "visits" / trace
    p.mkdir(parents=True, exist_ok=True)
    (p / "snap.jpg").write_bytes(b"snapshot")
    main.db.add_frame(trace, "snapshot", f"visits/{trace}/snap.jpg", f"visits/{trace}/snap.jpg", None, None, None, None)
    main.db.set_visit(trace, rec_species="Blue Jay", rec_source="model", rec_at=1)
    main.db.set_label(trace, "Black-capped Chickadee", [], None, "confirmed")
    c = TestClient(main.app)
    d = c.get(f"/api/public/day?day={when.date().isoformat()}").json()
    mine = [v for v in d["visits"] if trace_of(v) == trace]
    assert len(mine) == 1 and mine[0]["species"] == "Black-capped Chickadee"
    assert mine[0]["clip"] is None and c.get(mine[0]["poster"]).content == b"snapshot"
    assert d["counts"]["Black-capped Chickadee"] >= 1
    assert c.get(mine[0]["poster"]).status_code == 200          # its picture is public
    assert c.get(f"/clips/{trace}/x.mp4").status_code == 404     # there is no clip to play


def test_pages_carry_the_theme_script_and_only_a_rough_place(monkeypatch):
    """Light and dark follow the sun near the feeder. No page, script or public answer has the place from Settings:
    only the nearest even degrees."""
    monkeypatch.setattr(settings, "sun_lat", 44.3172)
    monkeypatch.setattr(settings, "sun_lon", -78.6519)
    c = TestClient(main.app)
    pages = [c.get(p) for p in ("/", "/login", "/collection")] + [c.get(p) for p in ("/admin/model", "/admin")]
    for r in pages:
        assert r.status_code == 200 and "/static/theme.js" in r.text and 'data-sun="44,-78"' in r.text
        assert 'id="theme-toggle"' in r.text or r.url.path == "/login"
    seen = pages + [c.get(p) for p in ("/static/theme.js", "/static/kids.js", "/api/public/day", "/api/public/species",
                                       "/api/public/collection", "/healthz")]
    for r in seen:
        assert r.status_code == 200
        for secret in ("44.3", "78.6", "data-lat", "data-lon"):
            assert secret not in r.text, (r.url.path, secret)
    for (lat, lon), rough in {(45.42, -75.70): "46,-76", (-33.87, 151.21): "-34,152", (0.4, -0.4): "0,0",
                              (89.9, 179.9): "90,180", (51.0, -1.0): "52,0"}.items():
        monkeypatch.setattr(settings, "sun_lat", lat)
        monkeypatch.setattr(settings, "sun_lon", lon)
        assert settings.sun_rough == rough


def test_kids_wrong_bird_uses_the_review_species_picker():
    """The kids' "Wrong bird?" box offers the same species autocomplete as Review, from a public list that holds
    names and seasons only (no counts or labels: that page needs no login)."""
    secure()
    c = TestClient(main.app)
    kids = c.get("/").text
    assert kids.index("/static/species-ac.js") < kids.index("/static/kids.js")
    assert c.get("/static/species-ac.js").status_code == 200
    teardown_function(None)
    review = c.get("/admin").text
    assert review.index("/static/species-ac.js") < review.index("/static/app.js")
    secure()
    sp = c.get("/api/public/species")
    assert sp.status_code == 200
    names = {s["name"]: s for s in sp.json()}
    assert "Black-capped Chickadee" in names
    assert set(names["Black-capped Chickadee"]) == {"name", "scientific", "kind", "season", "season_text"}
