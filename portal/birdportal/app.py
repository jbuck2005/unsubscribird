"""The portal's web app: a sign-in, the day's birds, their clips, and the door the home station uploads through.

Three rules hold it together:
* Every page, picture and clip needs a viewer's sign-in; only the sign-in pages and their styles don't.
* The station's key opens /api/station and nothing else, and a viewer's sign-in never opens /api/station.
* Uploads are never trusted: random ids only, a size limit while reading, and the file must start like a JPEG or MP4.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import segno
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import invitation, totp, version_label
from .config import settings
from .store import DEVICE_S, KINDS, MAX_PASSWORD, MIN_PASSWORD, SESSION_S, STEP_S, VISIT_ID, Busy, NameTaken, Store

HERE = Path(__file__).resolve().parent
SHARED = next(p for p in (HERE / "shared", HERE.parents[1] / "app/wbs/static") if p.is_dir())   # image, or the repo
LOG = logging.getLogger("portal")
COOKIE = "__Host-portal"        # the prefix makes browsers insist on HTTPS and on this exact address
STEP = "__Host-portal-step"     # half-way through signing in: opens nothing but the next page
DEVICE = "__Host-portal-device" # this device signed in before: opens nothing, see Store.known_device
MAX_PHOTO = 5_000_000
USERNAME = re.compile(r"[\w.@ -]{3,40}")
EASY = {"password", "passwort", "motdepasse", "qwerty", "azerty", "letmein", "welcome", "123456789", "12345678", "123456",
        "1234", "abcdef", "abc123", "iloveyou", "birds", "bird", "feeder"}
PAGES = {"/", "/collection"}    # where somebody without a sign-in is sent to it, and a visit renews one
OPEN = {"/login", "/setup", "/code", "/healthz", "/robots.txt"}
TIDY_EVERY_S = 3600
WEATHER_S = 1800                # an older temperature isn't shown
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "media-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; "
                               "base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Strict-Transport-Security": "max-age=31536000", "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class Limit:
    """At most `limit` tries per person or address in `window` seconds."""

    def __init__(self, what: str, limit: int, window: float) -> None:
        self.what, self.rule = what, (limit, window)

    def full(self, who: str) -> bool:
        return store.full(self.what, who, *self.rule)

    def take(self, who: str) -> int | None:
        return store.take(self.what, who, *self.rule)


store = Store(settings.data, settings.keep_days, settings.max_bytes)
by_visitor, by_key, by_name = Limit("visitor", 10, 900), Limit("key", 10, 900), Limit("name", 30, 3600)
by_code, by_flag, by_remove = Limit("code", 5, 900), Limit("flag", 60, 3600), Limit("remove", 20, 3600)
by_picture = Limit("picture", 60, 3600)
by_device = Limit("device", 10, 900)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async def tidy():
        while True:
            try:
                if n := await run_in_threadpool(store.tidy):
                    LOG.info("Deleted %d visit(s) past the age or size limit", n)
            except Exception:
                LOG.exception("Tidying failed")
            await asyncio.sleep(TIDY_EVERY_S)
    task = asyncio.create_task(tidy())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(HERE / "templates")
app.mount("/static", StaticFiles(directory=HERE / "static"))
app.mount("/shared", StaticFiles(directory=SHARED))


def visitor(request: Request) -> str:
    """The visitor's address, for the limits. The web front sets the header itself, over whatever a visitor sent."""
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.scope["path"]      # what routing uses, not an address rebuilt from the client's Host header
    host = request.headers.get("host", "").lower().removesuffix(":443")
    if host != settings.address and path != "/healthz":
        return JSONResponse({"detail": "unknown address"}, 421)
    station = path.startswith("/api/station/")
    if station:
        # The right key always gets in: wrong ones from the same address (a shared one, or an old key still set
        # somewhere) must not hold the station up. The key is 32 random bytes, far too long to guess.
        kind, _, key = request.headers.get("authorization", "").partition(" ")
        if kind.lower() != "bearer" or not await run_in_threadpool(store.station_key_ok, key.strip()):
            if await run_in_threadpool(by_key.take, visitor(request)) is None:
                return JSONResponse({"detail": "too many tries"}, 429)
            return JSONResponse({"detail": "wrong key"}, 401)
    elif request.method not in ("GET", "HEAD") and request.headers.get("origin") != settings.url:
        return JSONResponse({"detail": "this request came from another site"}, 403)
    elif path not in OPEN and not path.startswith(("/static/", "/shared/")):
        request.state.viewer = await run_in_threadpool(store.signed_in, request.cookies.get(COOKIE))
        if not request.state.viewer:
            if path in PAGES:
                return RedirectResponse("/login", 303, HEADERS)
            return JSONResponse({"detail": "sign in first"}, 401, HEADERS)
    r = await call_next(request)
    r.headers.update(HEADERS)
    if path in PAGES and await run_in_threadpool(store.renew, request.cookies[COOKIE]):
        r.set_cookie(COOKIE, request.cookies[COOKIE], max_age=SESSION_S, **SAFE)
    if path.startswith("/media/"):
        r.headers["Cache-Control"] = "private, max-age=600"      # short: a removed visit should be gone everywhere
    elif not path.startswith(("/static/", "/shared/")):
        r.headers["Cache-Control"] = "no-store"
    return r


