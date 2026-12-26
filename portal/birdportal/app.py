"""The portal's web app: a sign-in, the day's birds, their clips, and the door the home station uploads through.

Three rules hold it together:
* Every page, picture and clip needs a viewer's sign-in; only the sign-in and invite pages and their styles don't.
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
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import settings
from .store import KINDS, MAX_PASSWORD, MIN_PASSWORD, SESSION_S, VISIT_ID, Store

HERE = Path(__file__).resolve().parent
SHARED = next(p for p in (HERE / "shared", HERE.parents[1] / "app/wbs/static") if p.is_dir())   # image, or the repo
LOG = logging.getLogger("portal")
COOKIE = "__Host-portal"        # the prefix makes browsers insist on HTTPS and on this exact address
MAX_PHOTO = 5_000_000
OPEN = {"/login", "/invite", "/healthz", "/robots.txt"}
TIDY_EVERY_S = 3600
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "media-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; "
                               "base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Strict-Transport-Security": "max-age=31536000", "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class Limit:
    """At most `limit` failures per key in `window` seconds, in memory. A restart forgets them."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self.hits: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    def full(self, key: str) -> bool:
        with self.lock:
            q = self.hits.get(key, deque())
            while q and q[0] < time.time() - self.window:
                q.popleft()
            return len(q) >= self.limit

    def hit(self, key: str) -> None:
        with self.lock:
            if len(self.hits) > 4096:
                self.hits.pop(next(iter(self.hits)))
            self.hits.setdefault(key, deque()).append(time.time())


store = Store(settings.data, settings.keep_days, settings.max_bytes)
by_visitor, by_name, by_flag = Limit(10, 900), Limit(30, 3600), Limit(60, 3600)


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
    path = request.url.path
    host = request.headers.get("host", "").lower().removesuffix(":443")
    if host != settings.address and path != "/healthz":
        return JSONResponse({"detail": "unknown address"}, 421)
    station = path.startswith("/api/station/")
    if station:
        if by_visitor.full("key " + visitor(request)):
            return JSONResponse({"detail": "too many tries"}, 429)
        kind, _, key = request.headers.get("authorization", "").partition(" ")
        if kind.lower() != "bearer" or not await run_in_threadpool(store.station_key_ok, key.strip()):
            by_visitor.hit("key " + visitor(request))
            return JSONResponse({"detail": "wrong key"}, 401)
    elif request.method not in ("GET", "HEAD") and request.headers.get("origin") != settings.url:
        return JSONResponse({"detail": "this request came from another site"}, 403)
    elif path not in OPEN and not path.startswith(("/static/", "/shared/")):
        request.state.viewer = await run_in_threadpool(store.signed_in, request.cookies.get(COOKIE))
        if not request.state.viewer:
            if path == "/":
                return RedirectResponse("/login", 303, HEADERS)
            return JSONResponse({"detail": "sign in first"}, 401, HEADERS)
    r = await call_next(request)
    r.headers.update(HEADERS)
    if path.startswith("/media/"):
        r.headers["Cache-Control"] = "private, max-age=86400"
    elif not path.startswith(("/static/", "/shared/")):
        r.headers["Cache-Control"] = "no-store"
    return r


def page(request: Request, template: str, status: int = 200, **more):
    return templates.TemplateResponse(request, template, {"site": settings.name, **more}, status_code=status)


@app.get("/healthz")
def healthz():
    store.one("SELECT 1 FROM visits LIMIT 1")
    return {"ok": True}


@app.get("/robots.txt")
def robots():
    return HTMLResponse("User-agent: *\nDisallow: /\n", media_type="text/plain")


# ---- signing in ---------------------------------------------------------------------------------------------
def signed_in(viewer: int) -> RedirectResponse:
    r = RedirectResponse("/", 303)
    r.set_cookie(COOKIE, store.sign_in(viewer), max_age=SESSION_S, path="/", secure=True, httponly=True, samesite="lax")
    return r


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return page(request, "login.html")


