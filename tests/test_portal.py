"""The viewing portal (portal/) and the station's side of it (wbs/portal.py), talking to each other in memory."""
import base64
import html
import io
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "portal"))
os.environ["PORTAL_DATA"] = tempfile.mkdtemp(prefix="portal-test-")
os.environ["PORTAL_ADDRESS"] = "birds.example.org"

import birdportal  # noqa: E402
from birdportal import app as site  # noqa: E402
from birdportal import totp  # noqa: E402
from birdportal.__main__ import main as command  # noqa: E402
from birdportal.store import Store, hash_password  # noqa: E402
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
    return fresh


def browser(**kw):
    return TestClient(site.app, base_url=URL, follow_redirects=False, **kw)


def station(store):
    return browser(headers={"Authorization": f"Bearer {store.new_station_key()}"})


def viewer(store, name="Robin"):
    c = browser(headers=ORIGIN)
    login, temporary = store.invite(name)
    assert c.post("/login", data={"name": login, "password": temporary}).headers["location"] == "/setup"
    assert c.post("/setup", data={"name": name, "password": PASSWORD, "again": PASSWORD}).status_code == 303
    return c


def add(s, pid=PID, **more):
    assert s.put(f"/api/station/visits/{pid}/jpg", content=JPEG).status_code == 200
    assert s.put(f"/api/station/visits/{pid}", json=VISIT | more).status_code == 200


# ---- who gets in ------------------------------------------------------------------------------------------------

def test_nothing_shows_without_a_sign_in(store):
    add(station(store))
    c = browser(headers=ORIGIN)
    assert c.get("/").headers["location"] == "/login"
    assert c.get("/collection").headers["location"] == "/login"
    for path in ("/api/day", "/api/birds", "/api/book", "/api/about", "/api/pictures?species=Blue+Jay", f"/media/{PID}.jpg", f"/media/book/{PID}.jpg", "/api/nothing", "/docs", "/openapi.json"):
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
        if path in site.OPEN | site.PAGES or path in ("/static", "/shared"):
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


def test_an_invite_is_swapped_for_their_own_login(store):
    login, temporary = store.invite("Robin")
    c = browser(headers=ORIGIN)
    r = c.post("/login", data={"name": login.upper(), "password": f" {temporary}\n"})      # copied out of an email
    assert r.headers["location"] == "/setup"
    for path in ("/api/day", "/account", f"/media/{PID}.jpg"):
        assert c.get(path).status_code == 401                          # the temporary login shows nothing yet
    assert "Robin" in c.get("/setup").text
    own = {"name": "robin.r", "password": PASSWORD, "again": PASSWORD}
    for bad in ({"name": login}, {"name": "ab"}, {"name": "<b>robin</b>"}, {"again": "something else"},
                {"password": "short", "again": "short"}, {"password": temporary[:11], "again": temporary[:11]},
                {"password": "Robin.R-password1234", "again": "Robin.R-password1234"},
                {"password": "aaaaaaaaaaaaaaaa", "again": "aaaaaaaaaaaaaaaa"}):
        r = c.post("/setup", data=own | bad)
        assert r.status_code == 400 and 'class="error"' in r.text, bad
    r = c.post("/setup", data=own)
    cookie = r.headers["set-cookie"].lower()
    assert r.headers["location"] == "/account"
    assert all(x in cookie for x in ("__host-portal=", "secure", "httponly", "samesite=lax"))
    assert c.get("/api/day").status_code == 200 and c.get("/setup").headers["location"] == "/login"
    other = browser(headers=ORIGIN)
    assert other.post("/login", data={"name": login, "password": temporary}).status_code == 401      # used up
    assert other.post("/login", data={"name": "robin.r", "password": PASSWORD}).status_code == 303
    raw = b"".join(f.read_bytes() for f in store.path.parent.glob("portal.sqlite3*"))
    assert temporary.encode() not in raw and PASSWORD.encode() not in raw


def test_a_new_invite_resets_a_forgotten_password(store):
    c = viewer(store)
    login, temporary = store.invite("robin")
    new = browser(headers=ORIGIN)
    new.post("/login", data={"name": login, "password": temporary})
    assert 'value="Robin"' in new.get("/setup").text                    # they may keep their username
    assert c.get("/api/day").status_code == 200                         # nothing changes until it is used
    assert new.post("/setup", data={"name": "Bobbin", "password": PASSWORD + "!", "again": PASSWORD + "!"}).status_code == 303
    assert c.get("/api/day").status_code == 401 and len(store.all("SELECT 1 FROM viewers")) == 1
    assert store.check_login("Robin", PASSWORD) is None and store.check_login("bobbin", PASSWORD + "!")


def test_two_people_cannot_have_one_username(store):
    viewer(store)
    login, temporary = store.invite("Wren")
    c = browser(headers=ORIGIN)
    c.post("/login", data={"name": login, "password": temporary})
    own = {"name": "ROBIN", "password": PASSWORD, "again": PASSWORD}
    assert c.post("/setup", data=own).status_code == 409
    assert c.post("/setup", data=own | {"name": "Wren"}).status_code == 303                      # the invite still works


def test_an_old_or_replaced_invite_is_refused(store):
    old = store.invite("Robin", now=time.time() - 8 * 86400)
    replaced, _ = store.invite("Wren"), store.invite("Wren")
    for name, password in (old, replaced):
        assert browser(headers=ORIGIN).post("/login", data={"name": name, "password": password}).status_code == 401


def test_logins_from_before_usernames_still_work(tmp_path):
    (tmp_path / "old").mkdir()
    db = sqlite3.connect(tmp_path / "old/portal.sqlite3")
    db.executescript("""CREATE TABLE viewers (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                                              password TEXT NOT NULL, created REAL NOT NULL);
                        CREATE TABLE invites (hash TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE, expires REAL NOT NULL);""")
    db.execute("INSERT INTO viewers VALUES (1, 'Robin', ?, 0)", (hash_password(PASSWORD),))
    db.execute("INSERT INTO invites VALUES ('x', 'Wren', 9e9)")
    db.commit()
    db.close()
    for _ in range(2):                                                  # and again at the next start
        old = Store(tmp_path / "old")
        assert old.check_login("robin", PASSWORD) == ("viewer", "1") and old.viewer("Robin") == 1
    assert old.invited(old.invite("Wren")[0])["person"] == "Wren"


# ---- two-step login ----------------------------------------------------------------------------------------------