@app.exception_handler(Busy)
def busy(request: Request, _):
    return page(request, "login.html", 503, error="The site is busy. Wait a moment and try again.")


def site_name() -> str:
    return store.site(settings.name)


def page(request: Request, template: str, status: int = 200, **more):
    return templates.TemplateResponse(request, template, {"site": site_name(), **more}, status_code=status)


@app.get("/healthz")
def healthz():
    store.one("SELECT 1 FROM visits LIMIT 1")
    return {"ok": True}


@app.get("/robots.txt")
def robots():
    return HTMLResponse("User-agent: *\nDisallow: /\n", media_type="text/plain")


# ---- signing in ---------------------------------------------------------------------------------------------
# A right password leads to the birds, to the page for a code (two-step login), or, for the temporary login of an
# invite, to the page where the viewer chooses their own. A short-lived cookie remembers it in between.
SAFE = dict(path="/", secure=True, httponly=True, samesite="lax")
TOO_MANY = "Too many tries. Wait a while and try again."


def go(to: str, session: int | None = None, step: str | None = None) -> RedirectResponse:
    """On to the next page: signed in as `session`, or with `step` still to do. Ends the step before it."""
    r = RedirectResponse(to, 303)
    if session is not None:
        r.set_cookie(COOKIE, store.sign_in(session), max_age=SESSION_S, **SAFE)
        r.set_cookie(DEVICE, store.remember_device(session), max_age=DEVICE_S, **SAFE)
    if step is None:
        r.delete_cookie(STEP, path="/", secure=True, httponly=True)
    else:
        r.set_cookie(STEP, step, max_age=STEP_S, **SAFE)
    return r


def password_was_right(viewer: int, then: str = "/") -> RedirectResponse:
    return go("/code", step=store.start_step("code", str(viewer))) if store.two_step(viewer) else go(then, session=viewer)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return page(request, "login.html")