@app.post("/login")
def login(request: Request, name: Annotated[str, Form(max_length=80)] = "",
          password: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    name = " ".join(name.split())
    who = [(by_visitor, visitor(request)), (by_name, name.casefold())]
    if any(limit.full(key) for limit, key in who):
        return page(request, "login.html", 429, error="Too many tries. Wait a while and try again.")
    viewer = store.check_login(name, password)
    if viewer is None:
        for limit, key in who:
            limit.hit(key)
        return page(request, "login.html", 401, error="That name and password don't match.", name=name)
    return signed_in(viewer)


@app.get("/invite", response_class=HTMLResponse)
def invite_page(request: Request):
    """The code sits after the # of the link, which browsers don't send: it stays out of every log on the way."""
    return page(request, "invite.html", least=MIN_PASSWORD)


@app.post("/invite")
def accept(request: Request, token: Annotated[str, Form(max_length=100)] = "",
           password: Annotated[str, Form(max_length=MAX_PASSWORD)] = ""):
    if by_visitor.full(visitor(request)):
        return page(request, "invite.html", 429, least=MIN_PASSWORD, error="Too many tries. Wait a while and try again.")
    name = store.invited(token)
    if name is None:
        by_visitor.hit(visitor(request))
        return page(request, "invite.html", 404, least=MIN_PASSWORD,
                    error="This link was already used or is too old. Ask for a new one.")
    if len(password) < MIN_PASSWORD or password.casefold() == name.casefold():
        return page(request, "invite.html", 400, least=MIN_PASSWORD, token=token, name=name,
                    error=f"Choose a password of at least {MIN_PASSWORD} characters.")
    viewer = store.accept_invite(token, password)
    return signed_in(viewer) if viewer else RedirectResponse("/login", 303)


@app.post("/logout")
def logout(request: Request):
    store.sign_out(request.cookies.get(COOKIE, ""))
    r = RedirectResponse("/login", 303)
    r.delete_cookie(COOKIE, path="/", secure=True, httponly=True)
    return r


# ---- what viewers see ---------------------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return page(request, "home.html", viewer=request.state.viewer)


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
    return {"day": day, "visits": [as_json(r) for r in store.all("SELECT * FROM visits WHERE day=? ORDER BY ts DESC", day)],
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


class Note(BaseModel):
    note: str = Field("", max_length=200)


@app.post("/api/visits/{visit}/wrong")
def wrong(request: Request, visit: Visit, body: Note):
    """"Wrong bird?": kept until the station collects it."""
    if not store.one("SELECT 1 FROM visits WHERE id=?", visit):
        raise HTTPException(404)
    if by_flag.full(request.state.viewer):
        raise HTTPException(429, "too many at once, try again later")
    by_flag.hit(request.state.viewer)
    store.feedback(visit, "wrong", " ".join(body.note.split())[:80])
    return {"ok": True}


@app.post("/api/visits/{visit}/remove")
def remove(visit: Visit):
    """Delete a visit from the portal for good, at once. The station is told, and keeps its own copy."""
    if not store.one("SELECT 1 FROM visits WHERE id=?", visit):
        raise HTTPException(404)
    store.drop_visit(visit, for_good=True)
    store.feedback(visit, "remove")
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
    return {"portal": store.meta("portal_id"), "max_clip": settings.max_clip, "keep_days": settings.keep_days}


@app.put("/api/station/visits/{visit}/{kind}")
async def upload(request: Request, visit: Visit, kind: str):
    """A picture or clip, before the visit itself: viewers only see it once the visit is there."""
    if kind not in KINDS:
        raise HTTPException(404)
    if await run_in_threadpool(store.is_gone, visit):
        raise HTTPException(410, "removed here")
    limit = settings.max_clip if kind == "mp4" else MAX_PHOTO
    if int(request.headers.get("content-length") or 0) > limit:
        raise HTTPException(413, "too big")
    if not store.has_room():
        raise HTTPException(507, "the disk is almost full")
    path = store.file(visit, kind)
    tmp = path.with_name(f"{visit}.{secrets.token_hex(4)}.part")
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
    return {"ok": True}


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