def test_the_codes_are_the_standard_ones():
    secret = base64.b32encode(b"12345678901234567890").decode()         # RFC 6238, appendix B (its last 6 digits)
    for now, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert totp.matches(secret, f"{code[:3]} {code[3:]}", now) == now // 30
        assert totp.matches(secret, code, now + 30) and not totp.matches(secret, code, now + 90)
    assert totp.matches(secret, "") is None and totp.matches(secret, "٢٨٧٠٨٢", 59) is None


def turn_on(c, store):
    """Turn two-step login on in this browser; returns the secret and the recovery codes."""
    r = c.post("/account/two-step", data={"password": PASSWORD})
    secret = store.waiting_totp(1)
    assert r.status_code == 200 and "<svg" in r.text and secret[:4] in r.text
    r = c.post("/account/two-step/on", data={"code": totp.code(secret, int(time.time() // 30))})
    assert r.status_code == 200
    return secret, re.findall(r"<li>(.+?)</li>", r.text)


def sign_in(code=None):
    c = browser(headers=ORIGIN)
    r = c.post("/login", data={"name": "Robin", "password": PASSWORD})
    return (c, r) if code is None else (c, c.post("/code", data={"code": code}))


def test_two_step_login(store):
    c, other = viewer(store), sign_in()[0]
    assert c.post("/account/two-step", data={"password": "wrong"}).status_code == 401
    secret, recovery = turn_on(c, store)
    assert len(set(recovery)) == 8 and c.get("/api/day").status_code == 200
    assert other.get("/api/day").status_code == 401                     # other devices are signed out
    now = int(time.time() // 30)
    c2, r = sign_in()
    assert r.headers["location"] == "/code" and c2.get("/code").status_code == 200
    assert c2.get("/api/day").status_code == 401                        # the password alone opens nothing
    assert c2.post("/code", data={"code": totp.code(secret, now)}).status_code == 401      # it was used to turn it on
    assert c2.post("/code", data={"code": totp.code(secret, now + 1)}).headers["location"] == "/"
    assert c2.get("/api/day").status_code == 200 and c2.get("/code").headers["location"] == "/login"
    assert sign_in(recovery[0].upper())[1].status_code == 303 and sign_in(recovery[0])[1].status_code == 401
    raw = b"".join(f.read_bytes() for f in store.path.parent.glob("portal.sqlite3*"))
    assert recovery[1].encode() not in raw
    assert c2.post("/account/two-step/off", data={"password": "wrong"}).status_code == 401 and store.two_step(1)
    assert c2.post("/account/two-step/off", data={"password": PASSWORD}).status_code == 303 and not store.two_step(1)


def test_password_managers_recognize_the_code_field(store):
    """Firefox gives scripts "" for autocomplete="one-time-code", so Bitwarden there needs a name it knows, such as totp."""
    c = viewer(store)
    setting_up = c.post("/account/two-step", data={"password": PASSWORD}).text
    turn_on(c, store)
    for page in (setting_up, sign_in()[0].get("/code").text):
        field = re.search(r'<input [^>]*name="code"[^>]*>', page)[0]
        assert 'id="totp"' in field and 'autocomplete="one-time-code"' in field and page.count('id="totp"') == 1


def test_password_managers_know_whose_password_it_is(store):
    """A page that asks for a password again also has the username, in a text field: they pass over type="hidden"."""
    c = viewer(store)
    store.make_admin("Robin")
    turn_on(c, store)
    for path, forms in (("/account", 2), ("/people", 1)):
        text = c.get(path).text
        names = re.findall(r'<input [^>]*autocomplete="username"[^>]*>', text)
        assert len(names) == text.count('autocomplete="current-password"') == forms, path
        assert all('value="Robin"' in n and " hidden>" in n and "type=" not in n for n in names), path
    assert "Current password" in c.get("/account").text


def test_a_new_password_does_not_get_around_two_step_login(store):
    turn_on(viewer(store), store)
    login, temporary = store.invite("Robin")
    c = browser(headers=ORIGIN)
    c.post("/login", data={"name": login, "password": temporary})
    r = c.post("/setup", data={"name": "Robin", "password": PASSWORD, "again": PASSWORD})
    assert r.headers["location"] == "/code" and c.get("/api/day").status_code == 401


def test_codes_cannot_be_guessed(store):
    secret, recovery = turn_on(viewer(store), store)
    c, _ = sign_in()
    assert [c.post("/code", data={"code": "000000"}).status_code for _ in range(6)] == [401] * 5 + [429]
    assert sign_in(recovery[0])[1].status_code == 429                   # counted per viewer, not per browser


def test_a_half_done_sign_in_ends_by_itself(store, monkeypatch):
    turn_on(viewer(store), store)
    c, _ = sign_in()
    with store.tx() as t:
        t.execute("UPDATE steps SET expires=0")
    assert c.get("/code").headers["location"] == c.post("/code", data={"code": "1"}).headers["location"] == "/login"
    assert browser(headers=ORIGIN).post("/setup", data={}).headers["location"] == "/login"


# ---- the admin's page ----------------------------------------------------------------------------------------------

@pytest.fixture
def boss(store):
    """An admin with two-step login on and the People page open. Their viewer id is 1."""
    c = viewer(store, "Robin")
    assert c.get("/people").status_code == 404 and c.post("/people/open", data={"password": PASSWORD}).status_code == 404
    store.make_admin("Robin")
    assert c.get("/people").status_code == 403                          # not without two-step login
    turn_on(c, store)
    assert 'action="/people/open"' in c.get("/people").text             # nor without the password
    assert c.post("/people/invite", data={"person": "Wren"}).status_code == 200 and not store.open_invites()
    assert c.post("/people/open", data={"password": "wrong"}).status_code == 401
    assert "Portal version" not in c.get("/people").text
    assert c.post("/people/open", data={"password": PASSWORD}).headers["location"] == "/people"
    return c


def test_an_admin_makes_an_invitation(store, boss):
    r = boss.post("/people/invite", data={"person": " Wren  O'Hara ", "email": "wren+birds@example.net"})
    text = html.unescape(re.search(r"<textarea[^>]*>(.*?)</textarea>", r.text, re.S)[1])
    login, password = re.search(r"/login#(guest-\w+)\.([\w-]+)\n", text).groups()
    assert "Hello Wren O'Hara," in text and f"Username: {login}" in text and f"Password: {password}" in text
    link = urlsplit(html.unescape(re.search(r'href="(mailto:[^"]+)"', r.text)[1]))
    assert unquote(link.path) == "wren+birds@example.net"
    assert parse_qs(link.query)["body"][0].replace("\r\n", "\n") == text
    assert store.check_login(login, password) == ("invite", login)
    assert f"Portal version {birdportal.version_label}<" in boss.get("/people").text
    assert "Wren O&#39;Hara" in boss.get("/people").text and password not in boss.get("/people").text
    raw = b"".join(f.read_bytes() for f in store.path.parent.glob("portal.sqlite3*"))
    assert b"example.net" not in raw and password.encode() not in raw
    for bad in ({"person": ""}, {"person": "W" * 41}, {"person": "a\x00b"}, {"person": "Jay", "email": "x@y.z?bcc=all@y.z"}):
        assert boss.post("/people/invite", data=bad).status_code == 400, bad
    assert [r["person"] for r in store.open_invites()] == ["Wren O'Hara"]


def test_which_email_addresses_an_invitation_takes():
    from birdportal.app import EMAIL
    for good in ("wren@example.net", "wren+birds@mail.example.co.uk", "w.r'en@bücher.example"):
        assert EMAIL.fullmatch(good), good
    for bad in ("wren", "wren@example", "@example.net", "wren@.net", "wren@example.", "wren@example..net", "a@b@example.net",
                "wren@example.net,all@example.net", "wren@example.net?bcc=x@example.net", "wren @example.net"):
        assert not EMAIL.fullmatch(bad), bad
    start = time.perf_counter()
    assert not EMAIL.fullmatch("a@" + "!." * 20000 + "@")       # quick, however long
    assert time.perf_counter() - start < 1


def test_an_admin_manages_the_others_but_not_admins(store, boss):
    wren = viewer(store, "Wren")
    change = lambda person, what: boss.post("/people/change", data={"person": person, "what": what}).status_code
    assert change("Wren", "signout") == 303 and wren.get("/api/day").status_code == 401
    store.invite("Jay")
    assert change("Jay", "withdraw") == 303 and not store.open_invites()
    assert change("Wren", "nonsense") == 400
    store.invite("Lark", admin=True)
    for person in ("Robin", "lark"):
        assert change(person, "remove") == 409 and boss.post("/people/invite", data={"person": person}).status_code == 409
    assert change("Wren", "remove") == 303 and store.viewer("Wren") is None
    viewer(store, "Finch")
    other = viewer(store, "Heron")                                      # not an admin: no page, no actions
    for path in ("/people/invite", "/people/change"):
        assert other.post(path, data={"person": "Finch", "what": "remove"}).status_code == 404
    with store.tx() as t:
        t.execute("UPDATE steps SET expires=0")
    assert change("Finch", "remove") == 200 and store.viewer("Finch")   # the page closes by itself


def test_an_admin_is_made_on_the_server(store, monkeypatch, capsys):
    monkeypatch.setattr("birdportal.__main__.Store", lambda *a: store)
    command(["admin", "Robin"])
    login, password = re.search(r"/login#(guest-\w+)\.([\w-]+)\n", capsys.readouterr().out).groups()
    c = browser(headers=ORIGIN)
    c.post("/login", data={"name": login, "password": password})
    c.post("/setup", data={"name": "robin", "password": PASSWORD, "again": PASSWORD})
    assert store.signed_in(c.cookies["__Host-portal"])["admin"] == 1
    viewer(store, "Wren")
    command(["admin", "wren"])
    assert "is an admin now" in capsys.readouterr().out and store.is_admin("Wren") and not store.open_invites()
    viewer(store, "Wren")                                               # a new password keeps them one
    assert store.is_admin("Wren")


# ---- limits and lengths of time ------------------------------------------------------------------------------------

def test_many_wrong_passwords_at_the_same_moment_are_limited_too(store, monkeypatch):
    now, most, lock = [0], [0], threading.Lock()

    def slow(*a, **k):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02)
        with lock:
            now[0] -= 1
        return b"x" * 64

    monkeypatch.setattr("birdportal.store.hashlib.scrypt", slow)
    guess = lambda i: browser(headers=ORIGIN | {"X-Real-IP": "192.0.2.1"}).post("/login", data={"name": f"n{i}", "password": "x"}).status_code
    with ThreadPoolExecutor(40) as pool:
        got = list(pool.map(guess, range(40)))
    assert got.count(401) == 10 and got.count(429) == 30 and most[0] <= 2


def test_when_too_many_passwords_wait_the_site_says_busy(store, monkeypatch):
    monkeypatch.setattr("birdportal.store.CHECKS", type("Full", (), {"acquire": lambda self, timeout: False})())
    r = browser(headers=ORIGIN).post("/login", data={"name": "Robin", "password": "x"})
    assert r.status_code == 503 and "busy" in r.text


def test_a_restart_does_not_forget_the_limits_nor_keep_addresses(store, monkeypatch):
    c = browser(headers=ORIGIN | {"X-Real-IP": "192.0.2.1"})
    for _ in range(10):
        c.post("/login", data={"name": "Robin", "password": "guess"})
    monkeypatch.setattr(site, "store", Store(store.path.parent))
    assert c.post("/login", data={"name": "Robin", "password": "guess"}).status_code == 429
    raw = b"".join(f.read_bytes() for f in store.path.parent.glob("portal.sqlite3*"))
    assert b"192.0.2.1" not in raw
    with store.tx() as t:
        t.execute("UPDATE tries SET at=at-1000")
    assert c.post("/login", data={"name": "Robin", "password": "guess"}).status_code == 401


def test_a_sign_in_lasts_while_it_is_used(store):
    c = viewer(store)
    assert "set-cookie" not in c.get("/").headers
    with store.tx() as t:
        t.execute("UPDATE sessions SET expires=? ", (time.time() + 5 * 86400,))
    assert "max-age=7776000" in c.get("/").headers["set-cookie"].lower()
    assert store.one("SELECT expires FROM sessions")["expires"] > time.time() + 89 * 86400


def test_viewers_change_their_own_password(store):
    c, other, new = viewer(store), sign_in()[0], "nine herons on a gate"
    data = {"password": PASSWORD, "fresh": new, "again": new}
    assert c.post("/account/password", data=data | {"password": "wrong"}).status_code == 401
    assert c.post("/account/password", data=data | {"again": "x"}).status_code == 400
    assert c.post("/account/password", data=data | {"fresh": "short", "again": "short"}).status_code == 400
    assert c.post("/account/password", data=data).status_code == 200
    assert c.get("/api/day").status_code == 200 and other.get("/api/day").status_code == 401
    assert store.check_login("Robin", new) and not store.check_login("Robin", PASSWORD)


def test_nobody_can_empty_the_portal_in_one_go(store):
    s, v = station(store), viewer(store)
    for i in range(21):
        add(s, f"{i:032x}")
    assert [v.post(f"/api/visits/{i:032x}/remove", json={}).status_code for i in range(21)] == [200] * 20 + [429]


def test_uploads_stay_within_the_size_limit(store):
    s = station(store)
    for i in range(3):
        add(s, f"{i:032x}", ts=VISIT["ts"] + i)
    store.max_bytes = 2 * len(JPEG)
    store.keep_days = 10**5
    add(s, f"{3:032x}", ts=VISIT["ts"] + 3)                             # the oldest visit goes first
    assert store.is_gone(f"{0:032x}") and not store.is_gone(f"{1:032x}")
    for i in range(4, 8):                                               # pictures whose visit never comes
        last = s.put(f"/api/station/visits/{i:032x}/jpg", content=JPEG).status_code
    assert last == 507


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
    assert v.get("/api/day").json() == {"day": None, "visits": [], "before": None, "after": None, "weather": None}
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


def in_book(species="Blue Jay", picture="a" * 32, visit=None, **more):
    return {"species": species, "first": "2026-02-01", "visits": 3, "picture": picture, "visit": visit} | more


def send(s, *found, digest="1" * 64):
    r = s.put("/api/station/book", json={"digest": digest, "pages": [
        {"year": 2026, "feeder": None, "found": found, "to_find": ["Pine Grosbeak"]}]})
    assert r.status_code == 200
    return r.json()["missing"]


def test_the_collection_book(store):
    s, v = station(store), viewer(store)
    assert v.get("/api/book").json() == {"pages": []} and "/collection" not in v.get("/").text
    add(s, also=["House Finch"])
    assert send(s, in_book(), in_book("House Finch", None), in_book("Song Sparrow", "b" * 32)) == ["a" * 32, "b" * 32]
    assert s.put(f"/api/station/book/{'a' * 32}", content=JPEG).status_code == 200
    assert s.get("/api/station/hello").json()["book"] == {"digest": "1" * 64, "missing": ["b" * 32], "extras": True}
    assert v.get("/collection").status_code == 200 and 'href="/collection"' in v.get("/").text
    page = v.get("/api/book").json()["pages"][0]
    assert page["to_find"] == ["Pine Grosbeak"]
    jay, finch, sparrow = page["found"]
    assert (jay["first"], jay["visits"], jay["day"]) == ("2026-02-01", 3, "2026-09-21")      # from before the portal
    assert finch["picture"] is None and finch["day"] == "2026-09-21" and sparrow["day"] is None
    r = v.get(jay["picture"])
    assert r.content == JPEG and "private" in r.headers["cache-control"]
    assert send(s, in_book("Song Sparrow", "b" * 32), digest="2" * 64) == ["b" * 32]
    assert v.get(jay["picture"]).status_code == 404 and not list(store.pictures.iterdir())    # no longer in the book


def extras(**more):
    return {"site": "The Bird Table", "choices": [{"species": "Blue Jay", "visit": PID, "frame": n, "picture": str(n) * 32}
                                                  for n in (7, 8)]} | more


def send_with(s, x, *found, digest="1" * 64):
    r = s.put("/api/station/book", json={"digest": digest, "extras": x, "pages": [
        {"year": 2026, "feeder": None, "found": found, "to_find": []}]})
    assert r.status_code == 200, r.text
    return r.json()["missing"]


def test_a_viewer_chooses_a_birds_picture(store):
    s, v = station(store), viewer(store)
    add(s)
    assert v.post("/api/pictures", json={"species": "Blue Jay", "frame": 7}).status_code == 404       # nothing to choose from
    assert send_with(s, extras(), in_book(chosen=8)) == ["7" * 32, "8" * 32, "a" * 32]
    for name in ("7", "8", "a"):
        assert s.put(f"/api/station/book/{name * 32}", content=JPEG).status_code == 200
    r = v.get("/api/pictures?species=Blue+Jay").json()
    assert r["chosen"] == 8 and [(f["frame"], f["day"], f["time"]) for f in r["frames"]] == [(7, "2026-09-21", "09:13"), (8, "2026-09-21", "09:13")]
    assert v.get(r["frames"][0]["picture"]).content == JPEG
    for bad in ({"species": "Blue Jay", "frame": 9}, {"species": "House Finch", "frame": 7}, {"species": "House Finch"}):
        assert v.post("/api/pictures", json=bad).status_code == 404, bad
    for frame in (8, None, 7):                                          # only the last one goes to the station
        assert v.post("/api/pictures", json={"species": "Blue Jay", "frame": frame}).status_code == 200
    assert [(f["visit"], f["kind"], f["note"]) for f in s.get("/api/station/feedback").json()["feedback"]] == \
        [(PID, "picture", '{"species": "Blue Jay", "frame": 7}')]
    jay = lambda: v.get("/api/book").json()["pages"][0]["found"][0]
    assert jay()["picture"] == f"/media/book/{'7' * 32}.jpg" and jay()["can_choose"]                   # shows at once
    assert v.get("/api/pictures?species=Blue+Jay").json()["chosen"] == 7
    assert v.post(f"/api/visits/{PID}/remove", json={}).status_code == 200
    assert v.get("/api/pictures?species=Blue+Jay").json() == {"chosen": 8, "frames": []} and not jay()["can_choose"]
    assert [p.name for p in store.pictures.iterdir()] == ["a" * 32 + ".jpg"] and not store.chosen()


def test_choosing_pictures_is_limited(store):
    s, v = station(store), viewer(store)
    add(s)
    send_with(s, extras(), in_book())
    codes = [v.post("/api/pictures", json={"species": "Blue Jay", "frame": 7}).status_code for _ in range(61)]
    assert codes == [200] * 60 + [429]


def test_frames_go_with_their_visit(store):
    s = station(store)
    add(s, ts=time.time() - 400 * 86400)
    send_with(s, extras(), in_book())
    for name in ("7", "a"):
        s.put(f"/api/station/book/{name * 32}", content=JPEG)
    store.tidy()                                                        # past the age limit
    assert store.choices() == [] and [p.name for p in store.pictures.iterdir()] == ["a" * 32 + ".jpg"]
    send_with(s, extras(), in_book(), digest="2" * 64)
    assert store.choices() == []


def test_the_stations_name_and_cards(store, monkeypatch):
    s, v = station(store), viewer(store)
    assert "un-subscribird" in v.get("/").text
    card = {"species": "Blue Jay", "links": {"Wikipedia": "https://en.wikipedia.org/wiki/X"}, "facts": ["Loud."], "year": 3}
    send_with(s, extras(cards=[card], weather={"temp": -4, "unit": "°C", "ts": time.time()}, species=[{"name": "Blue Jay"}]), in_book())
    assert "The Bird Table" in v.get("/").text and "The Bird Table" in browser().get("/login").text
    a = v.get("/api/about").json()
    assert a["cards"][0]["facts"] == ["Loud."] and a["cards"][0]["picture"] == f"/media/book/{'a' * 32}.jpg"
    assert a["species"][0]["name"] == "Blue Jay" and v.get("/api/day").json()["weather"]["temp"] == -4
    send_with(s, extras(weather={"temp": -4, "unit": "°C", "ts": time.time() - 7200}), in_book())
    assert v.get("/api/day").json()["weather"] is None
    monkeypatch.setattr(site.settings, "name", "My own name")
    assert "My own name" in v.get("/").text
    bad = card | {"links": {"x": "javascript:alert(1)"}}
    assert s.put("/api/station/book", json={"digest": "3" * 64, "pages": [], "extras": extras(cards=[bad])}).status_code == 422
    send(s, in_book())                                                  # an older station
    assert v.get("/api/about").json() == {"species": [], "choosable": [], "cards": []}
    assert b"Bird Table" not in store.backup()


def test_book_uploads_are_checked(store):
    s = station(store)
    send(s, in_book())
    at = "/api/station/book/"
    assert s.put(at + "b" * 32, content=JPEG).status_code == 404                             # not in the book
    assert s.put(at + "a" * 32, content=b"<html>" * 9).status_code == 415
    assert s.put(at + "..%2f..%2fx", content=JPEG).status_code in (404, 405)
    for bad in ({"picture": "../x"}, {"species": "<b>"}, {"first": "x"}, {"visits": 0}, {"visit": "x"}):
        page = {"year": 2026, "found": [in_book(**bad)], "to_find": []}
        assert s.put("/api/station/book", json={"digest": "1" * 64, "pages": [page]}).status_code == 422, bad
    assert not list(store.pictures.iterdir()) and viewer(store).put(at + "a" * 32, content=JPEG).status_code == 401


def test_a_removed_visit_leaves_the_book_at_once(store):
    s, v = station(store), viewer(store)
    add(s)
    send(s, in_book(visit=PID))
    s.put(f"/api/station/book/{'a' * 32}", content=JPEG)
    assert v.post(f"/api/visits/{PID}/remove", json={}).status_code == 200
    assert v.get("/api/book").json()["pages"][0]["found"][0]["picture"] is None and not list(store.pictures.iterdir())
    assert send(s, in_book(visit=PID)) == []                            # sent before the station heard of it
    assert s.put(f"/api/station/book/{'a' * 32}", content=JPEG).status_code == 404


def test_erase_and_backup_leave_the_book_out(store):
    s = station(store)
    send(s, in_book())
    s.put(f"/api/station/book/{'a' * 32}", content=JPEG)
    saved = store.backup()
    assert b"Pine Grosbeak" not in saved
    store.erase()
    hello = s.get("/api/station/hello").json()
    assert hello["book"] == {"digest": None, "missing": [], "extras": True} and hello["book_from"] > time.time() - 60
    assert store.book() == (None, []) and not list(store.pictures.iterdir())
    send(s, in_book())
    store.restore(saved)
    assert store.book() == (None, [])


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
    assert "/login#guest-" in (out := capsys.readouterr().out)
    said = dict(line.split(": ", 1) for line in out.splitlines() if line.startswith(("User", "Pass")))
    assert store.check_login(said["Username"], said["Password"]) == ("invite", said["Username"])
    v = viewer(store, "Robin")
    command(["viewers"])
    assert "Robin: username Robin, signed in on 1 device(s), two-step login off" in capsys.readouterr().out
    turn_on(v, store)
    assert command(["no-two-step", "robin"]) == 0 and not store.two_step(1)
    assert command(["key", "x", "y"]) == command(["invite"]) == 2
    command(["signout", "Robin"])
    assert v.get("/api/day").status_code == 401
    add(station(store))
    assert command(["erase"]) == 2 and store.one("SELECT 1 FROM visits")
    command(["erase", "--yes"])
    assert not store.one("SELECT 1 FROM visits") and list(store.media.iterdir()) == []
    assert command(["remove", "Robin"]) == 0 and store.check_login("Robin", PASSWORD) is None


def test_a_backup_brings_the_logins_back_and_nothing_else(store, tmp_path, monkeypatch):
    v, gone_later = viewer(store, "Robin"), "c" * 32
    turn_on(v, store)
    store.invite("Wren")
    add(station(store), species="Song Sparrow")
    key = store.new_station_key()
    saved = store.backup()
    assert b"Song Sparrow" not in saved and b"Wren" not in saved
    store.drop_visit(gone_later, for_good=True)                        # removed after the backup was made

    for target in (store, Store(tmp_path / "another server")):
        before = target.meta("portal_id")
        assert target.restore(saved) == 1
        assert target.check_login("Robin", PASSWORD) and target.two_step(1) and target.station_key_ok(key)
        assert target.meta("portal_id") not in (None, before)          # so the station sends its visits again
        assert not target.one("SELECT 1 FROM visits") and list(target.media.iterdir()) == []
        assert not target.one("SELECT 1 FROM sessions") and target.open_invites() == []
        assert target.is_gone(gone_later) is (target is store)
        monkeypatch.setattr(site, "store", target)
        assert v.get("/api/day").status_code == 401


def test_what_is_no_backup_changes_nothing(store):
    viewer(store, "Robin")
    other = sqlite3.connect(":memory:")
    other.execute("CREATE TABLE x (y)")
    for bad in (b"", b"no such thing", store.backup()[:5000], other.serialize()):
        with pytest.raises(ValueError):
            store.restore(bad)
    assert store.check_login("Robin", PASSWORD)


def test_the_compose_files_and_the_published_images_agree():
    folder = ROOT / "portal"
    compose = {f.name: f.read_text() for f in folder.glob("compose*.yaml")}
    example = (folder / ".env.example").read_text()
    for var in set(re.findall(r"\$\{(\w+)", "".join(compose.values()))):
        assert re.search(rf"^{var}=", example, re.M), var
    images = set(re.findall(r"image: ghcr\.io/jbuck2005/([\w-]+):\$\{PORTAL_TAG:-latest}", compose["compose.yaml"]))
    published = (ROOT / ".github/workflows/portal-images.yml").read_text()
    assert images == {"unsubscribird-portal", "unsubscribird-portal-web"} == set(re.findall(r"- image: ([\w-]+)", published))


def test_the_portal_has_a_version_of_its_own(store, capsys, monkeypatch):
    assert command(["version"]) == 0 and capsys.readouterr().out == f"{birdportal.__version__}\n"
    for name in ("CHANGELOG.md", "RELEASES.md"):
        assert re.search(rf"^## {re.escape(birdportal.__version__)}(\s|$)", (ROOT / "portal" / name).read_text(), re.M), name
    monkeypatch.setenv("PORTAL_BUILD", "edge.da495c4")
    out = subprocess.run([sys.executable, "-m", "birdportal", "version"], cwd=ROOT / "portal", capture_output=True, text=True)
    assert out.stdout == f"{birdportal.__version__}-edge.da495c4\n"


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
    monkeypatch.setattr(main.recognizer, "s", s)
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
    p = Portal(s, db, main.recognizer.best_frame, main.public_where, main.ForPortal)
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


def older(home, trace, species, days, **more):
    """A visit from before the ones a new portal is sent."""
    ts = time.time() - days * 86400
    home.db.upsert_visit({"trace_id": trace, "serial": "SERIALAAA111", "timestamp": ts, "time": "t"} | more)
    home.db.set_visit(trace, status="prelabelled", rec_species=species, rec_source="model", rec_conf=0.8, rec_at=ts)
    Image.new("RGB", (640, 360), "red").save(home.s.image_dir / f"{trace}.jpg", comment="secret place")
    home.db.add_frame(trace, "clip", f"{trace}.jpg", f"{trace}.jpg", 1.0, 0.9, 640, 360)


def birds_in(store):
    """Every bird in the portal's book: visits, over all years, and whether its picture is there."""
    out = {}
    for p in store.book()[1]:
        for b in p["found"] if p["feeder"] is None else []:
            n, seen = out.get(b["species"], (0, True))
            out[b["species"]] = n + b["visits"], seen and bool(b["picture"]) and store.picture(b["picture"]).exists()
    return out


def test_the_station_sends_its_collection_book(home, store):
    older(home, "traceA003", "Blue Jay", 400)
    older(home, "traceA004", "Song Sparrow", 100)
    older(home, "traceA005", "Uncertain", 100)
    home.run_once()
    assert shown(store) == {"Blue Jay", "House Finch"}                  # the visits themselves are too old to send
    assert birds_in(store) == {"Blue Jay": (2, True), "House Finch": (1, True), "Song Sparrow": (1, True)}
    pages = store.book()[1]
    assert [p["year"] for p in pages] == list(range(pages[0]["year"], time.localtime().tm_year + 1)) and len(pages) > 1
    assert "Pine Grosbeak" in pages[-1]["to_find"] and "Empty" not in pages[-1]["to_find"]
    sent = b"".join(f.read_bytes() for f in store.path.parent.rglob("*") if f.is_file())
    for private in (b"traceA00", b"SERIAL", b"Garden", b"secret place"):
        assert private not in sent
    home.http.log.clear()
    home.run_once()
    assert [m for m, _ in home.http.log] == ["GET", "GET"]
    home.db.set_visit("traceA004", excluded=1)
    home.run_once()
    assert set(birds_in(store)) == {"Blue Jay", "House Finch"}


def test_the_book_follows_a_chosen_picture_and_a_removed_visit(home, store):
    older(home, "traceA003", "Blue Jay", 0.01)
    home.run_once()
    picture = lambda: next(b["picture"] for b in store.book()[1][-1]["found"] if b["species"] == "Blue Jay")
    before = picture()
    frame = home.db.one("SELECT id FROM frames WHERE trace_id='traceA003'")["id"]
    with home.db.tx() as c:
        c.execute("UPDATE species SET portrait_frame=? WHERE name='Blue Jay'", (frame,))
    home.run_once()
    assert picture() != before
    gone = home.db.one("SELECT id FROM portal_visits WHERE trace_id='traceA003'")["id"]
    assert viewer(store).post(f"/api/visits/{gone}/remove", json={}).status_code == 200
    assert picture() is None
    home.run_once()
    assert picture() == before and birds_in(store)["Blue Jay"] == (1, True)


def test_a_picture_chosen_on_the_portal_reaches_the_station(home, store):
    home.s.site_name = "The  Bird Table"
    older(home, "traceA003", "Blue Jay", 0.01)
    home.run_once()
    v = viewer(store)
    frames = {t: home.db.one("SELECT id FROM frames WHERE trace_id=?", t)["id"] for t in ("traceA000", "traceA003", "traceA001")}
    r = v.get("/api/pictures?species=Blue+Jay").json()
    assert r["chosen"] is None and {f["frame"] for f in r["frames"]} == {frames["traceA000"], frames["traceA003"]}
    small = Image.open(io.BytesIO(v.get(r["frames"][0]["picture"]).content))
    assert max(small.size) == 480 and not small.getexif()
    assert store.site("un-subscribird") == "The Bird Table"
    assert v.get("/api/about").json()["cards"][0]["year"] == 2
    picked = lambda: home.db.one("SELECT portrait_frame FROM species WHERE name='Blue Jay'")["portrait_frame"]
    before = v.get("/api/book").json()["pages"][-1]["found"]
    assert v.post("/api/pictures", json={"species": "Blue Jay", "frame": frames["traceA003"]}).status_code == 200
    home.run_once()
    assert picked() == frames["traceA003"] and not store.chosen()
    assert v.get("/api/book").json()["pages"][-1]["found"] != before
    assert v.get("/api/pictures?species=Blue+Jay").json()["chosen"] == frames["traceA003"]
    ids = {r["trace_id"]: r["id"] for r in home.db.q("SELECT * FROM portal_visits")}
    for visit, note in ((ids["traceA001"], '{"species": "Blue Jay", "frame": %d}' % frames["traceA001"]),      # another bird
                        (ids["traceA000"], '{"species": "Blue Jay", "frame": %d}' % frames["traceA001"]),      # another visit
                        (ids["traceA000"], '{"species": "Blue Jay", "frame": "1"}'), ("", "x"), ("", "[]"),
                        ("", '{"species": "No such bird", "frame": null}')):
        store.feedback(visit, "picture", note)
    home.collect()
    assert picked() == frames["traceA003"]
    v.post("/api/pictures", json={"species": "Blue Jay", "frame": None})
    home.run_once()
    assert picked() is None


def test_many_pictures_wait_for_the_next_pass(home, store, monkeypatch):
    monkeypatch.setattr("wbs.portal.PICTURES", 2)
    assert home.run_once() is True
    while home.run_once():
        pass
    assert store.missing_pictures() == [] and len(store.choices()) == 2


def test_a_portal_with_only_the_book_gets_only_that(home, store, monkeypatch):
    real = home.http.request

    def first_book(method, url, **kw):
        assert "extras" not in str(kw.get("json"))
        r = real(method, url, **kw)
        r._content = r._content.replace(b',"extras":true', b"")
        return r
    monkeypatch.setattr(home.http, "request", first_book)
    home.run_once()
    assert birds_in(store) == {"Blue Jay": (1, True), "House Finch": (1, True)} and store.extras() == {}


def test_the_book_has_a_page_per_feeder(home, store):
    older(home, "traceA003", "Song Sparrow", 0.01, serial="SERIALBBB222", camera_name="Porch")
    home.run_once()
    found = {p["feeder"]: {b["species"] for b in p["found"]} for p in store.book()[1] if p["year"] == time.localtime().tm_year}
    assert found == {None: {"Blue Jay", "House Finch", "Song Sparrow"}, "Garden": {"Blue Jay", "House Finch"},
                     "Porch": {"Song Sparrow"}}


def test_after_erase_the_book_starts_empty_too(home, store):
    home.run_once()
    store.erase()
    home.run_once()
    assert birds_in(store) == {}


def test_an_older_portal_without_a_book_still_gets_visits(home, store, monkeypatch):
    real = home.http.request

    def older_portal(method, url, **kw):
        assert "/book" not in url
        r = real(method, url, **kw)
        if url.endswith("/hello"):
            r._content = b'{"portal": "x", "max_clip": 1000}'
        return r
    monkeypatch.setattr(home.http, "request", older_portal)
    home.run_once()
    assert shown(store) == {"Blue Jay", "House Finch"} and store.book() == (None, [])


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


@pytest.fixture
def flagged(home, store):
    """The House Finch, flagged for removal on the portal, and what the station's API says to `answer`."""
    home.run_once()
    old = store.one("SELECT id FROM visits WHERE species='House Finch'")["id"]
    r = viewer(store).post(f"/api/visits/{old}/remove", json={"note": "  my  neighbour <b>walks</b> by "})
    assert r.status_code == 200 and shown(store) == {"Blue Jay"} and not store.file(old, "jpg").exists()     # at once
    assert main.public_visit("traceA001")               # the station hasn't heard yet
    home.run_once()
    return old


@pytest.fixture
def review(home, monkeypatch):
    monkeypatch.setattr(main, "portal", home)
    c = TestClient(main.app)
    c.queue = lambda q: [v["trace_id"] for v in c.get(f"/api/visits?queue={q}").json()["visits"]]
    return c


def test_the_reason_for_a_removal_is_limited_and_kept_as_typed(store):
    """The portal's firewall leaves this field alone (web/site.caddy), so the portal itself has to be strict with it."""
    s, v = station(store), viewer(store)
    add(s)
    for bad in ({"note": "x" * 201}, {"note": ["a"]}, {"note": {"a": "b"}}, {"note": None}, []):
        assert v.post(f"/api/visits/{PID}/remove", json=bad).status_code == 422, bad
    assert v.get(f"/media/{PID}.jpg").status_code == 200                        # refused: still up
    note = "ALERT(!) it's <b>me</b>; echo"
    assert v.post(f"/api/visits/{PID}/remove", json={"note": f" {note}\n\t"}).status_code == 200
    assert [f["note"] for f in s.get("/api/station/feedback").json()["feedback"]] == [note]
    assert "ALERT(!)" not in "".join(v.get(path).text for path in ("/", "/api/day", "/api/birds", "/api/about"))


def test_a_removal_flag_comes_first_in_review_and_hides_the_visit(home, store, flagged, review):
    v = home.db.one("SELECT * FROM visits WHERE trace_id='traceA001'")
    assert v["removal"] and v["removal_note"] == "my neighbour <b>walks</b> by"
    assert review.queue("removal") == ["traceA001"] and review.queue("review")[0] == "traceA001"
    assert not main.public_visit("traceA001") and main.public_visit("traceA000")
    assert 'class="alert"' in review.get("/admin/settings").text
    # Saying which bird it is doesn't show it again.
    frame = home.db.one("SELECT id FROM frames WHERE trace_id='traceA001'")["id"]
    assert review.post("/api/visits/traceA001/label", json={"species": "House Finch", "frame_ids": [frame]}).status_code == 200
    home.run_once()
    assert review.queue("removal") == ["traceA001"] and shown(store) == {"Blue Jay"} and not main.public_visit("traceA001")


def test_a_removal_can_be_made_final(home, store, flagged, review):
    assert review.post("/api/visits/traceA001/removal", json={"remove": True}).json()["withheld"]
    home.run_once()
    assert not review.queue("removal") and shown(store) == {"Blue Jay"} and not main.public_visit("traceA001")
    assert 'class="alert"' not in review.get("/admin/settings").text
    assert home.db.one("SELECT 1 FROM visits WHERE trace_id='traceA001' AND excluded=0")        # still counts here


def test_a_removal_can_be_undone_also_for_an_old_visit(home, store, flagged, review):
    review.post("/api/visits/traceA001/removal", json={"remove": True})
    home.db.set_visit("traceA001", ts=time.time() - 60 * 86400)                   # older than a new portal is filled
    assert review.post("/api/visits/traceA001/removal", json={"remove": False}).status_code == 200
    home.run_once()
    new = store.one("SELECT id FROM visits WHERE species='House Finch'")["id"]
    assert new != flagged and store.file(new, "jpg").exists() and main.public_visit("traceA001")
    assert review.post("/api/visits/traceA001/removal", json={"remove": True}).status_code == 409     # nobody asked


@pytest.mark.parametrize("answer", ["Person", "exclude"])
def test_person_and_exclude_answer_a_removal_flag(home, store, flagged, review, answer):
    if answer == "exclude":
        for on in (True, False):        # restored later: still not shown
            assert review.post("/api/visits/traceA001/exclude", json={"excluded": on}).status_code == 200
    else:
        frame = home.db.one("SELECT id FROM frames WHERE trace_id='traceA001'")["id"]
        assert review.post("/api/visits/traceA001/label", json={"species": answer, "frame_ids": [frame]}).status_code == 200
    home.run_once()
    assert not review.queue("removal") and shown(store) == {"Blue Jay"} and not main.public_visit("traceA001")


def test_feedback_that_does_not_fit_is_skipped(home, store, monkeypatch):
    home.run_once()
    pid = store.one("SELECT id FROM visits WHERE species='Blue Jay'")["id"]
    for odd in ("x", None, [None, "x", {}, {"id": "1"}, {"id": 1}, {"id": 2, "visit": [], "kind": {}}, {"id": 3, "visit": pid, "kind": "wrong"}]):
        with monkeypatch.context() as m:
            m.setattr(home, "answer", lambda r, key: odd)
            home.collect()
    assert home.db.one("SELECT flagged FROM visits WHERE trace_id='traceA000'")["flagged"]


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


def test_wrong_tries_for_a_username_dont_lock_its_own_devices_out(store):
    """Wrong passwords are counted per username, so guessing from many addresses stops. A device the viewer signed in
    on before keeps a count of its own, and a try the visitor's limit refuses counts against nobody."""
    at = lambda ip, **kw: browser(headers=ORIGIN | {"X-Real-IP": ip}, **kw)
    try_ = lambda c, password, name="robin": c.post("/login", data={"name": name, "password": password}).status_code
    own = viewer(store)
    assert own.post("/logout").status_code == 303
    assert "__Host-portal-device" in own.cookies and "__Host-portal" not in own.cookies
    # One address: its own limit stops it after 10, and the 20 refused tries don't count for the username.
    assert [try_(at("203.0.113.1"), "wrong") for _ in range(30)] == [401] * 10 + [429] * 20
    assert store.one("SELECT COUNT(*) n FROM tries WHERE who=?", store._who("name", "robin"))["n"] == 10
    # Many addresses: the username's limit stops the guessing, for a right password from a new device too.
    assert [try_(at(f"203.0.113.{2 + i // 10}"), "wrong") for i in range(21)] == [401] * 20 + [429]
    assert try_(at("198.51.100.9"), PASSWORD) == 429
    # The device that signed in before still gets in, and has 10 wrong tries of its own.
    assert try_(own, PASSWORD) == 303
    own.post("/logout")
    mark = own.cookies["__Host-portal-device"]
    thief = lambda i: at(f"192.0.2.{i}", cookies={"__Host-portal-device": mark})
    assert [try_(thief(i), "wrong") for i in range(11)] == [401] * 10 + [429]
    # The mark is for that viewer only, opens nothing by itself, and is gone after a new password.
    wren = viewer(store, "Wren")
    wren.post("/logout")
    for _ in range(30):
        store.take("name", "wren", 30, 3600)
    assert try_(at("198.51.100.10", cookies={"__Host-portal-device": mark}), PASSWORD, "wren") == 429
    assert at("198.51.100.11", cookies={"__Host-portal-device": mark}).get("/api/day").status_code == 401
    assert try_(wren, PASSWORD, "wren") == 303
    assert wren.post("/account/password", data={"password": PASSWORD, "fresh": "moss under the feeder", "again": "moss under the feeder"}).status_code == 200
    assert store.one("SELECT COUNT(*) n FROM devices WHERE viewer=?", store.viewer("Wren"))["n"] == 0
    assert store.one("SELECT COUNT(*) n FROM devices")["n"] <= 20


def test_a_visit_the_station_takes_back_leaves_the_book_at_once(store):
    """Relabelled Person or Empty, or excluded: its sticker's picture goes with it, not with the station's next book."""
    s, c, picture, small = station(store), viewer(store), "a" * 32, "b" * 32
    add(s)
    book = {"digest": "1" * 64, "pages": [{"year": 2026, "feeder": None, "to_find": [], "found": [
                {"species": "Blue Jay", "first": "2026-09-21", "visits": 1, "picture": picture, "visit": PID},
                {"species": "Robin", "first": "2026-09-20", "visits": 1, "picture": "c" * 32, "visit": None}]}],
            "extras": {"cards": [{"species": "Blue Jay", "all_time": 1}],
                       "choices": [{"species": "Blue Jay", "visit": PID, "frame": 7, "picture": small}]}}
    assert s.put("/api/station/book", json=book).status_code == 200
    for name in (picture, small, "c" * 32):
        assert s.put(f"/api/station/book/{name}", content=JPEG).status_code == 200
    assert c.get(f"/media/book/{picture}.jpg").status_code == 200
    assert s.delete(f"/api/station/visits/{PID}").status_code == 200
    jay, robin = c.get("/api/book").json()["pages"][0]["found"]
    assert jay["picture"] is None and robin["picture"] == f"/media/book/{'c' * 32}.jpg"
    assert c.get("/api/about").json()["cards"][0]["picture"] is None
    assert [c.get(f"/media/book/{n}.jpg").status_code for n in (picture, small, "c" * 32)] == [404, 404, 200]
    assert not store.picture(picture).exists() and not store.picture(small).exists()


def test_wrong_keys_from_the_stations_address_dont_hold_the_station_up(store):
    """Wrong keys are limited per address. The right key gets in all the same, so the station keeps sending."""
    key = store.new_station_key()
    at = lambda ip, k: browser(headers={"Authorization": f"Bearer {k}", "X-Real-IP": ip}).get("/api/station/hello").status_code
    assert [at("203.0.113.7", "wrong") for _ in range(12)] == [401] * 10 + [429] * 2
    assert store.one("SELECT COUNT(*) n FROM tries WHERE who=?", store._who("key", "203.0.113.7"))["n"] == 10
    assert at("203.0.113.7", key) == 200 and at("203.0.113.8", key) == 200
    assert at("203.0.113.7", "wrong") == 429 and at("203.0.113.7", "") == 429
    assert browser(headers={"X-Real-IP": "203.0.113.7"}).get("/api/station/hello").status_code == 429


def test_the_guard_goes_by_the_path_that_routing_uses():
    """Not by request.url, which is put together from the Host header that the client sends."""
    import inspect
    from birdportal import app as portal_app
    source = inspect.getsource(portal_app.guard)
    assert 'request.scope["path"]' in source and "request.url." not in source
    pinned = (Path(portal_app.__file__).parents[1] / "requirements.txt").read_text()
    assert "\nstarlette==" in pinned
