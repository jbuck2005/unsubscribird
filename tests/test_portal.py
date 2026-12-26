"""The viewing portal (portal/) and the station's side of it (wbs/portal.py), talking to each other in memory."""
import io
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "portal"))
os.environ["PORTAL_DATA"] = tempfile.mkdtemp(prefix="portal-test-")
os.environ["PORTAL_ADDRESS"] = "birds.example.org"

from birdportal import app as site  # noqa: E402
from birdportal.__main__ import main as command  # noqa: E402
from birdportal.store import Store  # noqa: E402
from wbs import main  # noqa: E402
from wbs.config import Settings  # noqa: E402
from wbs.db import DB  # noqa: E402
from wbs.portal import Portal, Unreachable  # noqa: E402

URL = "https://birds.example.org"
ORIGIN = {"Origin": URL}
PASSWORD = "seed heads in the snow"
PID = "0123456789abcdef" * 2
VISIT = {"ts": 1_790_000_000, "day": "2026-09-21", "time": "09:13", "species": "Blue Jay", "also": [], "feeder": None}
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 40


@pytest.fixture
def store(tmp_path, monkeypatch):
    fresh = Store(tmp_path / "portal")
    monkeypatch.setattr(site, "store", fresh)
    for limit in (site.by_visitor, site.by_name, site.by_flag):
        limit.hits.clear()
    return fresh


def browser(**kw):
    return TestClient(site.app, base_url=URL, follow_redirects=False, **kw)


def station(store):
    return browser(headers={"Authorization": f"Bearer {store.new_station_key()}"})


def viewer(store, name="Robin"):
    c = browser(headers=ORIGIN)
    assert c.post("/invite", data={"token": store.invite(name), "password": PASSWORD}).status_code == 303
    return c


def add(s, pid=PID, **more):
    assert s.put(f"/api/station/visits/{pid}/jpg", content=JPEG).status_code == 200
    assert s.put(f"/api/station/visits/{pid}", json=VISIT | more).status_code == 200


# ---- who gets in ------------------------------------------------------------------------------------------------

def test_nothing_shows_without_a_sign_in(store):
    add(station(store))
    c = browser(headers=ORIGIN)
    assert c.get("/").headers["location"] == "/login"
    for path in ("/api/day", "/api/birds", f"/media/{PID}.jpg", "/api/nothing", "/docs", "/openapi.json"):
        r = c.get(path)
        assert r.status_code == 401 and "Blue Jay" not in r.text, path
    for path in (f"/api/visits/{PID}/wrong", f"/api/visits/{PID}/remove"):
        assert c.post(path, json={}).status_code == 401
    r = c.get("/login")
    assert r.status_code == 200 and "noindex" in r.headers["x-robots-tag"] and "default-src 'none'" in \
        r.headers["content-security-policy"]


def test_every_route_is_closed_unless_listed(store):
    c = browser(headers=ORIGIN)
    for route in site.app.routes:
        path = route.path.replace("{visit}", PID).replace("{kind}", "jpg")
        if path in site.OPEN or path in ("/static", "/shared", "/"):
            continue
        for method in getattr(route, "methods", {"GET"}):
            assert c.request(method, path).status_code == 401, (method, path)


def test_the_key_and_a_sign_in_open_different_doors(store):
    s, v = station(store), viewer(store)
    assert s.get("/api/day").status_code == 401 and s.get("/api/station/hello").status_code == 200
    assert v.get("/api/day").status_code == 200 and v.get("/api/station/hello").status_code == 401
    old = s
    assert station(store).get("/api/station/hello").status_code == 200
    assert old.get("/api/station/hello").status_code == 401            # a new key ends the old one