@app.post("/login")
def login(request: Request, name: Annotated[str, Form(max_length=80)] = "",
          password: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    name = " ".join(name.split())
    # A try the visitor's own limit refuses counts against nobody else. Then the username's limit, which also stops
    # guessing from many addresses; a device that signed in as this viewer before has its own instead.
    if (first := by_visitor.take(visitor(request))) is None:
        return page(request, "login.html", 429, error=TOO_MANY)
    device = store.known_device(request.cookies.get(DEVICE), name)
    tries = first, by_device.take(device) if device else by_name.take(name.casefold())
    if None in tries:
        return page(request, "login.html", 429, error=TOO_MANY)
    match store.check_login(name, password):
        case ("viewer", viewer):
            store.give_back(*tries)
            return password_was_right(int(viewer))
        case ("invite", temporary):
            store.give_back(*tries)
            return go("/setup", step=store.start_step("setup", temporary))
    return page(request, "login.html", 401, error="That username and password don't match.", name=name)


def weak(password: str, *known: str) -> str | None:
    """What is wrong with a new password, or None. Length counts, and only what isn't easily guessed counts to it."""
    if len(password) < MIN_PASSWORD:
        return f"Choose a password of at least {MIN_PASSWORD} characters."
    rest = password.casefold()
    for word in sorted({w for k in known for w in (k.casefold(), *k.casefold().split()) if len(w) > 2} | EASY, key=len, reverse=True):
        rest = rest.replace(word, "")
    if len(rest) < 8 or len(set(rest)) < 6:
        return "That password is too easy to guess. A few words that don't belong together work well."
    return None


def own_login(request: Request, invite, status: int = 200, name: str = "", error: str | None = None):
    return page(request, "setup.html", status, person=invite["person"], name=name, error=error, least=MIN_PASSWORD)


@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    invite = store.invited(store.step(request.cookies.get(STEP), "setup") or "")
    return own_login(request, invite, name=invite["name"] or "") if invite else RedirectResponse("/login", 303)


@app.post("/setup")
def setup(request: Request, name: Annotated[str, Form(max_length=80)] = "",
          password: Annotated[str, Form(max_length=MAX_PASSWORD)] = "",
          again: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    token = request.cookies.get(STEP, "")
    invite = store.invited(store.step(token, "setup") or "")
    if not invite:
        return RedirectResponse("/login", 303)
    name = " ".join(name.split())
    error = None
    if not USERNAME.fullmatch(name):
        error = "Choose a username of 3 to 40 letters, digits, spaces or . _ - @"
    elif name.casefold() == invite["login"].casefold():
        error = "Choose a username of your own, not the temporary one."
    elif password != again:
        error = "The two passwords aren't the same."
    else:
        error = weak(password, name, invite["person"], site_name(), settings.address)
    if error:
        return own_login(request, invite, 400, name, error)
    try:
        viewer = store.accept_invite(invite["login"], name, password)
    except NameTaken:
        return own_login(request, invite, 409, name, "Somebody has that username already. Choose another.")
    if viewer is None:
        return RedirectResponse("/login", 303)
    store.end_step(token)
    return password_was_right(viewer, then="/account")


@app.get("/code", response_class=HTMLResponse)
def code_page(request: Request):
    return page(request, "code.html") if store.step(request.cookies.get(STEP), "code") else RedirectResponse("/login", 303)


@app.post("/code")
def code(request: Request, code: Annotated[str, Form(max_length=40)] = ""):
    token = request.cookies.get(STEP, "")
    viewer = store.step(token, "code")
    if not viewer:
        return RedirectResponse("/login", 303)
    if (attempt := by_code.take(viewer)) is None:
        return page(request, "code.html", 429, error=TOO_MANY)
    if not store.code_ok(int(viewer), code):
        return page(request, "code.html", 401, error="That code isn't right, or was used already. Wait for the next one.")
    store.give_back(attempt)
    store.end_step(token)
    return go("/", session=int(viewer))


# ---- a viewer's own login -------------------------------------------------------------------------------------
def account(request: Request, status: int = 200, **more):
    return page(request, "account.html", status, **{"viewer": request.state.viewer["name"],
                                                    "on": bool(request.state.viewer["two_step"]),
                                                    "admin": request.state.viewer["admin"], "least": MIN_PASSWORD} | more)


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request):
    return account(request)


def confirmed(request: Request, password: str, show=account):
    """Changing how somebody signs in needs their password: a phone left on the table isn't enough. Returns the page
    to show when it is wrong, else None."""
    viewer = request.state.viewer["id"]
    attempt = by_code.take(str(viewer))
    if attempt is None:
        return show(request, 429, error=TOO_MANY)
    if not store.viewer_password_ok(viewer, password):
        return show(request, 401, error="That isn't your password.")
    store.give_back(attempt)
    return None


@app.post("/account/password")
def new_password(request: Request, password: Annotated[str, Form(max_length=MAX_PASSWORD)] = "",
                 fresh: Annotated[str, Form(max_length=MAX_PASSWORD)] = "",
                 again: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    v = request.state.viewer
    error = "The two new passwords aren't the same." if fresh != again else \
        weak(fresh, v["name"], v["person"], site_name(), settings.address)
    if error:
        return account(request, 400, error=error)
    if wrong := confirmed(request, password):
        return wrong
    store.change_password(v["id"], fresh, keep=request.cookies[COOKIE])
    return account(request, done="Your password is changed, and your other devices are signed out.")


def scan(request: Request, secret: str, status: int = 200, error: str | None = None):
    link = totp.link(secret, site_name(), request.state.viewer["name"])
    qr = segno.make(link, error="m", micro=False)
    return account(request, status, error=error, link=link, secret=" ".join(re.findall(".{1,4}", secret)),
                   qr=qr.svg_inline(scale=5, border=4, light="#fff", dark="#000", omitsize=True))


@app.post("/account/two-step")
def two_step(request: Request, password: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    if request.state.viewer["two_step"]:
        return RedirectResponse("/account", 303)
    return confirmed(request, password) or scan(request, store.new_totp(request.state.viewer["id"]))


@app.post("/account/two-step/on")
def two_step_on(request: Request, code: Annotated[str, Form(max_length=40)] = ""):
    viewer = request.state.viewer["id"]
    secret = store.waiting_totp(viewer)
    if not secret:
        return RedirectResponse("/account", 303)
    if (attempt := by_code.take(str(viewer))) is None:
        return account(request, 429, error=TOO_MANY)
    codes = store.turn_on_totp(viewer, code, keep=request.cookies[COOKIE])
    if codes is None:
        return scan(request, secret, 401, "That code isn't right. Check that your phone sets its clock by itself.")
    store.give_back(attempt)
    return account(request, on=True, codes=codes)


@app.post("/account/two-step/off")
def two_step_off(request: Request, password: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    if wrong := confirmed(request, password):
        return wrong
    store.turn_off_totp(request.state.viewer["id"])
    return RedirectResponse("/account", 303)


# ---- the admin's page: who has a login --------------------------------------------------------------------------
# An admin is made on the server (python -m birdportal admin "Name"), needs two-step login, and types their password
# to open the page. Admins can't change each other here, so one stolen login can't lock out the rest.
# The parts of the domain can't hold a dot themselves, so there is only one way to match and a long address stays quick.
EMAIL = re.compile(r"[^\s@<>,;:?&\"()\[\]\\]+@[^\s@<>,;:?&\"()\[\]\\.]+(?:\.[^\s@<>,;:?&\"()\[\]\\.]+)+")


def people(request: Request, status: int = 200, **more):
    return page(request, "people.html", status, **{"locked": False, "people": store.people(), "invites": store.open_invites(),
                                                   "version": version_label} | more)


def locked(request: Request, status: int = 200, **more):
    return page(request, "people.html", status, locked=True, viewer=request.state.viewer["name"], **more)


def not_admin(request: Request):
    """The page to show instead of the admin's, or None when they may see it."""
    v = request.state.viewer
    if not v["admin"]:
        raise HTTPException(404)
    if not v["two_step"]:
        return account(request, 403, error="The People page needs two-step login. Turn it on here first.")
    return None if store.step(request.cookies.get(STEP), "admin") == str(v["id"]) else locked(request)


@app.get("/people", response_class=HTMLResponse)
def people_page(request: Request):
    return not_admin(request) or people(request)


@app.post("/people/open")
def open_people(request: Request, password: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    v = request.state.viewer
    if not v["admin"] or not v["two_step"]:
        return not_admin(request)
    if wrong := confirmed(request, password, show=locked):
        return wrong
    r = RedirectResponse("/people", 303)
    r.set_cookie(STEP, store.start_step("admin", str(v["id"])), max_age=STEP_S, **SAFE)
    return r


@app.post("/people/invite")
def make_invitation(request: Request, person: Annotated[str, Form(max_length=80)] = "",
                    email: Annotated[str, Form(max_length=200)] = ""):
    """The invitation, ready to send. It is shown once, and the email address only goes into the link to the admin's
    own email app."""
    if refused := not_admin(request):
        return refused
    person, email = " ".join(person.split()), email.strip()
    if not 0 < len(person) <= 40 or not person.isprintable():
        return people(request, 400, error="Type a name of at most 40 characters.")
    if email and not EMAIL.fullmatch(email):
        return people(request, 400, error="That isn't an email address.", person=person)
    if store.is_admin(person):
        return people(request, 409, error=f"{person} is an admin. Only the command line on the server can change that login.")
    text = invitation.text(settings, site_name(), person, *store.invite(person))
    return page(request, "invitation.html", person=person, text=text, mailto=invitation.mailto(site_name(), email, text))


@app.post("/people/change")
def change_person(request: Request, person: Annotated[str, Form(max_length=80)] = "",
                  what: Annotated[str, Form(max_length=20)] = ""):
    if refused := not_admin(request):
        return refused
    if store.is_admin(person):
        return people(request, 409, error=f"{person} is an admin. Only the command line on the server can change that login.")
    match what:
        case "withdraw":
            store.withdraw(person)
        case "signout":
            store.sign_out_everywhere(person)
        case "no-two-step" if viewer := store.viewer(person):
            store.turn_off_totp(viewer)
        case "remove":
            store.remove_viewer(person)
        case _:
            raise HTTPException(400)
    return RedirectResponse("/people", 303)


@app.post("/logout")
def logout(request: Request):
    store.sign_out(request.cookies.get(COOKIE, ""))
    r = RedirectResponse("/login", 303)
    r.delete_cookie(COOKIE, path="/", secure=True, httponly=True)
    return r


# ---- what viewers see ---------------------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return page(request, "home.html", viewer=request.state.viewer["name"], admin=request.state.viewer["admin"],
                book=store.book()[0] is not None)


@app.get("/collection", response_class=HTMLResponse)
def collection(request: Request):
    return page(request, "collection.html")


def visit_id(visit: str) -> str:
    if not VISIT_ID.fullmatch(visit):
        raise HTTPException(404)
    return visit


Visit = Annotated[str, Depends(visit_id)]


def as_json(r) -> dict:
    has = {k: store.file(r["id"], k).exists() for k in KINDS}
    v = int(r["updated"])      # changes the address when a longer clip replaces one a browser has kept
    return {"id": r["id"], "day": r["day"], "time": r["time"], "species": r["species"], "also": json.loads(r["also"]),
            "feeder": r["feeder"], "photo": f"/media/{r['id']}.jpg?v={v}" if has["jpg"] else None,
            "clip": f"/media/{r['id']}.mp4?v={v}" if has["mp4"] else None}


@app.get("/api/day")
def day(day: str | None = None):
    """A day's visits, newest first, and the days before and after it that have any. No day: the newest one."""
    if day is not None and not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
        raise HTTPException(400, "day must be YYYY-MM-DD")
    day = day or store.one("SELECT MAX(day) d FROM visits")["d"]
    w = store.extras().get("weather")
    return {"weather": w if w and 0 <= time.time() - w["ts"] < WEATHER_S else None,
            "day": day, "visits": [as_json(r) for r in store.all("SELECT * FROM visits WHERE day=? ORDER BY ts DESC", day)],
            "before": store.one("SELECT MAX(day) d FROM visits WHERE day < ?", day)["d"],
            "after": store.one("SELECT MIN(day) d FROM visits WHERE day > ?", day)["d"]}


@app.get("/api/birds")
def birds():
    """Every kind of bird on the portal: how many visits, the first and last day, and its newest visit with a photo."""
    out: dict[str, dict] = {}
    for r in store.all("SELECT * FROM visits ORDER BY ts DESC"):
        for species in {r["species"], *json.loads(r["also"])}:
            b = out.setdefault(species, {"species": species, "visits": 0, "last": r["day"], "photo": None})
            b["visits"] += 1
            b["first"] = r["day"]
            if b["photo"] is None and r["species"] == species:
                b["photo"] = as_json(r)["photo"]
    return {"birds": sorted(out.values(), key=lambda b: (-b["visits"], b["species"]))}


@app.get("/media/{visit}.{kind}")
def media(visit: Visit, kind: str):
    if kind not in KINDS or not store.one("SELECT 1 FROM visits WHERE id=?", visit) or not store.file(visit, kind).exists():
        raise HTTPException(404)
    return FileResponse(store.file(visit, kind), media_type=KINDS[kind])


@app.get("/api/book")
def book():
    """The collection book: a page per year, and per feeder when there are several. `day` is the first day in that
    year on which this portal has a visit of the bird, or None."""
    days: dict[tuple, str] = {}
    for r in store.all("SELECT day, species, also, feeder FROM visits ORDER BY ts DESC"):
        for species in (r["species"], *json.loads(r["also"])):
            for feeder in (None, r["feeder"]):
                days[r["day"][:4], feeder, species] = r["day"]
    choices = store.choices()
    can = {c["species"] for c in choices}
    out = [{"year": p["year"], "feeder": p["feeder"], "to_find": p["to_find"], "found": [
        {"species": b["species"], "first": b["first"], "visits": b["visits"], "can_choose": b["species"] in can,
         "picture": picture_url(b["picture"]),
         "day": days.get((str(p["year"]), p["feeder"], b["species"]))} for b in p["found"]]} for p in store.book()[1]]
    # A picture chosen a moment ago: the frame itself, until the station has cut the bird out of it.
    for species, frame in store.chosen().items():
        c = next((c for c in choices if (c["species"], c["frame"]) == (species, frame)), None)
        v = c and store.one("SELECT day, feeder FROM visits WHERE id=?", c["visit"])
        for b in (b for p in out if v and str(p["year"]) == v["day"][:4] and p["feeder"] in (None, v["feeder"]) for b in p["found"]):
            if b["species"] == species:
                b["picture"] = picture_url(c["picture"])
    return {"pages": out}


def picture_url(name: str | None) -> str | None:
    return f"/media/book/{name}.jpg" if name else None


@app.get("/api/about")
def about():
    """The birds' cards, and the species list for "Wrong bird?"."""
    extras, portraits, waiting = store.extras(), {}, store.chosen()
    for p in store.book()[1]:           # oldest year first, so the newest picture stays
        for b in p["found"]:
            if b["picture"]:
                portraits[p["feeder"], b["species"]] = picture_url(b["picture"])
    for c in extras.get("choices", []):         # chosen a moment ago
        if waiting.get(c["species"]) == c["frame"]:
            portraits.update({k: picture_url(c["picture"]) for k in portraits if k[1] == c["species"]})
    return {"species": extras.get("species", []), "choosable": sorted({c["species"] for c in extras.get("choices", [])}),
            "cards": [c | {"picture": portraits.get((c["feeder"], c["species"]))} for c in extras.get("cards", [])]}


@app.get("/api/pictures")
def pictures(species: str):
    """The frames to choose a bird's picture from, newest visit first, and the chosen one (None: the station's pick)."""
    chosen = next((b.get("chosen") for p in reversed(store.book()[1]) for b in p["found"]
                   if b["species"] == species and b.get("chosen")), None)
    when = {r["id"]: r for r in store.all("SELECT id, day, time FROM visits")}
    return {"chosen": store.chosen().get(species, chosen), "frames": [
        {"frame": c["frame"], "picture": picture_url(c["picture"]), "day": when[c["visit"]]["day"], "time": when[c["visit"]]["time"]}
        for c in store.choices() if c["species"] == species and c["visit"] in when]}


class ChoiceIn(BaseModel):
    species: str = Field(max_length=80)
    frame: int | None = None


@app.post("/api/pictures")
def choose_picture(request: Request, body: ChoiceIn):
    """Choose the bird's picture, for everybody and on the station too; no frame: the station picks it again."""
    of_bird = [c for c in store.choices() if c["species"] == body.species]
    choice = next((c for c in of_bird if c["frame"] == body.frame), None)
    if not of_bird or (body.frame is not None and not choice):
        raise HTTPException(404)
    if by_picture.take(str(request.state.viewer["id"])) is None:
        raise HTTPException(429, "too many at once, try again later")
    store.choose_picture(body.species, choice)
    return {"ok": True}


@app.get("/media/book/{picture}.jpg")
def book_picture(picture: str):
    if not VISIT_ID.fullmatch(picture) or not store.picture(picture).exists():      # only those in the book are kept
        raise HTTPException(404)
    return FileResponse(store.picture(picture), media_type="image/jpeg")


class Note(BaseModel):
    note: str = Field("", max_length=200)


@app.post("/api/visits/{visit}/wrong")
def wrong(request: Request, visit: Visit, body: Note):
    """"Wrong bird?": kept until the station collects it."""
    if not store.one("SELECT 1 FROM visits WHERE id=?", visit):
        raise HTTPException(404)
    if by_flag.take(str(request.state.viewer["id"])) is None:
        raise HTTPException(429, "too many at once, try again later")
    store.feedback(visit, "wrong", " ".join(body.note.split())[:80])
    return {"ok": True}


@app.post("/api/visits/{visit}/remove")
def remove(request: Request, visit: Visit, body: Note):
    """Flag a visit for removal. Its files go at once, and this id for good. The station keeps its own copy, and
    whoever runs it decides in Review: if it may show after all, the station sends it again under a new id."""
    if not store.one("SELECT 1 FROM visits WHERE id=?", visit):
        raise HTTPException(404)
    if by_remove.take(str(request.state.viewer["id"])) is None:
        raise HTTPException(429, "too many at once, try again later")
    store.drop_visit(visit, for_good=True)
    store.feedback(visit, "remove", " ".join(body.note.split()))
    store.unbook(visit)
    return {"ok": True}


# ---- the home station's door --------------------------------------------------------------------------------
Text = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f<>]+$")]


class VisitIn(BaseModel):
    ts: float = Field(gt=1_500_000_000, lt=5_000_000_000)
    day: str = Field(pattern=r"^\d{4}-\d\d-\d\d$")
    time: str = Field(pattern=r"^\d\d:\d\d$")
    species: Text
    also: list[Text] = Field([], max_length=10)
    feeder: Text | None = None


@app.get("/api/station/hello")
def hello():
    """Which portal this is (a new database gets another id, and the station then sends everything again)."""
    return {"portal": store.meta("portal_id"), "max_clip": settings.max_clip, "keep_days": settings.keep_days,
            "book": {"digest": store.book()[0], "missing": store.missing_pictures(), "extras": True},
            "book_from": float(store.meta("book_from") or 0)}     # visits before it stay out: everything was erased then


@app.put("/api/station/visits/{visit}/{kind}")
async def upload(request: Request, visit: Visit, kind: str):
    """A picture or clip, before the visit itself: viewers only see it once the visit is there."""
    if kind not in KINDS:
        raise HTTPException(404)
    if await run_in_threadpool(store.is_gone, visit):
        raise HTTPException(410, "removed here")
    return await receive(request, store.file(visit, kind), kind)


async def receive(request: Request, path: Path, kind: str) -> dict:
    """Store an upload as `path`, once all of it is there and looks like its kind."""
    limit = settings.max_clip if kind == "mp4" else MAX_PHOTO
    if int(request.headers.get("content-length") or 0) > limit:
        raise HTTPException(413, "too big")
    if not await run_in_threadpool(store.has_room):
        raise HTTPException(507, "the disk is almost full")
    tmp = path.with_name(f"{path.stem}.{secrets.token_hex(4)}.part")
    size, head = 0, b""
    try:
        with open(tmp, "wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "too big")
                if len(head) < 12:
                    head += chunk[:12 - len(head)]
                await run_in_threadpool(fh.write, chunk)
        if not (head.startswith(b"\xff\xd8\xff") if kind == "jpg" else head[4:8] == b"ftyp"):
            raise HTTPException(415, "not a JPEG or MP4")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return {"bytes": size}


@app.put("/api/station/visits/{visit}")
def put_visit(visit: Visit, body: VisitIn):
    if store.is_gone(visit):
        raise HTTPException(410, "removed here")
    store.put_visit(visit, body.model_dump())
    return {"ok": True}


@app.delete("/api/station/visits/{visit}")
def delete_visit(visit: Visit):
    store.drop_visit(visit, for_good=False)
    store.unbook(visit)      # its picture in the collection book goes now, not with the station's next book
    return {"ok": True}


class BirdIn(BaseModel):
    species: Text
    first: str = Field(pattern=r"^\d{4}-\d\d-\d\d$")
    visits: int = Field(ge=1)
    picture: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    visit: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")       # the one in the picture, if it was sent here
    chosen: int | None = None           # the frame, when a person chose the picture


class PageIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    feeder: Text | None = None
    found: list[BirdIn] = Field(max_length=2000)
    to_find: list[Text] = Field(max_length=2000)


class CardIn(BaseModel):
    species: Text
    feeder: Text | None = None
    scientific: str = Field("", max_length=80)
    note: str = Field("", max_length=500)
    facts: list[Annotated[str, Field(max_length=300)]] = Field([], max_length=10)
    links: dict[Text, Annotated[str, Field(pattern=r"^https://[^\s]+$", max_length=300)]] = Field({}, max_length=5)
    first: str | None = Field(None, pattern=r"^\d{4}-\d\d-\d\d$")
    today: int = 0
    week: int = 0
    year: int = 0
    all_time: int = 0
    days_this_year: int = 0
    streak: int = 0
    busiest_hour: int | None = Field(None, ge=0, le=23)
    most_at_once: int | None = None
    rank: int | None = None
    ranked: int = 0


class SpeciesIn(BaseModel):
    name: Text
    scientific: str = Field("", max_length=80)
    season: int | None = None
    season_text: str | None = Field(None, max_length=80)


class WeatherIn(BaseModel):
    temp: float
    unit: str = Field(max_length=8)
    ts: float


class FrameIn(BaseModel):
    species: Text
    visit: str = Field(pattern=r"^[0-9a-f]{32}$")
    frame: int
    picture: str = Field(pattern=r"^[0-9a-f]{32}$")


class ExtrasIn(BaseModel):
    site: Text | None = None
    cards: list[CardIn] = Field([], max_length=5000)
    species: list[SpeciesIn] = Field([], max_length=5000)
    weather: WeatherIn | None = None
    choices: list[FrameIn] = Field([], max_length=50000)


class BookIn(BaseModel):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    pages: list[PageIn] = Field(max_length=500)
    extras: ExtrasIn | None = None


@app.put("/api/station/book")
def put_book(body: BookIn):
    """The whole collection book, in place of the one before. Answers which of its pictures aren't here yet."""
    store.put_book(body.digest, [p.model_dump() for p in body.pages], body.extras and body.extras.model_dump())
    return {"missing": store.missing_pictures()}


@app.put("/api/station/book/{picture}")
async def put_book_picture(request: Request, picture: str):
    if not VISIT_ID.fullmatch(picture) or picture not in await run_in_threadpool(store.book_pictures):
        raise HTTPException(404, "not in the book")
    done = await receive(request, store.picture(picture), "jpg")
    if picture not in await run_in_threadpool(store.book_pictures):          # its visit was removed in the meantime
        store.picture(picture).unlink(missing_ok=True)
        raise HTTPException(404, "not in the book")
    return done


@app.get("/api/station/feedback")
def feedback():
    return {"feedback": [dict(r) for r in store.all("SELECT id, visit, kind, note FROM feedback ORDER BY id LIMIT 200")]}


class Seen(BaseModel):
    ids: list[int] = Field(max_length=200)


@app.post("/api/station/feedback/seen")
def feedback_seen(body: Seen):
    with store.tx() as c:
        c.executemany("DELETE FROM feedback WHERE id=?", [(i,) for i in body.ids])
    return {"ok": True}


assert urlsplit(settings.url).hostname, "PORTAL_ADDRESS must be a host name such as birds.example.org"