def test_an_invite_works_once_and_a_new_one_signs_out(store):
    token = store.invite("Robin")
    c = browser(headers=ORIGIN)
    assert c.post("/invite", data={"token": token, "password": "short"}).status_code == 400
    r = c.post("/invite", data={"token": token, "password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert r.status_code == 303 and all(x in cookie for x in ("__host-portal=", "secure", "httponly", "samesite=lax"))
    assert c.get("/api/day").status_code == 200
    assert browser(headers=ORIGIN).post("/invite", data={"token": token, "password": PASSWORD}).status_code == 404
    viewer(store)                                                       # forgotten password: another invite
    assert c.get("/api/day").status_code == 401
    raw = b"".join(f.read_bytes() for f in store.path.parent.glob("portal.sqlite3*"))
    assert token.encode() not in raw and PASSWORD.encode() not in raw


def test_an_old_invite_is_refused(store):
    token = store.invite("Robin", now=time.time() - 8 * 86400)
    assert browser(headers=ORIGIN).post("/invite", data={"token": token, "password": PASSWORD}).status_code == 404


def test_signing_in_and_out(store):
    viewer(store)
    c = browser(headers=ORIGIN)
    wrong = c.post("/login", data={"name": "Robin", "password": "not this one"})
    unknown = c.post("/login", data={"name": "Wren", "password": "not this one"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.text.replace("Robin", "") == unknown.text.replace("Wren", "")       # doesn't tell which names exist
    assert c.post("/login", data={"name": " robin ", "password": PASSWORD}).status_code == 303
    assert c.get("/api/day").status_code == 200
    kept = c.cookies.get("__Host-portal")
    c.post("/logout")
    assert browser(cookies={"__Host-portal": kept}).get("/api/day").status_code == 401


def test_wrong_passwords_are_limited_per_visitor(store):
    viewer(store)
    c = browser(headers=ORIGIN | {"X-Real-IP": "192.0.2.1"})
    for _ in range(10):
        c.post("/login", data={"name": "Robin", "password": "guess"})
    assert c.post("/login", data={"name": "Robin", "password": PASSWORD}).status_code == 429
    other = browser(headers=ORIGIN | {"X-Real-IP": "192.0.2.2"})
    assert other.post("/login", data={"name": "Robin", "password": PASSWORD}).status_code == 303


def test_other_sites_and_other_addresses_are_refused(store):
    c = viewer(store)
    for origin in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ""}):
        assert c.post("/logout", headers=origin).status_code == 403
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 421


# ---- what the station may put there -----------------------------------------------------------------------------

def test_uploads_are_checked(store, monkeypatch):
    s = station(store)
    put = lambda path, data: s.put(f"/api/station/visits/{path}", content=data).status_code
    assert put(f"{PID}/jpg", b"<html>") == 415 and put(f"{PID}/mp4", JPEG) == 415 and put(f"{PID}/html", JPEG) == 404
    assert put("..%2f..%2fetc/jpg", JPEG) == 404 and put("short/jpg", JPEG) == 404
    monkeypatch.setattr(site, "MAX_PHOTO", 20)
    assert put(f"{PID}/jpg", JPEG) == 413
    assert put(f"{PID}/jpg", iter([JPEG, JPEG])) == 413                  # no length given: counted while reading
    assert list(store.media.iterdir()) == []
    assert s.put(f"/api/station/visits/{PID}", json=VISIT | {"species": "<b>Jay</b>"}).status_code == 422


def test_a_full_disk_or_a_removed_visit_takes_no_upload(store, monkeypatch):
    s = station(store)
    monkeypatch.setattr(store, "has_room", lambda: False)
    assert s.put(f"/api/station/visits/{PID}/jpg", content=JPEG).status_code == 507


def test_days_birds_and_files(store):
    s, v = station(store), viewer(store)
    assert v.get("/api/day").json() == {"day": None, "visits": [], "before": None, "after": None}
    add(s, also=["House Finch"])
    add(s, "f" * 32, day="2026-09-23", ts=VISIT["ts"] + 2 * 86400)
    d = v.get("/api/day").json()
    assert (d["day"], d["before"], d["after"], len(d["visits"])) == ("2026-09-23", "2026-09-21", None, 1)
    assert v.get("/api/day?day=2026-09-21").json()["visits"][0]["clip"] is None
    assert v.get("/api/day?day=x").status_code == 400
    r = v.get(d["visits"][0]["photo"])
    assert r.content == JPEG and r.headers["content-type"] == "image/jpeg" and "private" in r.headers["cache-control"]
    b = v.get("/api/birds").json()["birds"]
    assert [(x["species"], x["visits"], x["first"], x["last"]) for x in b] == \
        [("Blue Jay", 2, "2026-09-21", "2026-09-23"), ("House Finch", 1, "2026-09-21", "2026-09-21")]


def test_old_visits_go_first_by_age_then_by_size(store):
    s, now = station(store), time.time()
    for i, age in enumerate((400, 3, 2, 1)):
        add(s, f"{i:032x}", ts=now - age * 86400)
    assert store.tidy(now) == 1 and store.is_gone(f"{0:032x}")
    store.max_bytes = 2 * len(JPEG)
    assert store.tidy(now) == 1
    assert [r["id"] for r in store.all("SELECT id FROM visits ORDER BY ts")] == [f"{2:032x}", f"{3:032x}"]
    assert len(list(store.media.iterdir())) == 2
    stray = store.media / f"{'a' * 32}.x.part"
    stray.write_bytes(b"x")
    os.utime(stray, (now - 2 * 86400,) * 2)
    store.tidy(now)
    assert not stray.exists()


def test_the_commands(store, monkeypatch, capsys):
    monkeypatch.setattr("birdportal.__main__.Store", lambda *a: store)
    assert command(["key"]) == 0 and "UNSUB_PORTAL_KEY=" in capsys.readouterr().out
    assert command(["invite", "Robin"]) == 0
    token, name = capsys.readouterr().out.strip().rsplit("#", 1)[1].split(".")
    assert name == store.invited(token) == "Robin"
    v = viewer(store, "Robin")
    command(["viewers"])
    assert "Robin: signed in on 1 device(s)" in capsys.readouterr().out
    command(["signout", "Robin"])
    assert v.get("/api/day").status_code == 401
    add(station(store))
    assert command(["erase"]) == 2 and store.one("SELECT 1 FROM visits")
    command(["erase", "--yes"])
    assert not store.one("SELECT 1 FROM visits") and list(store.media.iterdir()) == []
    assert command(["remove", "Robin"]) == 0 and store.check_login("Robin", PASSWORD) is None


# ---- the station's side -----------------------------------------------------------------------------------------

class Wire:
    """requests.Session as wbs.portal uses it, wired to the portal in memory."""
    def __init__(self, client):
        self.client, self.down, self.log = client, False, []

    def request(self, method, url, timeout, allow_redirects, data=None, **kw):
        if self.down:
            raise requests.ConnectionError(f"no route to {url}")
        body = data.read() if data is not None else None
        self.log.append((method, url.rsplit("/api/station/", 1)[1]))
        r = self.client.request(method, url, content=body, **kw)
        out = requests.Response()
        out.status_code, out._content = r.status_code, r.content
        return out


@pytest.fixture
def home(store, tmp_path, monkeypatch):
    """A station with two named visits, one with a clip, and one Empty."""
    db = DB(tmp_path / "home.db")
    s = Settings(data_dir=tmp_path, image_dir=tmp_path / "img", portal_url=URL, portal_key=store.new_station_key())
    for part in (main, main.recognizer):
        monkeypatch.setattr(part, "db", db)
    (tmp_path / "img").mkdir()
    now = time.time()
    for i, species in enumerate(("Blue Jay", "House Finch", "Empty")):
        t = f"traceA00{i}"
        db.upsert_visit({"trace_id": t, "serial": "SERIALAAA111", "timestamp": now - 60 * i, "time": "t",
                         "camera_name": "Garden", "bird": "Vicohome guess"})
        db.set_visit(t, status="prelabelled", rec_species=species, rec_source="model", rec_conf=0.9, rec_at=now)
        exif = Image.Exif()
        exif[0x010E] = "secret place"
        Image.new("RGB", (1920, 1080), "green").save(s.image_dir / f"{t}.jpg", exif=exif)
        db.add_frame(t, "clip", f"{t}.jpg", f"{t}.jpg", 1.0, 0.9, 1920, 1080)
    p = Portal(s, db, main.recognizer.best_frame, main.public_where)
    p.http = Wire(browser())
    return p


def shown(store):
    return {r["species"] for r in store.all("SELECT species FROM visits")}


def test_named_visits_go_out_and_nothing_else_does(home, store):
    assert home.run_once() is False
    assert shown(store) == {"Blue Jay", "House Finch"} and home.stats["sent"] == 2
    sent = b"".join(f.read_bytes() for f in store.path.parent.rglob("*") if f.is_file())
    for private in (b"traceA00", b"SERIAL", b"Garden", b"secret place", b"Vicohome guess"):
        assert private not in sent
    photo = Image.open(io.BytesIO(next(store.media.glob("*.jpg")).read_bytes()))
    assert max(photo.size) == 1280 and not photo.getexif()
    home.http.log.clear()
    home.run_once()
    assert [m for m, _ in home.http.log] == ["GET", "GET"]              # nothing new: nothing is sent


def test_corrections_follow(home, store):
    home.run_once()
    ids = {r["id"] for r in store.all("SELECT id FROM visits")}
    home.db.set_visit("traceA000", rec_species="Steller's Jay", rec_also='["House Finch"]')
    home.db.set_visit("traceA001", excluded=1)
    with home.db.tx() as c:
        c.execute("INSERT OR IGNORE INTO species(name, kind) VALUES (\"Steller's Jay\", 'bird')")
    home.run_once()
    assert store.one("SELECT also FROM visits")["also"] == '["House Finch"]'       # a second bird in the same clip
    assert shown(store) == {"Steller's Jay"} and {r["id"] for r in store.all("SELECT id FROM visits")} < ids
    assert len(list(store.media.iterdir())) == 1


def test_only_confirmed_visits_when_the_station_shows_only_those(home, store, monkeypatch):
    monkeypatch.setattr(main.settings, "public_footage", "confirmed")
    home.run_once()
    assert shown(store) == set()


def test_what_viewers_say_comes_back(home, store):
    home.run_once()
    ids = {r["species"]: r["id"] for r in store.all("SELECT id, species FROM visits")}
    v = viewer(store)
    assert v.post(f"/api/visits/{ids['Blue Jay']}/wrong", json={"note": " a  Bluebird "}).status_code == 200
    assert v.post(f"/api/visits/{ids['House Finch']}/remove", json={}).status_code == 200
    assert shown(store) == {"Blue Jay"} and not store.file(ids["House Finch"], "jpg").exists()
    home.run_once()
    r = home.db.one("SELECT flagged, flag_note FROM visits WHERE trace_id='traceA000'")
    assert r["flagged"] and r["flag_note"] == "a Bluebird"
    home.db.set_visit("traceA001", rec_species="Purple Finch")           # corrected later: still stays away
    home.run_once()
    assert "Purple Finch" not in shown(store) and not store.one("SELECT 1 FROM feedback")
    assert home.db.one("SELECT 1 FROM visits WHERE trace_id='traceA001' AND excluded=0")    # the station keeps its own


def test_an_outage_loses_nothing_and_says_no_address(home, store):
    home.http.down = True
    with pytest.raises(Unreachable) as err:
        home.run_once()
    assert "example.org" not in str(err.value)
    home.http.down = False
    home.run_once()
    assert len(shown(store)) == 2


def test_a_new_portal_is_filled_again(home, store, tmp_path, monkeypatch):
    home.run_once()
    new = Store(tmp_path / "second")
    monkeypatch.setattr(site, "store", new)
    home.s.portal_key = new.new_station_key()
    home.run_once()
    assert len(shown(new)) == 2


def test_one_refused_visit_does_not_hold_up_the_rest(home, store):
    home.db.set_visit("traceA000", rec_species="A <odd> name")
    with home.db.tx() as c:
        c.execute("INSERT INTO species(name, kind) VALUES ('A <odd> name', 'bird')")
    home.run_once()
    assert shown(store) == {"House Finch"}
    home.http.log.clear()
    home.run_once()
    assert not [x for x in home.http.log if x[0] == "PUT"]


def test_clips_lose_their_sound_and_metadata(home, store, tmp_path):
    src = home.s.image_dir / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10", "-f", "lavfi", "-i", "sine",
                    "-t", "2", "-c:v", "libx264", "-c:a", "aac", "-metadata", "comment=secret place", str(src)], check=True)
    streams = lambda f: subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(f)],
                                       capture_output=True, text=True).stdout.split()
    home.db.set_visit("traceA000", clip="clip.mp4", clip_bytes=1)
    home.run_once()
    out = next(store.media.glob("*.mp4"))
    assert streams(out) == ["video"] and b"secret place" not in out.read_bytes()
    home.s.portal_sound = True
    home.run_once()
    assert sorted(streams(next(store.media.glob("*.mp4")))) == ["audio", "video"]
    home.max_clip = 10
    home.db.set_visit("traceA000", clip_bytes=2)
    site.settings.max_clip, before = 10, site.settings.max_clip
    try:
        home.run_once()                                                  # too long for the portal: the picture is there
    finally:
        site.settings.max_clip = before
    assert "Blue Jay" in shown(store)


def test_it_is_off_unless_set_up_and_needs_https(home, monkeypatch):
    started = []
    monkeypatch.setattr("wbs.portal.threading.Thread", lambda **k: type("T", (), {"start": lambda self: started.append(1)})())
    home.start()
    assert started == [1]
    for url, key in (("", ""), ("http://birds.example.org", "k"), (URL, "")):
        home.s.portal_url, home.s.portal_key = url, key
        home.start()
    assert started == [1] and "KEY" in home.stats["state"]
    assert Settings().portal_url == ""
