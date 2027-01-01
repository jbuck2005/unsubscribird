"""Web UI + API, and the background collector / pre-labeller."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import shutil
import threading
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

import re
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, version_label
from . import autoconfirm, birds, feeders
from . import feederwatch
from . import patterns
from . import frames as framelib
from .collector import Collector
from .config import OLD_NAMES_USED, env, settings
from .db import ALSO, DB
from .auth import COOKIE, MAX_AGE, OLD_COOKIE, Auth, RateLimit
from .bakeoff import Bakeoff
from .detect import Detector
from .embed import EmbedWorker, Embedder
from .health import DeepHealth
from .prefs import Prefs
from .portal import Portal
from .prelabel import Prelabeler, consensus
from .recognition import Recognizer
from .species import PRIVATE
from .retention import Retention
from .triage import Triage
from .train import Trainer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
LOG = logging.getLogger("unsub")
HERE = Path(__file__).parent

db = DB(settings.db_path)
prefs = Prefs(settings, db)
collector = Collector(settings, db)
prelabeler = Prelabeler(settings, db)
embedder = Embedder(threads=settings.embed_threads)
embed_worker = EmbedWorker(settings, db, embedder, detector=Detector() if settings.detect_enabled else None)
collector.detector = embed_worker.detector
collector.on_covered = lambda trace: recognizer.refresh(trace)
health = DeepHealth(embed_worker.detector, embedder)
trainer = Trainer(db, embed_worker, settings.data_dir / "models")
recognizer = Recognizer(settings, db, collector.publish, canonical=lambda n: canonical(n, species_index()))
retention = Retention(settings, db)
triage = Triage(settings, db, recognizer)


class ForPortal:
    """What the portal shows besides the visits, as this site's own pages have it (portal.py)."""
    portrait = staticmethod(lambda trace, species: recognizer.portrait(trace, species))
    pages = staticmethod(lambda since, without: collection_pages(since, without))
    cards = staticmethod(lambda since, without: portal_cards(since, without))
    choices = staticmethod(lambda sent: portal_choices(sent))
    choose = staticmethod(lambda species, frame_id: set_portrait(species, frame_id))
    species = staticmethod(lambda: api_public_species())
    weather = staticmethod(lambda: patterns.current(db))


portal = Portal(settings, db, recognizer.best_frame, lambda: public_where(), ForPortal)
weather = patterns.WeatherSampler(settings, db, settings.ha_api_url, settings.ha_token)
bakeoff = Bakeoff(db, prelabeler.lm, prelabeler, settings.image_dir, lambda n: canonical(n, species_index()))
if settings.ha_publish:
    collector.on_connected = recognizer.publish_discovery
    trainer.after_predict = lambda: recognizer.refresh()
prelabeler.after_visit = recognizer.refresh   # Home Assistant may have heard before LM Studio answered


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.image_dir.mkdir(parents=True, exist_ok=True)
    collector.start()
    trim_existing_clips()
    prelabeler.start()
    retention.start()
    triage.start()
    if settings.embed_enabled:
        embed_worker.start()
    if settings.ha_publish:
        recognizer.start()
    if settings.embed_enabled:
        trainer.start_scheduler(settings)
    weather.start()
    portal.start()
    if OLD_NAMES_USED:
        LOG.warning("Rename these settings in your .env (WBS_ is now UNSUB_; the old names still work for now): %s",
                    ", ".join(sorted(OLD_NAMES_USED)))
    LOG.info("%s %s started (images %s, db %s)", settings.site_name, version_label, settings.image_dir, settings.db_path)
    yield
    collector.stop.set()
    prelabeler.stop.set()
    embed_worker.stop.set()
    recognizer.stop.set()
    retention.stop.set()
    triage.stop.set()
    weather.stop.set()
    portal.stop.set()


app = FastAPI(title="un-subscribird", version=__version__, lifespan=lifespan)
auth = Auth(settings.data_dir)
PREFIX = re.compile(r"(/[A-Za-z0-9_-]+)+")


INGRESS_PEER = "172.30.32.2"   # Home Assistant's Supervisor: the only sender of Ingress requests


def from_ingress(scope) -> bool:
    """Opened from the Home Assistant sidebar, where HA has logged the person in already. The peer address is
    the TCP connection's (uvicorn only trusts X-Forwarded-For from itself), so a header can't fake it."""
    return settings.ingress and (scope.get("client") or ("",))[0] == INGRESS_PEER


def base_path(request: Request) -> str:
    """The prefix a reverse proxy serves us under (X-Forwarded-Prefix: /birds, or Ingress's X-Ingress-Path),
    or "" when reached directly. The proxy strips it, so routes never see it: only links, redirects and the
    cookie path use this."""
    header = "x-ingress-path" if from_ingress(request.scope) else "x-forwarded-prefix"
    prefix = request.headers.get(header, "").rstrip("/")
    return prefix if PREFIX.fullmatch(prefix) else ""


def logged_in(request: Request) -> bool:
    return not auth.enabled or from_ingress(request.scope) or auth.logged_in(request.cookies)


class HostCheck(TrustedHostMiddleware):
    """Refuses unknown Host headers, except through Ingress: those carry whatever name the person uses for
    Home Assistant, and only the Supervisor can send them."""

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and from_ingress(scope):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _netloc(value: str) -> str:
    """host[:port] of an address or a Host header, lower case, without the scheme's own port."""
    parts = urlsplit(value if "//" in value else f"//{value}")
    try:
        port = parts.port
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if not host:
        return ""
    if port in (None, {"http": 80, "https": 443}.get(parts.scheme)):
        return host
    return f"{host}:{port}"


def own_origin(request: Request) -> bool:
    """Did this request come from one of our own pages? Browsers put the page's address in Origin on every POST,
    PUT and DELETE. It must be the address the request was sent to (Host, or what a reverse proxy says the
    browser used) or UNSUB_PUBLIC_URL, port included: another web app on the same computer is another site.
    No Origin = not a browser page (curl, Home Assistant, a script), which carries no one's login cookie by
    accident. The scheme counts too, so an HTTPS proxy has to send X-Forwarded-Proto (or set UNSUB_PUBLIC_URL)."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    # http or https as the browser used it: what a reverse proxy says, else how the request reached us. A page at
    # http://host is another site than https://host (anyone on the network can serve the first).
    scheme = (request.headers.get("x-forwarded-proto") or request.scope.get("scheme") or "http").split(",")[0].strip().lower()
    sent_to = {(scheme, _netloc(f"{scheme}://{h}")) for h in (request.headers.get("host"),
                                                               request.headers.get("x-forwarded-host")) if h}
    sent_to.add((urlsplit(settings.public_url).scheme.lower(), _netloc(settings.public_url)))
    mine = (urlsplit(origin).scheme.lower(), _netloc(origin))
    return bool(mine[1]) and mine in sent_to


def security_headers() -> dict[str, str]:
    """Sent with every answer. Pages load only this site's own scripts, styles, pictures and clips, and may be
    framed only by this site and by Home Assistant (a dashboard card)."""
    ha = urlsplit(settings.ha_url)
    frames = "'self'" + (f" {ha.scheme}://{ha.netloc}" if ha.scheme in ("http", "https") and ha.netloc else "")
    return {
        "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                   "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; "
                                   f"base-uri 'self'; form-action 'self'; frame-ancestors {frames}",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "same-origin",
    }


def private_cache(request: Request) -> dict[str, str]:
    """For a picture or clip: with a login it may be one only the login shows, so a proxy must not keep it for
    others. The browser itself may (a clip is fetched in pieces while it plays)."""
    return {"Cache-Control": "private"} if auth.enabled and logged_in(request) else {}


MAX_BODY = 1024 * 1024      # bytes in one request; the largest real one (500 labels at once) is far smaller


class BodyLimit:
    """Refuses a request whose body is over MAX_BODY, before it is read into memory: by its Content-Length, or,
    for one sent in pieces without a length, as soon as the pieces add up to more."""

    def __init__(self, app, limit: int = MAX_BODY) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        refuse = JSONResponse({"detail": f"the request is over {self.limit} bytes"}, status_code=413,
                              headers={"Connection": "close"})
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > self.limit:
            return await refuse(scope, receive, send)
        seen, over, started = 0, False, False

        async def counted():
            nonlocal seen, over
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    over = True
                    raise BodyTooLarge
            return message

        async def sending(message):
            nonlocal started
            if over and not started:     # whatever the app makes of the broken-off body, the answer is ours
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counted, sending)
        except BaseException:
            if not over or started:
                raise
        if over and not started:
            await refuse(scope, receive, send)


class BodyTooLarge(Exception):
    pass


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Settings (/admin) and the private API need a login; the kids' page, clips and pictures don't (unless
    "Shown without a login" is set to nothing). Changes must come from our own pages (own_origin).
    The path comes from the scope, what routing uses: request.url is rebuilt from the client's Host header."""
    response = await _guarded(request, call_next)
    for name, value in security_headers().items():
        response.headers.setdefault(name, value)
    return response


async def _guarded(request: Request, call_next):
    path = request.scope["path"]
    if request.method not in SAFE_METHODS and not from_ingress(request.scope) and not own_origin(request):
        return JSONResponse({"detail": "this request came from another site (behind an HTTPS proxy, the proxy "
                                       "must send X-Forwarded-Proto, or set UNSUB_PUBLIC_URL)"}, status_code=403)
    public = auth.is_public(path, settings.public_footage == "login")
    if public or logged_in(request):
        response = await call_next(request)
        if request.method not in SAFE_METHODS:
            public_cache.clear()        # a label, a flag or a setting may change what the public pages say
    elif path.startswith("/api/"):
        response = JSONResponse({"detail": "login required"}, status_code=401)
    else:
        target = path + (f"?{request.url.query}" if request.url.query else "")
        response = RedirectResponse(f"{base_path(request)}/login?next={quote(target)}", status_code=303)
    if not public:      # pages and answers behind the login: no proxy or browser keeps a copy
        response.headers.setdefault("Cache-Control", "private, no-store")
    return response


app.add_middleware(BodyLimit)
app.add_middleware(HostCheck, allowed_hosts=settings.allowed_hosts)   # outermost: runs before the login
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates",
                            context_processors=[lambda request: {"base": base_path(request)}])
templates.env.globals["cfg"] = settings   # the same object prefs updates, so saved changes show on the next page


def static_version(static_dir: Path = HERE / "static") -> str:
    """A short hash of every file under static/, for the ?v= on page assets. The version number alone is not
    enough: a station that builds edge itself keeps the same version for many builds, and a phone kept the old
    app.js (the Review page without the Count only box) because its URL never changed."""
    h = hashlib.sha256()
    for f in sorted(static_dir.rglob("*")):
        if f.is_file():
            h.update(f.relative_to(static_dir).as_posix().encode() + b"\0")
            h.update(f.read_bytes())
    return h.hexdigest()[:12]


templates.env.globals["asset_v"] = static_version()


# ---- helpers ------------------------------------------------------------------
class PublicCache:
    """Answers of the public pages' API, kept for a few seconds. Each one reads every public visit, and anyone on
    the network can ask as often as they like. Emptied when something is changed through the site; a new visit from
    the camera shows a few seconds later instead. UNSUB_PUBLIC_CACHE_SECONDS=0 turns it off (the tests do)."""

    MAX = 256

    def __init__(self) -> None:
        self.seconds = float(env("UNSUB_PUBLIC_CACHE_SECONDS", "5"))
        self._kept: dict[tuple, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple, make):
        if self.seconds <= 0:
            return make()
        key = (settings.public_footage, *key)
        now = time.monotonic()
        with self._lock:
            hit = self._kept.get(key)
        if hit and now - hit[0] < self.seconds:
            return hit[1]
        value = make()
        with self._lock:
            if len(self._kept) >= self.MAX:
                self._kept.pop(next(iter(self._kept)))
            self._kept.pop(key, None)
            self._kept[key] = (now, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._kept.clear()


public_cache = PublicCache()


def known_species(name: str | None) -> bool:
    return name is None or db.one("SELECT 1 FROM species WHERE name=?", name) is not None or name == "Mystery bird"



def species_index() -> dict[str, str]:
    return {r["name"].lower(): r["name"] for r in db.q("SELECT name FROM species")}


def canonical(name: str | None, index: dict[str, str]) -> str | None:
    if not name:
        return name
    return index.get(name.strip().lower(), name.strip())


def about_links(names) -> dict[str, dict[str, str]]:
    """Where to read about each species: Wikipedia by scientific name (it redirects to the article), and Cornell's
    All About Birds for birds. Plain links: nothing is fetched from those sites until someone clicks."""
    rows = {r["name"]: r for r in db.q("SELECT name, scientific, kind FROM species WHERE scientific != ''")}
    out = {}
    for n in names:
        r = rows.get(n)
        if not r or r["name"] == "Unknown bird":
            continue
        links = {"Wikipedia": f"https://en.wikipedia.org/wiki/{quote(r['scientific'].replace(' ', '_'))}"}
        if r["kind"] == "bird":
            links["All About Birds"] = f"https://www.allaboutbirds.org/guide/{quote(n.replace(' ', '_'))}"
        out[n] = links
    return out


# What anyone on the network may see (visits v LEFT JOIN labels l). Unreviewed visits only with a named species
# from the list: nothing filters people, so Uncertain, catch-alls and free text wait for a human.
# A visit without a clip (the camera bridge could not fetch one) is still a visit: the home page shows its best
# frame instead. Only the /clips route needs a clip.
# A visit with a person in it is never public, whoever said so (your label, the trained model) and whether it is the
# visit's species or one of several: not on the kids' page, not as a picture or clip, not on a portal.
NOT_PRIVATE = f"""LOWER(COALESCE(l.species, v.rec_species, '')) != '{PRIVATE.lower()}'
                  AND NOT EXISTS (SELECT 1 FROM json_each(COALESCE({ALSO}, '[]'))
                                  WHERE LOWER(value) = '{PRIVATE.lower()}')"""
# Flagged for removal on the portal: hidden while it waits for an answer in Review, and for good when that is yes.
NOT_REMOVED = "v.removal IS NULL AND v.withheld=0"
# A bird behind a covered lens (lens.py) shows too, without a name.
PUBLIC_VISIT = f"""v.excluded=0 AND {NOT_REMOVED} AND COALESCE(l.species, v.rec_species) != 'Empty'
                  AND (l.species IS NOT NULL OR (v.rec_species IN (SELECT name FROM species)
                                                 AND v.rec_species != 'Other animal'
                                                 AND (v.rec_species != 'Unknown bird' OR v.rec_source='lens')))
                  AND {NOT_PRIVATE}"""
# "Shown without a login" set to confirmed visits only: a person has labelled it, and not as Empty.
PUBLIC_CONFIRMED = f"v.excluded=0 AND {NOT_REMOVED} AND l.species IS NOT NULL AND l.species != 'Empty' AND {NOT_PRIVATE}"


def public_where() -> str:
    """The SQL for a public visit under the current "Shown without a login" setting. With login for every page
    the visits are the recognised ones too: the login is asked for before any of them is served."""
    return PUBLIC_CONFIRMED if settings.public_footage == "confirmed" else PUBLIC_VISIT


def visit_by_key(key: str):
    """A visit by the name in a public address: its public id, or (links made before 0.32, and pages behind the
    login) its trace id."""
    return db.one("SELECT * FROM visits WHERE pid=?", key) or db.one("SELECT * FROM visits WHERE trace_id=?", key)


def is_private(species: str | None) -> bool:
    return (species or "").lower() == PRIVATE.lower()


def public_visit(trace_id: str) -> bool:
    return db.one(f"SELECT 1 FROM visits v LEFT JOIN labels l USING(trace_id) WHERE v.trace_id=? AND {public_where()}",
                  trace_id) is not None


def clip_basename(v, species: str | None) -> str:
    """YYYYMMDD_HHMMSS_species-name (visit time, best known species) for naming a visit's clip."""
    import re
    from datetime import datetime
    when = datetime.fromtimestamp(v["ts"]).strftime("%Y%m%d_%H%M%S")
    sp = re.sub(r"[^a-z0-9]+", "-", (species or "unidentified").lower().replace("'", "")).strip("-") or "unidentified"
    return f"{when}_{sp}"


def disagreement(model: dict | None, cons: dict | None) -> bool:
    """The trained model and LM Studio (or the motion check) name different things for this visit."""
    return bool(model and cons and model.get("species") and cons.get("species")
                and model["species"].strip().lower() != cons["species"].strip().lower())


def visit_disagrees(trace_id: str, index: dict[str, str]) -> bool:
    """disagreement() for one visit, with one query (the Disagree queue checks every unreviewed visit)."""
    sugg = [dict(s) for s in db.q("""SELECT s.source, s.bird_present, s.species, s.confidence, s.other_animal
                                     FROM suggestions s LEFT JOIN frames f ON f.id=s.frame_id
                                     WHERE s.trace_id=? AND s.source IN ('vlm','motion','model')
                                       AND (s.frame_id IS NULL OR f.rejected=0)
                                       AND s.trace_id NOT IN (SELECT trace_id FROM visits WHERE rec_source='lens')
                                     ORDER BY s.id""", trace_id)]
    models = [s for s in sugg if s["source"] == "model"]
    cons = consensus([s for s in sugg if s["source"] != "model"])
    if cons:
        cons["species"] = canonical(cons["species"], index)
    model = models[-1] if models else None
    return disagreement(model and {**model, "species": canonical(model["species"], index)}, cons)


def visit_uncertain(trace_id: str, index: dict[str, str]) -> bool:
    """Worth a closer look before confirming (Review's "Uncertain" filter): the combined guess on the card is
    uncertain or not in the species list, there is a second species to check, the model and LM Studio disagree, or
    someone marked it Wrong bird?."""
    d = recognizer.decide_visit(trace_id)[0]
    if d["source"] == "lens":       # no name to check: Confirm all may save it as Unknown bird, count only
        return db.one("SELECT 1 FROM visits WHERE trace_id=? AND flagged IS NOT NULL", trace_id) is not None
    return (d["source"] == "uncertain" or bool(d["also"] or d["maybe"]) or (d["species"] or "").strip().lower() not in index
            or visit_disagrees(trace_id, index)
            or db.one("SELECT 1 FROM visits WHERE trace_id=? AND flagged IS NOT NULL", trace_id) is not None)


def visit_json(v, index: dict[str, str]) -> dict[str, Any]:
    frames = [dict(f) for f in db.q("""SELECT f.*, d.source det_source, d.label det_label, d.score det_score,
                                              d.x1, d.y1, d.x2, d.y2, e.frame_id IS NOT NULL embedded FROM frames f
                                       LEFT JOIN detections d ON d.frame_id=f.id
                                       LEFT JOIN embeddings e ON e.frame_id=f.id
                                       WHERE f.trace_id=? AND f.rejected=0 ORDER BY f.kind DESC, f.t""",
                                    v["trace_id"])]
    for f in frames:    # the detector has looked at it, box or not: when it was embedded, or (quiet) when it was collected
        f["scanned"] = embed_worker.detector is not None and bool(f.pop("embedded") or v["quiet"])
    active = {f["id"] for f in frames}
    sugg = [dict(s) for s in db.q("SELECT * FROM suggestions WHERE trace_id=? ORDER BY id", v["trace_id"])
            if s["frame_id"] is None or s["frame_id"] in active]
    for s in sugg:
        s["species"] = canonical(s["species"], index)
        s.pop("raw", None)
    label = db.one("SELECT * FROM labels WHERE trace_id=?", v["trace_id"])
    cons = consensus([s for s in sugg if s["source"] in ("vlm", "motion")])
    others = {s["source"]: s for s in sugg if s["source"] in ("bioclip", "model")}   # the latest of each
    if cons:
        cons["species"] = canonical(cons["species"], index)
        cons["known"] = cons["species"].lower() in index
    model_sugg = others.get("model")
    check = db.one("""SELECT c.*, m.id model FROM label_checks c JOIN models m ON m.id=c.model_id AND m.active=1
                      WHERE c.trace_id=?""", v["trace_id"])
    # The clip's name follows the best "detection": your label > recognised result > LM Studio's suggestion (which is
    # only a guess about a blur when the lens was covered: "unidentified" then).
    named = (label["species"] if label else None) or \
        (v["rec_species"] if v["rec_species"] not in (None, "Uncertain") else None) or \
        (None if v["lens"] else (cons or {}).get("species"))
    clip_name = clip_basename(v, named) + ".mp4" if v["clip"] else None
    # The serial number stays in the database: pages get the feeder's name (feeders.py), if there are several.
    visit = {k: x for k, x in dict(v).items() if k not in ("serial", "camera")}
    return {**visit, "feeder": feeders.of_visit(db, v["serial"]), "check": dict(check) if check else None, "clip_name": clip_name,
            "clip_href": f"/clips/{v['pid']}/{clip_name}" if clip_name else None,
            "frames": frames, "suggestions": [s for s in sugg if s["source"] in ("vlm", "motion")],
            "consensus": cons, "bioclip": others.get("bioclip"), "model": others.get("model"),
            "disagree": disagreement(model_sugg, cons),
            "label": ({**dict(label), "frame_ids": json.loads(label["frame_ids"]),
                       "frame_species": json.loads(label["frame_species"] or "{}"),
                       "also": json.loads(label["also"] or "[]"),
                       "also_seen": json.loads(label["also_seen"] or "[]")} if label else None)}


def feeder_filter(feeder: int | None) -> tuple[str, list[Any]]:
    """SQL (and its arguments) for the visits of one feeder, by its id; nothing for all of them."""
    return ("", []) if feeder is None else (" AND v.serial=(SELECT serial FROM feeders WHERE id=?)", [feeder])


def feeder_serial(feeder: int | None) -> str | None:
    """The serial number of the feeder with this id (None: all of them), or a 404."""
    try:
        return feeders.serial_of(db, feeder)
    except KeyError:
        raise HTTPException(404, "no such feeder")


def feeder_counts(rows) -> list[dict[str, Any]]:
    """Every feeder with its number of visits in `rows`; an empty list with a single feeder."""
    n: dict[str, int] = {}
    for r in rows:
        n[r["serial"]] = n.get(r["serial"], 0) + 1
    return [{"id": f["id"], "name": f["name"], "visits": n.get(f["serial"], 0)} for f in feeders.several(db)]


def review_json(v, index: dict[str, str]) -> dict[str, Any]:
    """visit_json plus "best": the combined guess Home Assistant would get now (model and LM Studio together,
    see recognition.decide), worked out live for an unlabelled visit. When that is Uncertain, its likelier half.
    "glimpse": it would be Empty, but a second look at the clip found something (secondlook.py).
    And "seen", when the frames show a second species: which one each frame shows, and the species besides best."""
    out = visit_json(v, index)
    best = seen = None
    glimpse = False
    if not out["label"]:
        d = recognizer.decide_visit(v["trace_id"])[0]
        if v["lens"] and d["source"] in ("lens", "uncertain"):      # the names are guesses about a blur: leave them out
            out.update(nameless=True, suggestions=[], consensus=None, model=None, bioclip=None, disagree=False)
        name = canonical(d["guess"] if d["source"] == "uncertain" else d["species"], index)
        if name:
            best = {"species": name, "source": d["source"], "confidence": d["confidence"]}
        glimpse = d["source"] == "uncertain" and not v["lens"] and \
            birds.brief_animal(birds.evidence(db, v["trace_id"], recognizer.canonical)) is not None
        others = [s for s in [*d["also"], *d["maybe"]] if s.lower() in index and s != name]
        if best and others:
            seen = birds.split(birds.evidence(db, v["trace_id"], recognizer.canonical), [name, *others], name)
    return {**out, "best": best, "seen": seen, "glimpse": glimpse}


# ---- pages ----------------------------------------------------------------------
def _page(request: Request, template: str, page: str):
    return templates.TemplateResponse(request, template, {"version": version_label, "page": page,
                                      "removals": db.one("SELECT COUNT(*) n FROM visits WHERE removal IS NOT NULL")["n"]})


@app.get("/healthz")
def healthz(deep: bool = False):
    """200 when the app is up. With ?deep=1, also runs OWL-ViT and BioCLIP 2 on a built-in frame (cached for a
    minute) and answers 503 if either fails, so a deploy script can roll back a broken image. No login: it shows
    only the version and which checks passed."""
    body: dict[str, Any] = {"ok": True, "version": version_label}
    if not deep:
        return body
    body.update(health.check())
    return JSONResponse(body, status_code=200 if body["ok"] else 503)


@app.get("/", response_class=HTMLResponse)
def page_home(request: Request, visit: str | None = None):
    """The kids' page: today's bird clips. Old review links (/?visit=...) go to Settings."""
    if visit:
        return RedirectResponse(f"{base_path(request)}/admin?visit={quote(visit)}", status_code=303)
    return templates.TemplateResponse(request, "home.html", {"version": version_label, "page": "home"})


@app.get("/gallery")
def old_gallery(request: Request):
    """Home Assistant's "Recently seen" photos link here: show that bird on the kids' page."""
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"{base_path(request)}/{query}", status_code=303)


@app.get("/admin", response_class=HTMLResponse)
def page_review(request: Request):
    return _page(request, "review.html", "review")


@app.get("/admin/dataset", response_class=HTMLResponse)
def page_dataset(request: Request):
    return _page(request, "dataset.html", "dataset")


@app.get("/admin/model", response_class=HTMLResponse)
def page_model(request: Request):
    return _page(request, "model.html", "model")


@app.get("/admin/gallery", response_class=HTMLResponse)
def page_gallery(request: Request):
    return _page(request, "gallery.html", "gallery")


@app.get("/admin/settings", response_class=HTMLResponse)
def page_settings(request: Request):
    return _page(request, "settings.html", "settings")


@app.get("/api/settings")
def api_settings():
    return {"prefs": prefs.describe()}


@app.put("/api/settings")
def api_settings_save(changes: dict[str, Any]):
    try:
        prefs.save(changes)
    except ValueError as err:
        raise HTTPException(400, str(err))
    return {"prefs": prefs.describe()}


def feeder_settings() -> dict[str, Any]:
    return {"feeders": [{k: f[k] for k in ("id", "name", "bridge_name", "own_name")} for f in feeders.several(db)]}


@app.get("/api/feeders")
def api_feeders():
    """The feeders and their names, for the filters and the Settings page. Empty with a single feeder."""
    return feeder_settings()


class FeederIn(BaseModel):
    name: str = ""   # empty: back to the camera bridge's name


@app.put("/api/feeders/{feeder_id}")
def api_feeder_rename(feeder_id: int, body: FeederIn):
    if len(" ".join(body.name.split())) > feeders.MAX_NAME:
        raise HTTPException(400, f"a feeder's name can be at most {feeders.MAX_NAME} characters")
    if not feeders.rename(db, feeder_id, body.name):
        raise HTTPException(404, "no such feeder")
    if settings.ha_publish:
        try:
            recognizer.publish_current()
        except Exception as err:  # never fail the rename because of MQTT
            LOG.warning("HA refresh after a feeder rename failed: %s", err)
    return feeder_settings()


@app.get("/admin/patterns", response_class=HTMLResponse)
def page_patterns(request: Request):
    return _page(request, "patterns.html", "patterns")


@app.get("/admin/status", response_class=HTMLResponse)
def page_status(request: Request):
    return _page(request, "status.html", "status")


def _to_admin(page: str):
    def go(request: Request):
        return RedirectResponse(f"{base_path(request)}/admin/{page}", status_code=303)
    return go


for _old in ("dataset", "model", "status"):
    app.add_api_route(f"/{_old}", _to_admin(_old), methods=["GET"], include_in_schema=False)


def safe_next(target: str) -> str:
    """Where to go after logging in: a path on this site only. "//host" and "/\\host" (browsers read a backslash
    as a slash) would leave the site, so anything with a backslash, a control character or a second leading slash
    goes to /admin instead."""
    if (target.startswith("/") and not target.startswith("//") and "\\" not in target
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in target)):
        return target
    return "/admin"


login_limit = RateLimit(10, 300)   # wrong passwords per client address in 5 minutes
flag_limit = RateLimit(30, 3600)   # "Wrong bird?" flags per client address in an hour


@app.get("/login", response_class=HTMLResponse)
def page_login(request: Request, next: str = "/admin"):
    return templates.TemplateResponse(request, "login.html", {"version": version_label, "page": "login",
                                                              "next": next, "error": None,
                                                              "configured": bool(auth.password)})


@app.post("/login", response_class=HTMLResponse)
def do_login(request: Request, password: str = Form(""), next: str = Form("/admin")):
    target = safe_next(next)
    client = (request.scope.get("client") or ("",))[0]
    if login_limit.blocked(client):
        return templates.TemplateResponse(request, "login.html", {"version": version_label, "page": "login",
                                                                  "next": target, "error": "Too many tries. Wait a few minutes.",
                                                                  "configured": bool(auth.password)}, status_code=429)
    if auth.check_password(password):
        login_limit.clear(client)
        r = RedirectResponse(base_path(request) + target, status_code=303)
        # Secure when the browser came over HTTPS (directly or through a proxy). Plain HTTP logins still work on a LAN.
        https = "https" in (request.scope["scheme"], request.headers.get("x-forwarded-proto"))
        r.set_cookie(COOKIE, auth.make_cookie(), max_age=MAX_AGE, httponly=True, samesite="lax", secure=https,
                     path=base_path(request) or "/")
        return r
    login_limit.hit(client)
    return templates.TemplateResponse(request, "login.html", {"version": version_label, "page": "login",
                                                              "next": target, "error": "That isn't the password.",
                                                              "configured": bool(auth.password)}, status_code=401)


@app.get("/logout")
def logout_link(request: Request):
    """Old links and bookmarks: back to the home page, still logged in. Only the button (a POST from our own pages)
    logs out, so a link or picture on another site can't."""
    return RedirectResponse(f"{base_path(request)}/", status_code=303)


@app.post("/logout")
def logout(request: Request):
    base = base_path(request)
    r = RedirectResponse(f"{base}/", status_code=303)
    # The old name only if it is this station's login: another one on this computer may be using it.
    for name in {COOKIE, OLD_COOKIE} if auth.valid(request.cookies.get(OLD_COOKIE)) else {COOKIE}:
        auth.end(request.cookies.get(name))     # ended here too, so a copy of the cookie is no use
        r.delete_cookie(name)
        if base:
            r.delete_cookie(name, path=base)
    return r


@app.get("/api/public/day")
def api_public_day(day: str | None = None, species: str | None = None):
    """The kids' page: a day's public visits (PUBLIC_VISIT), newest first."""
    if known_species(species):
        return public_cache.get(("day", day, species), lambda: public_day(day, species))
    # A name that isn't on the list matches no visit: one kept answer serves them all.
    return {**public_cache.get(("day", day, "\0"), lambda: public_day(day, species)), "species": species}


def public_day(day: str | None, species: str | None) -> dict[str, Any]:
    from datetime import date, datetime, timedelta
    from .recognition import day_colours
    try:
        d = date.fromisoformat(day) if day else datetime.now().date()
    except ValueError:
        raise HTTPException(400, "day must be YYYY-MM-DD")
    start = datetime(d.year, d.month, d.day).astimezone().timestamp()
    end = (datetime(d.year, d.month, d.day) + timedelta(days=1)).astimezone().timestamp()
    rows = db.q(f"""SELECT v.*, COALESCE(l.species, v.rec_species) shown, {ALSO} also FROM visits v
                    LEFT JOIN labels l USING(trace_id)
                    WHERE v.ts >= ? AND v.ts < ? AND {public_where()}
                    ORDER BY v.ts""", start, end)
    also = {r["trace_id"]: [s for s in json.loads(r["also"] or "[]") if s != r["shown"]] for r in rows}
    colours = day_colours([s for r in rows for s in [r["shown"], *also[r["trace_id"]]]])
    by_feeder = feeder_counts(rows)
    feeder_ids = {f["serial"]: f["id"] for f in feeders.several(db)}
    out, counts = [], {}
    for r in rows:
        name = "Mystery bird" if r["shown"] in ("Uncertain", "Unknown bird") else r["shown"]
        for s in [name, *also[r["trace_id"]]]:   # a mixed visit counts for each species in it
            counts[s] = counts.get(s, 0) + 1
        if species and species != name and species not in also[r["trace_id"]]:
            continue
        tile = species or name   # filtered by its second species: show and picture that one
        posters = {}
        for s in [name, *also[r["trace_id"]]]:   # each species' own frame, for the chip it is found by
            f = recognizer.best_frame(r["trace_id"], s if s != "Mystery bird" else None)
            posters[s] = f"/api/public/picture/{f['id']}" if f else None
        clip = clip_basename(r, None if name == "Mystery bird" else name) + ".mp4" if r["clip"] else None
        out.append({"id": r["pid"], "ts": r["ts"], "species": tile, "feeder": feeder_ids.get(r["serial"]),
                    "also": [s for s in [name, *also[r["trace_id"]]] if s != tile],
                    "lens": bool(r["lens"] and r["rec_source"] == "lens"), "dot": colours.get(r["shown"] if tile == name else tile, ""),
                    "clip": clip and f"/clips/{r['pid']}/{clip}", "poster": posters.get(tile), "posters": posters})
    out.reverse()   # newest first
    return {"day": d.isoformat(), "today": d == datetime.now().date(), "species": species,
            "weather": patterns.current(db) if d == datetime.now().date() else None,
            "counts": dict(sorted(counts.items(), key=lambda kv: -kv[1])), "feeders": by_feeder,
            "visits": out, "about": about_links(counts),
            "dots": {("Mystery bird" if s in ("Uncertain", "Unknown bird") else s): c for s, c in colours.items()}}


@app.get("/collection", response_class=HTMLResponse)
def page_collection(request: Request):
    """The kids' collection book: every bird found this year, and the ones still to find."""
    return templates.TemplateResponse(request, "collection.html", {"version": version_label, "page": "collection",
                                                                   "admin": logged_in(request)})


def portrait_url(trace_id: str, species: str, pick: int | None = None) -> str:
    """The collection book's picture of `species` from a visit, under the visit's public id; `pick` (the chosen
    frame) changes the address, so a browser that cached the old picture fetches the new one."""
    pid = db.one("SELECT pid FROM visits WHERE trace_id=?", trace_id)["pid"]
    return f"/api/public/portrait/{pid}?species={quote(species)}" + (f"&pick={pick}" if pick else "")


@app.get("/api/public/collection")
def api_public_collection(year: int | None = None, feeder: int | None = None):
    """Bird species with a public visit in `year` (default this year): first seen, visits, the visit with the
    best portrait. Plus the active birds on the species list not found yet. `feeder` keeps one feeder's visits."""
    return public_cache.get(("collection", year, feeder), lambda: public_collection(year, feeder))


def public_collection(year: int | None, feeder: int | None) -> dict[str, Any]:
    from datetime import datetime
    year = year or datetime.now().year
    if not 2000 <= year <= 2100:
        raise HTTPException(400, "bad year")
    feeder_serial(feeder)      # 404 for one that doesn't exist
    found, to_find = collect_species(year, feeder)
    first_ts = db.one("SELECT MIN(ts) t FROM visits")["t"]
    return {"year": year, "first_year": datetime.fromtimestamp(first_ts).year if first_ts else year,
            "feeders": [{"id": f["id"], "name": f["name"]} for f in feeders.several(db)],
            "found": [{"species": b["species"], "first": b["first"], "visits": b["visits"], "chosen": b["pick"] is not None,
                       "portrait": portrait_url(b["trace"], b["species"], b["pick"])} for b in found],
            "to_find": to_find}


def collection_pages(since: float, without: set[str]) -> list[dict[str, Any]]:
    """The whole collection book for the viewing portal (portal.py): a page per year, and per feeder when there are
    several. Only visits after `since`, and none of `without` (trace ids)."""
    from datetime import datetime
    first = db.one(f"""SELECT MIN(v.ts) t FROM visits v LEFT JOIN labels l USING(trace_id)
                       WHERE v.ts >= ? AND {public_where()}""", since)["t"]
    now = datetime.now().year
    pages = []
    for year in range(max(now - 9, datetime.fromtimestamp(first).year if first else now), now + 1):
        for f in [None, *feeders.several(db)]:
            found, to_find = collect_species(year, f and f["id"], since, without)
            pages.append({"year": year, "feeder": f and f["name"], "found": found, "to_find": to_find})
    return pages


def collect_species(year: int, feeder: int | None, since: float = 0,
                    without: set[str] | frozenset[str] = frozenset()) -> tuple[list[dict[str, Any]], list[str]]:
    """The bird species found in `year`, in the order first seen, and the names still to find. `trace` is the visit
    with the best portrait, `pick` the frame when a person chose it."""
    from datetime import datetime
    start, end = datetime(year, 1, 1).astimezone().timestamp(), datetime(year + 1, 1, 1).astimezone().timestamp()
    only, only_args = feeder_filter(feeder)
    birds = {r["name"]: r for r in db.q("SELECT name, scientific, active FROM species WHERE kind='bird'")
             if r["name"] != "Unknown bird"}
    rows = db.q(f"""SELECT v.trace_id, v.ts, v.rec_conf, COALESCE(l.species, v.rec_species) shown, l.species labelled,
                           {ALSO} also FROM visits v LEFT JOIN labels l USING(trace_id)
                    WHERE v.ts >= ? AND v.ts < ? AND {public_where()}{only} ORDER BY v.ts""", max(start, since), end, *only_args)
    found: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["trace_id"] in without:
            continue
        for sp in [r["shown"], *[s for s in json.loads(r["also"] or "[]") if s != r["shown"]]]:
            if sp not in birds:
                continue
            # The portrait: a visit that is mainly this bird (an Also seen one may not show it best); then one you
            # labelled; then the surest; then the latest.
            rank = (sp == r["shown"], r["labelled"] is not None, r["rec_conf"] or 0, r["ts"])
            it = found.setdefault(sp, {"species": sp, "first": r["ts"], "visits": 0, "rank": None, "pick": None})
            it["visits"] += 1
            it.setdefault("traces", set()).add(r["trace_id"])
            if it["rank"] is None or rank > it["rank"]:
                it.update(rank=rank, trace=r["trace_id"])
    for sp, it in found.items():   # a picture a person chose wins, when its visit counts for this year
        chosen = recognizer.chosen_frame(sp)
        if chosen and chosen["trace_id"] in it["traces"]:
            it.update(trace=chosen["trace_id"], pick=chosen["id"])
    return (sorted(({k: v for k, v in it.items() if k not in ("rank", "traces")} for it in found.values()),
                   key=lambda x: x["first"]),
            sorted(n for n, r in birds.items() if r["active"] and n not in found))


@app.get("/api/public/species")
def api_public_species():
    """The species list for the kids' "Wrong bird?" picker: names and the season only. No visit counts, notes or
    labels, since the page needs no login."""
    from datetime import datetime
    from .species import SEASON_WORDS, season_level
    month = datetime.now().month
    out = []
    for r in db.q("SELECT name, scientific, kind FROM species ORDER BY kind DESC, name"):
        if is_private(r["name"]):
            continue
        lvl = season_level(r["name"], month)
        out.append({"name": r["name"], "scientific": r["scientific"] or "", "kind": r["kind"], "season": lvl,
                    "season_text": SEASON_WORDS.get(lvl) if lvl is not None else None})
    return out


class FlagIn(BaseModel):
    note: str = Field("", max_length=2000)      # kept to 80 characters below; a species name fits many times


@app.post("/api/public/flag/{key}")
def api_public_flag(request: Request, key: str, body: FlagIn):
    """"Wrong bird?" from the home page: the visit goes into Review's Flagged queue until someone labels it.
    Only visits the home page shows; the note is plain text, kept short."""
    v = visit_by_key(key)
    if not v or not public_visit(v["trace_id"]):
        raise HTTPException(404, "not found")
    trace_id = v["trace_id"]
    client = (request.scope.get("client") or ("",))[0]
    if flag_limit.blocked(client):
        raise HTTPException(429, "too many flags, try again later")
    flag_limit.hit(client)
    note = " ".join(body.note.split())[:80]
    db.set_visit(trace_id, flagged=time.time(), flag_note=note or None)
    return {"ok": True}


@app.get("/api/public/species-card")
def api_public_species_card(species: str, feeder: int | None = None):
    """The trading card for a species on the home page: its stats from public visits only (the same visits the
    home page shows), its best portrait, and where to read about it. `feeder` counts one feeder's visits only."""
    if not db.one("SELECT 1 FROM species WHERE name=?", species):
        raise HTTPException(404, "not found")
    return public_cache.get(("card", species, feeder), lambda: public_species_card(species, feeder))


def portal_cards(since: float, without: set[str]) -> list[dict[str, Any]]:
    """The card of every species the viewing portal may show, for all feeders together and for each. Only visits after
    `since`, and none of `without` (trace ids)."""
    names = {s for r in db.q(f"""SELECT COALESCE(l.species, v.rec_species) shown, {ALSO} also FROM visits v
                                 LEFT JOIN labels l USING(trace_id) WHERE v.ts >= ? AND {public_where()}
                                 GROUP BY shown, also""", since)
             for s in [r["shown"], *json.loads(r["also"] or "[]")]}
    out = []
    for species in sorted(names):
        for f in [None, *feeders.several(db)]:
            try:
                card = public_species_card(species, f and f["id"], since, without)
            except HTTPException:       # no card for a mystery bird
                break
            if card["all_time"]:
                out.append(card | {"feeder": f and f["name"]})
    return out


def public_species_card(species: str, feeder: int | None, since: float = 0,
                        without: set[str] | frozenset[str] = frozenset()) -> dict[str, Any]:
    from collections import Counter
    from datetime import datetime, timedelta
    sp = db.one("SELECT name, scientific, kind, note FROM species WHERE name=?", species)
    if not sp or sp["name"] in ("Empty", "Uncertain", "Unknown bird", "Other animal") or is_private(sp["name"]):
        raise HTTPException(404, "not found")
    feeder_serial(feeder)      # 404 for one that doesn't exist
    only, only_args = feeder_filter(feeder)
    rows = db.q(f"""SELECT v.trace_id, v.ts, v.rec_conf, COALESCE(l.species, v.rec_species) shown, l.species labelled,
                           l.count, {ALSO} also FROM visits v LEFT JOIN labels l USING(trace_id)
                    WHERE v.ts >= ? AND {public_where()}{only} ORDER BY v.ts""", since, *only_args)
    rows = [r for r in rows if r["trace_id"] not in without]
    mine = [r for r in rows if r["shown"] == species or species in json.loads(r["also"] or "[]")]
    now = datetime.now()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    this_year = [r for r in mine if r["ts"] >= year_start]
    days = {datetime.fromtimestamp(r["ts"]).date() for r in mine}
    streak, d = 0, midnight.date()
    if d not in days:            # no visit yet today: a streak up to yesterday still counts
        d -= timedelta(days=1)
    while d in days:
        streak, d = streak + 1, d - timedelta(days=1)
    hours = Counter(datetime.fromtimestamp(r["ts"]).hour for r in mine if r["ts"] >= now.timestamp() - 90 * 86400)
    most = max([r["count"] or 1 for r in mine if r["shown"] == species] or [0])
    vlm = db.one(f"""SELECT MAX(s.count) n FROM suggestions s JOIN visits v USING(trace_id) LEFT JOIN labels l USING(trace_id)
                     WHERE {public_where()} AND s.source='vlm' AND s.bird_present=1 AND LOWER(s.species)=LOWER(?)
                       AND l.count IS NULL{only}""", species, *only_args)
    most = max(most, min(vlm["n"] or 0, 20))
    totals = Counter()
    for r in rows:
        if r["ts"] >= year_start:
            for s in {r["shown"], *json.loads(r["also"] or "[]")}:
                totals[s] += 1
    birds = {n["name"] for n in db.q("SELECT name FROM species WHERE kind=?", sp["kind"])}
    ranked = [s for s, _ in totals.most_common() if s in birds]
    best = max(mine, key=lambda r: (r["shown"] == species, r["labelled"] is not None, r["rec_conf"] or 0, r["ts"]),
               default=None)
    chosen = recognizer.chosen_frame(species)
    if chosen and any(r["trace_id"] == chosen["trace_id"] for r in mine):   # the picture a person chose
        portrait = portrait_url(chosen["trace_id"], species, chosen["id"])
    else:
        portrait = portrait_url(best["trace_id"], species) if best else None
    stat = lambda rs: len(rs)   # noqa: E731
    from .facts import FACTS
    return {"species": species, "scientific": sp["scientific"] or "", "kind": sp["kind"], "note": sp["note"] or "",
            "facts": FACTS.get(species, []),
            "portrait": portrait,
            "about": about_links([species]).get(species, {}),
            "today": stat([r for r in mine if r["ts"] >= midnight.timestamp()]),
            "week": stat([r for r in mine if r["ts"] >= now.timestamp() - 7 * 86400]),
            "year": stat(this_year), "all_time": stat(mine),
            "first_seen": mine[0]["ts"] if mine else None, "last_seen": mine[-1]["ts"] if mine else None,
            "days_this_year": len({datetime.fromtimestamp(r["ts"]).date() for r in this_year}),
            "streak": streak, "busiest_hour": hours.most_common(1)[0][0] if hours else None,
            "most_at_once": most or None,
            "rank": ranked.index(species) + 1 if species in ranked else None, "ranked": len(ranked)}


@lru_cache(maxsize=128)   # ~60 kB each
def _portrait(trace_id: str, species: str) -> bytes | None:
    return recognizer.portrait(trace_id, species)


@app.get("/api/public/picture/{frame_id}")
def api_public_picture(frame_id: int):
    """A kept frame of a public visit (its small copy, when there is one), by the frame's number: the address holds
    nothing of the camera's. /img/ has the folder, named after the trace id, in it."""
    f = db.one("SELECT trace_id, path, thumb FROM frames WHERE id=? AND rejected=0", frame_id)
    if not f or not public_visit(f["trace_id"]):
        raise HTTPException(404, "not found")
    root = settings.image_dir.resolve()
    file = (root / (f["thumb"] or f["path"])).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(file)


@app.get("/api/public/portrait/{key}")
def api_public_portrait(request: Request, key: str, species: str = "", pick: int = 0):
    """A square crop of the bird from a public visit's best frame (the collection book's pictures). `pick` only
    keeps browsers from showing a cached picture after a person chooses another one."""
    v = visit_by_key(key)
    if not v or not public_visit(v["trace_id"]):
        raise HTTPException(404, "not found")
    trace_id = v["trace_id"]
    if species and not db.one("SELECT 1 FROM species WHERE name=?", species):
        raise HTTPException(404, "not found")     # a made-up name would only fill the cache with new crops
    try:
        jpeg = _portrait(trace_id, species)
    except (OSError, ValueError):
        jpeg = None
    if not jpeg:
        raise HTTPException(404, "no picture")
    # Behind the login, only the browser that asked keeps it: a proxy must not hand it to others.
    keep = "private" if settings.public_footage == "login" or private_cache(request) else "public"
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": f"{keep}, max-age=86400"})


class PortraitIn(BaseModel):
    species: str
    frame_id: int | None = None   # None: back to the automatic picture


def portal_choices(sent: set[str]) -> list[dict[str, Any]]:
    """The frames a viewer of the portal can choose as a species' picture: those of its newest visits there."""
    species = {s for r in db.q(f"""SELECT v.trace_id, COALESCE(l.species, v.rec_species) shown, {ALSO} also FROM visits v
                                   LEFT JOIN labels l USING(trace_id) WHERE {public_where()}""") if r["trace_id"] in sent
               for s in [r["shown"], *json.loads(r["also"] or "[]")]}
    known = {r["name"] for r in db.q("SELECT name FROM species")} - {"Uncertain", "Unknown bird"}
    return [{"species": s, "trace": v["trace_id"], "frame": f["id"], "t": f["t"], "score": f["score"],
             "path": f["thumb"] or f["path"]}
            for s in sorted(species & known) for v, f in portrait_frames(s) if v["trace_id"] in sent]


def portrait_frames(species: str, year: int | None = None) -> list[Any]:
    """Frames that may be `species`' picture: kept frames of public visits it is in (in `year`, if given), never
    a frame a person marked as another species. Newest visits first, best frames first within a visit."""
    from datetime import datetime
    args: list[Any] = [species, species]
    when = ""
    if year:
        when = " AND v.ts >= ? AND v.ts < ?"
        args += [datetime(year, 1, 1).astimezone().timestamp(), datetime(year + 1, 1, 1).astimezone().timestamp()]
    visits = db.q(f"""SELECT v.trace_id, v.ts FROM visits v LEFT JOIN labels l USING(trace_id)
                      WHERE {public_where()} AND (COALESCE(l.species, v.rec_species) = ?
                        OR EXISTS (SELECT 1 FROM json_each(COALESCE({ALSO}, '[]')) WHERE value = ?)){when}
                      ORDER BY v.ts DESC LIMIT 60""", *args)
    out = []
    for v in visits:
        _, others = recognizer.species_frames(v["trace_id"], species)
        for f in db.q("""SELECT * FROM frames WHERE trace_id=? AND rejected=0
                         ORDER BY (kind='clip') DESC, score DESC, t""", v["trace_id"]):
            if f["id"] not in others:
                out.append((v, f))
    return out


def portrait_frame_ok(species: str, frame_id: int) -> bool:
    """Can this frame be `species`' picture? A kept frame of a public visit the species is in, not one a person
    marked as another species."""
    f = db.one(f"""SELECT f.trace_id FROM frames f JOIN visits v USING(trace_id) LEFT JOIN labels l USING(trace_id)
                   WHERE f.id=? AND f.rejected=0 AND {public_where()} AND (COALESCE(l.species, v.rec_species) = ?
                     OR EXISTS (SELECT 1 FROM json_each(COALESCE({ALSO}, '[]')) WHERE value = ?))""",
               frame_id, species, species)
    return bool(f) and frame_id not in recognizer.species_frames(f["trace_id"], species)[1]


@app.get("/api/species-portrait")
def api_species_portrait(species: str, year: int | None = None):
    """For the collection book's 🖼: the frames a person can choose as the species' picture (up to 300)."""
    if not db.one("SELECT 1 FROM species WHERE name=?", species):
        raise HTTPException(404, "unknown species")
    chosen = recognizer.chosen_frame(species)
    frames = [{"id": f["id"], "trace_id": v["trace_id"], "ts": v["ts"], "thumb": f"/img/{f['thumb'] or f['path']}"}
              for v, f in portrait_frames(species, year)[:300]]
    return {"species": species, "chosen": chosen["id"] if chosen else None, "frames": frames}


@app.post("/api/species-portrait")
def api_set_species_portrait(body: PortraitIn):
    """Choose the frame shown as a species' picture (collection book, species card), or go back to automatic.
    Only a frame of a public visit the species is in."""
    if not db.one("SELECT 1 FROM species WHERE name=?", body.species):
        raise HTTPException(404, "unknown species")
    if not set_portrait(body.species, body.frame_id):
        raise HTTPException(400, "that frame isn't a picture of this bird")
    return {"ok": True, "chosen": body.frame_id}


def set_portrait(species: str, frame_id: int | None) -> bool:
    """False: that frame can't be this species' picture."""
    if frame_id is not None and not portrait_frame_ok(species, frame_id):
        return False
    with db.tx() as c:
        c.execute("UPDATE species SET portrait_frame=? WHERE name=?", (frame_id, species))
    _portrait.cache_clear()
    return True


# ---- API ------------------------------------------------------------------------
# Cross-check of confirmed labels by the active model (out-of-fold, so it never saw the visit):
# doubtful = it disagrees, or gives the user's label under 60 %. Hidden once checked after that model.
DOUBTFUL = """l.trace_id IS NOT NULL AND v.excluded=0 AND l.train=1 AND c.trace_id IS NOT NULL
              AND (c.predicted != l.species OR c.p_label < 0.6)
              AND (l.checked IS NULL OR l.checked < m.created)"""
# Sure visits skip To review: Empty ones (triage.py) and those every signal gives the same name (autoconfirm.py).
NOT_FILED = "COALESCE(v.triage, '') NOT IN ('filed', 'auto')"
QUEUES = {
    "review": f"v.status='prelabelled' AND l.trace_id IS NULL AND v.excluded=0 AND {NOT_FILED}",
    "uncertain": f"v.rec_source='uncertain' AND l.trace_id IS NULL AND v.excluded=0 AND {NOT_FILED}",
    "check": DOUBTFUL,
    # To review, narrowed in Python to visits where the model and LM Studio disagree (see visit_disagrees).
    "disagree": f"v.status='prelabelled' AND l.trace_id IS NULL AND v.excluded=0 AND {NOT_FILED}",
    "filed": "v.triage='filed' AND l.trace_id IS NULL AND v.excluded=0",
    "auto": "v.triage='auto' AND l.trace_id IS NULL AND v.excluded=0",
    "waiting": "v.status IN ('new','frames') AND l.trace_id IS NULL AND v.excluded=0",
    "labelled": "l.trace_id IS NOT NULL AND v.excluded=0",
    "excluded": "v.excluded=1",
    # Someone on the home page said "Wrong bird?". Labelled visits too: a confirmed label can be wrong.
    "flagged": "v.flagged IS NOT NULL AND v.excluded=0",
    # Someone on the portal flagged it for removal: labelled or not, it waits here for a yes or no.
    "removal": "v.removal IS NOT NULL",
    "failed": "v.status='failed' AND v.excluded=0",
    "all": "1=1",
}
CHECK_JOIN = """LEFT JOIN models m ON m.active=1
                LEFT JOIN label_checks c ON c.model_id=m.id AND c.trace_id=v.trace_id"""


@app.get("/api/visits")
def api_visits(queue: str = "review", limit: int = 20, offset: int = 0, species: str | None = None,
               feeder: int | None = None, uncertain: bool | None = None):
    return visits_page(queue, limit, offset, species, feeder, uncertain)


class MoreIn(BaseModel):
    loaded: list[str] = Field(max_length=20000)     # the visits already on the page
    queue: str = "review"
    limit: int = 20
    feeder: int | None = None
    uncertain: bool | None = None


@app.post("/api/visits/more")
def api_visits_more(body: MoreIn):
    """The next visits of a queue: its first ones that aren't on the page yet. An offset would skip visits, because
    labelling takes them out of the queue, and repeat some when new ones arrive. A POST, since the list gets too
    long for a URL; it changes nothing. `total` counts what is left, these included."""
    return visits_page(body.queue, body.limit, feeder=body.feeder, uncertain=body.uncertain,
                       loaded=body.loaded)


def visits_page(queue: str, limit: int, offset: int = 0, species: str | None = None, feeder: int | None = None,
                uncertain: bool | None = None, loaded: list[str] | None = None) -> dict[str, Any]:
    """`uncertain`: only the visits visit_uncertain() picks (True), or only the others (False)."""
    where = QUEUES.get(queue)
    if where is None:
        raise HTTPException(400, "unknown queue")
    limit, offset = max(0, min(limit, 100)), max(0, offset)     # SQLite reads LIMIT -1 as "no limit"
    args: list[Any] = []
    if species:
        where += " AND l.species=?"
        args.append(species)
    only, only_args = feeder_filter(feeder)
    where += only
    args += only_args
    if loaded:
        where += " AND v.trace_id NOT IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(loaded))
    index = species_index()
    order = ("c.p_label ASC, v.ts DESC" if queue == "check" else "v.flagged DESC" if queue == "flagged"
             else "v.removal DESC" if queue == "removal" else "v.ts DESC" if queue == "disagree"
             else "(v.removal IS NOT NULL) DESC, (v.rec_source='uncertain') DESC, v.ts DESC")
    if queue == "disagree" or uncertain is not None:   # worked out in Python: filter, then page
        ids = [r["trace_id"] for r in db.q(f"""SELECT v.trace_id FROM visits v LEFT JOIN labels l USING(trace_id)
                                               {CHECK_JOIN} WHERE {where} ORDER BY {order}""", *args)
               if (queue != "disagree" or visit_disagrees(r["trace_id"], index))
               and (uncertain is None or visit_uncertain(r["trace_id"], index) == uncertain)]
        page = ids[offset:offset + limit]
        rows = [db.one("SELECT * FROM visits WHERE trace_id=?", t) for t in page]
        return {"total": len(ids), "visits": [review_json(v, index) for v in rows if v]}
    total = db.one(f"SELECT COUNT(*) n FROM visits v LEFT JOIN labels l USING(trace_id) {CHECK_JOIN} WHERE {where}",
                   *args)["n"]
    rows = db.q(f"""SELECT v.* FROM visits v LEFT JOIN labels l USING(trace_id) {CHECK_JOIN} WHERE {where}
                    ORDER BY {order} LIMIT ? OFFSET ?""", *args, limit, offset)
    return {"total": total, "visits": [review_json(v, index) for v in rows]}


@app.get("/api/visits/{trace_id}")
def api_visit(trace_id: str):
    v = db.one("SELECT * FROM visits WHERE trace_id=?", trace_id)
    if not v:
        raise HTTPException(404)
    return review_json(v, species_index())


class LabelIn(BaseModel):
    species: str
    frame_ids: list[int]
    count: int | None = None
    # Mixed visits: frames (from frame_ids) showing something other than `species`, e.g. {123: "Squirrel"}.
    frame_species: dict[int, str] = {}
    # Other species in the visit without a frame of their own (two birds in one frame). Not training data.
    also_seen: list[str] = []
    # False: count only. The species and count go into counts and eBird; the frames never train the model.
    train: bool = True


def save_label(trace_id: str, body: LabelIn, index: dict[str, str]) -> dict[str, Any]:
    """Validate and store one confirmed label. Raises HTTPException on bad input."""
    v = db.one("SELECT * FROM visits WHERE trace_id=?", trace_id)
    if not v:
        raise HTTPException(404, "visit not found")
    name = canonical(body.species, index)
    if not name or name.lower() not in index:
        raise HTTPException(400, f"'{body.species}' is not in the species list (add it on the Dataset page first)")
    if body.count is not None and not 1 <= body.count <= 99:
        raise HTTPException(400, "how many must be 1 to 99")
    valid = {r["id"] for r in db.q("SELECT id FROM frames WHERE trace_id=? AND rejected=0", trace_id)}
    frame_ids = [i for i in body.frame_ids if i in valid]
    if not frame_ids and body.train:
        raise HTTPException(400, "pick at least one frame (or tick Count only)")
    per_frame = {}
    for fid, sp in body.frame_species.items():
        if fid not in frame_ids:
            continue                      # an unticked frame isn't training data, so its species doesn't matter
        other = canonical(sp, index)
        if not other or other.lower() not in index:
            raise HTTPException(400, f"frame {fid}: '{sp}' is not in the species list")
        if other != name:
            per_frame[fid] = other
    if per_frame and len(per_frame) == len(frame_ids):
        raise HTTPException(400, f"every frame is set to another species: none shows {name}")
    seen = set()
    for sp in body.also_seen:
        other = canonical(sp, index)
        if not other or other.lower() not in index:
            raise HTTPException(400, f"also seen: '{sp}' is not in the species list")
        if other not in (name, "Empty"):
            seen.add(other)
    cons = visit_json(v, index)["consensus"]
    source = "confirmed" if cons and cons["species"] == name else "corrected"
    old = db.one("SELECT species FROM labels WHERE trace_id=?", trace_id)
    db.set_label(trace_id, name, frame_ids, body.count, source, per_frame, sorted(seen), train=body.train)
    db.set_visit(trace_id, flagged=None, flag_note=None,     # a person has looked: the flag is answered
                 triage=autoconfirm.spot_result(v["triage"], old["species"] if old else v["rec_species"], name))
    also = sorted({s for s in per_frame.values() if s != "Empty"} | seen)
    # Only Person answers a removal flag: another species says what the bird is, not whether the picture may show.
    if v["removal"] is not None and any(is_private(s) for s in (name, *also)):
        db.set_visit(trace_id, removal=None, withheld=1)
    vj = visit_json(v, index)   # the clip's name follows the new label
    return {"ok": True, "species": name, "source": source, "frame_species": per_frame, "also": also, "train": body.train,
            "also_seen": sorted(seen), "clip_name": vj["clip_name"], "clip_href": vj["clip_href"]}


def ha_refresh(trace_id: str) -> None:
    if settings.ha_publish:
        try:
            recognizer.refresh(trace_id)
        except Exception as err:  # never fail a label save because of MQTT
            LOG.warning("HA refresh after label change failed: %s", err)


@app.post("/api/visits/{trace_id}/label")
def api_label(trace_id: str, body: LabelIn):
    out = save_label(trace_id, body, species_index())
    ha_refresh(trace_id)
    return out


class BatchItem(LabelIn):
    trace_id: str


@app.post("/api/labels/batch")
def api_label_batch(items: list[BatchItem]):
    """Confirm many visits at once; each item is validated on its own (one bad item doesn't stop the rest)."""
    if len(items) > 500:
        raise HTTPException(400, "at most 500 visits per batch")
    index = species_index()
    results = []
    for it in items:
        try:
            results.append({"trace_id": it.trace_id, **save_label(it.trace_id, it, index)})
            ha_refresh(it.trace_id)
        except HTTPException as err:
            results.append({"trace_id": it.trace_id, "ok": False, "error": err.detail})
    return {"saved": sum(r["ok"] for r in results), "failed": sum(not r["ok"] for r in results), "results": results}


class ExcludeIn(BaseModel):
    excluded: bool = True


@app.post("/api/visits/{trace_id}/exclude")
def api_exclude(trace_id: str, body: ExcludeIn):
    """Keep a visit (and its label) out of everything: training, counts, eBird and the review queues; reversible.
    To count a visit without training on it, label it with train=False instead."""
    v = db.one("SELECT removal FROM visits WHERE trace_id=?", trace_id)
    if not v:
        raise HTTPException(404)
    db.set_visit(trace_id, excluded=int(body.excluded))
    if body.excluded and v["removal"] is not None:       # answers the flag; restoring the visit doesn't show it again
        db.set_visit(trace_id, removal=None, withheld=1)
    return {"ok": True, "excluded": body.excluded}


class RemovalIn(BaseModel):
    remove: bool


@app.post("/api/visits/{trace_id}/removal")
def api_removal(trace_id: str, body: RemovalIn):
    """Answer a portal viewer who flagged a visit for removal. Yes: it stays off the portal and the pages without a
    login; its label, counts and training here don't change. No (also later): it shows again in both places."""
    v = db.one("SELECT removal, withheld FROM visits WHERE trace_id=?", trace_id)
    if not v:
        raise HTTPException(404)
    if v["removal"] is None and not v["withheld"]:
        raise HTTPException(409, "nobody flagged this visit for removal")
    if body.remove:
        db.set_visit(trace_id, removal=None, withheld=1)
    else:
        db.set_visit(trace_id, removal=None, removal_note=None, withheld=0)
        portal.put_back(trace_id)
    return {"ok": True, "withheld": body.remove}


@app.post("/api/visits/{trace_id}/unfile")
def api_unfile(trace_id: str):
    """A filed Empty or auto-confirmed visit goes back to To review, and stays there until a person labels it."""
    with db.tx() as c:
        n = c.execute("UPDATE visits SET triage='kept', triaged=? WHERE trace_id=? AND triage IN ('filed', 'auto')",
                      (time.time(), trace_id)).rowcount
    if not n:
        raise HTTPException(404, "visit isn't filed or auto-confirmed")
    return {"ok": True}


@app.post("/api/visits/{trace_id}/keep")
def api_keep(trace_id: str):
    """The person looked at a doubtful label and it is right: hide it from Check labels until the next model."""
    with db.tx() as c:
        n = c.execute("UPDATE labels SET checked=? WHERE trace_id=?", (time.time(), trace_id)).rowcount
    if not n:
        raise HTTPException(404, "visit has no label")
    return {"ok": True}


class GrabIn(BaseModel):
    t: float | None = None      # seconds into the clip: take the frame at exactly this moment
    step: float | None = None   # seconds from the rejected frame (e.g. -1 or +0.2): a nudge back or forward


def _visit_clip(trace_id: str) -> tuple[dict, Path]:
    v = db.one("SELECT * FROM visits WHERE trace_id=?", trace_id)
    if not v:
        raise HTTPException(404, "visit not found")
    if not v["clip"] or not (settings.image_dir / v["clip"]).exists():
        raise HTTPException(409, "this visit has no clip to take another frame from")
    return v, settings.image_dir / v["clip"]


def _cut_frame(v: dict, clip: Path, t: float, width: int | None, height: int | None,
               step_from: float | None = None) -> int:
    """Cut the clip's frame at t (clamped into the clip) and add it to the visit. Refuses a moment that already
    has a frame shown, so two cards never point at the same picture."""
    # Down to 1/100 s, rounded down: ffmpeg cuts the first frame at or after t, so the frame the player showed
    # (its own start time) stays the one cut. Never past the last frame's start, where ffmpeg finds no frame.
    t = math.floor(min(max(0.0, t), framelib.last_frame_time(clip)) * 100 + 1e-6) / 100
    shown = db.q("SELECT t FROM frames WHERE trace_id=? AND kind='clip' AND rejected=0 AND t IS NOT NULL",
                 v["trace_id"])
    if step_from is not None and abs(t - step_from) < 0.005:
        raise HTTPException(409, "that is this frame: it is already at the start or end of the clip")
    if any(abs(r["t"] - t) < 0.005 for r in shown):
        raise HTTPException(409, f"there is already a frame at {t:.2f}s")
    # f00307c = 3.07 s. Its own pattern: the frame picker's f0030 can hold anything from 2.95 to 3.04 s.
    name = f"f{int(round(t * 100)):05d}c"
    full, thumb = clip.parent / f"{name}.jpg", clip.parent / f"{name}_thumb.jpg"
    framelib.cut(clip, t, full)
    framelib.cut(clip, t, thumb, width=480)
    rel = lambda p: str(p.relative_to(settings.image_dir))  # noqa: E731
    new_id = db.add_frame(v["trace_id"], "clip", rel(full), rel(thumb), t, None, width, height)
    with db.tx() as c:      # the same moment picked again after it was rejected once: show it again
        c.execute("UPDATE frames SET rejected=0 WHERE id=?", (new_id,))
    return new_id


def _suggest(trace_id: str, frame: dict) -> dict | None:
    try:
        return prelabeler.label_frame(trace_id, frame)
    except Exception as err:  # the frame is still useful without a suggestion
        LOG.warning("Suggestion for a picked frame failed: %s", err)
        return None


@app.post("/api/frames/{frame_id}/replace")
def api_replace_frame(frame_id: int, body: GrabIn | None = None):
    """Reject a frame (e.g. blurry) and take a different moment from the same clip, then ask the model about it.
    With no body the sharpest unused moment is picked; `step` nudges from this frame's time, `t` names the moment."""
    f = db.one("SELECT * FROM frames WHERE id=? AND rejected=0", frame_id)
    if not f:
        raise HTTPException(404, "frame not found")
    v, clip = _visit_clip(f["trace_id"])
    if body and body.t is not None:
        t = body.t
    elif body and body.step is not None:
        if f["t"] is None:
            raise HTTPException(409, "this frame has no time in the clip to step from")
        t = f["t"] + body.step
    else:
        used = [r["t"] for r in db.q("SELECT t FROM frames WHERE trace_id=? AND kind='clip' AND t IS NOT NULL",
                                     v["trace_id"])]
        t = framelib.replacement_time(clip, used)
        if t is None:
            raise HTTPException(409, "no other usable frame in this clip")
    new_id = _cut_frame(v, clip, t, f["width"], f["height"], step_from=f["t"])
    with db.tx() as c:
        c.execute("UPDATE frames SET rejected=1 WHERE id=?", (frame_id,))
    label = db.one("SELECT * FROM labels WHERE trace_id=?", v["trace_id"])
    if label:
        ids = json.loads(label["frame_ids"])
        if frame_id in ids:
            ids = [new_id if i == frame_id else i for i in ids]
            fs = json.loads(label["frame_species"] or "{}")
            if str(frame_id) in fs:       # the new frame is from the same moment's neighbourhood: same species
                fs[str(new_id)] = fs.pop(str(frame_id))
            db.set_label_frames(v["trace_id"], ids, fs)
    new = db.one("SELECT * FROM frames WHERE id=?", new_id)
    LOG.info("Visit %s: frame %s rejected, replaced by t=%.1fs (frame %s)", v["trace_id"], frame_id, new["t"], new_id)
    return {"ok": True, "frame": dict(new), "suggestion": _suggest(v["trace_id"], new)}


@app.post("/api/visits/{trace_id}/frames")
def api_add_frame(trace_id: str, body: GrabIn):
    """Select this frame: add the clip's frame at `t` (where the player is paused) to the visit. It is not put in
    the label here: the card ticks it, and Confirm or Update saves it like any other ticked frame."""
    if body.t is None:
        raise HTTPException(422, "t is required")
    v, clip = _visit_clip(trace_id)
    ref = db.one("SELECT width, height FROM frames WHERE trace_id=? AND kind='clip' LIMIT 1", trace_id)
    if ref:
        w, h = ref["width"], ref["height"]
    else:
        _, w, h = framelib.probe(clip)
    new_id = _cut_frame(v, clip, body.t, w, h)
    new = db.one("SELECT * FROM frames WHERE id=?", new_id)
    LOG.info("Visit %s: frame picked by hand at t=%.1fs (frame %s)", trace_id, new["t"], new_id)
    return {"ok": True, "frame": dict(new), "suggestion": _suggest(trace_id, new)}


@app.delete("/api/visits/{trace_id}/label")
def api_unlabel(trace_id: str):
    db.delete_label(trace_id)
    with db.tx() as c:      # a person took the name off: it isn't confirmed again without one
        c.execute("UPDATE visits SET triage='kept' WHERE trace_id=? AND triage='auto'", (trace_id,))
    ha_refresh(trace_id)
    return {"ok": True}


@app.get("/api/species")
def api_species():
    rows = db.q("""SELECT s.*, COUNT(v.trace_id) visits FROM species s LEFT JOIN labels l ON l.species=s.name
                   LEFT JOIN visits v ON v.trace_id=l.trace_id AND v.excluded=0
                   GROUP BY s.name ORDER BY s.kind DESC, s.name""")
    from datetime import datetime
    from .species import FAMILY, FAMILY_NAMES, SEASON_WORDS, season_level
    month = datetime.now().month
    out = []
    for r in rows:
        lvl = season_level(r["name"], month)
        fam = FAMILY.get(r["name"])
        out.append({**dict(r), "season": lvl, "season_text": SEASON_WORDS.get(lvl) if lvl is not None else None,
                    "family": fam, "family_name": FAMILY_NAMES.get(fam) if fam else None})
    return out


class SpeciesIn(BaseModel):
    name: str = Field(max_length=80)
    scientific: str = Field("", max_length=120)
    kind: str = "bird"


@app.post("/api/species")
def api_add_species(body: SpeciesIn):
    name = body.name.strip()
    if not name or body.kind not in ("bird", "other"):
        raise HTTPException(400, "name and kind (bird/other) required")
    if name.lower() in species_index():
        raise HTTPException(409, "already in the list")
    with db.tx() as c:
        c.execute("INSERT INTO species(name, scientific, kind) VALUES (?,?,?)", (name, body.scientific.strip(), body.kind))
    return {"ok": True}


@app.get("/api/model")
def api_model():
    frames = db.one("SELECT COUNT(*) n FROM frames f JOIN visits v USING(trace_id) "
                    "WHERE f.rejected=0 AND v.status IN ('frames','prelabelled')")["n"]
    embedded = db.one("SELECT COUNT(*) n FROM embeddings e JOIN frames f ON f.id=e.frame_id WHERE f.rejected=0")["n"]
    labelled = db.q("SELECT frame_ids FROM labels JOIN visits USING(trace_id) WHERE excluded=0 AND train=1")
    lab_frames = {i for r in labelled for i in json.loads(r["frame_ids"])}
    lab_embedded = db.one(f"SELECT COUNT(*) n FROM embeddings WHERE frame_id IN ({','.join(map(str, lab_frames)) or '0'})")["n"]
    models = [{**dict(m), "classes": json.loads(m["classes"]), "metrics": json.loads(m["metrics"])}
              for m in db.q("SELECT * FROM models ORDER BY id DESC LIMIT 20")]
    vcount = {r["species"]: r["n"] for r in db.q("""SELECT species, COUNT(*) n FROM labels JOIN visits USING(trace_id)
                                                      WHERE excluded=0 AND train=1 GROUP BY species""")}
    return {"frames": frames, "embedded": embedded, "labelled_frames": len(lab_frames),
            "labelled_embedded": lab_embedded, "embed": embed_worker.stats, "trainer": trainer.status,
            "min_visits": 3, "visits_per_species": vcount, "models": models,
            "auto_train": {"enabled": settings.auto_train, "hour": settings.auto_train_hour,
                           "min_new": settings.auto_train_min_new}}


class RefetchIn(BaseModel):
    hours: float = 2


refetch_state: dict[str, Any] = {"running": False, "hours": None, "started": None, "finished": None, "result": None}


@app.post("/api/clips/refetch")
def api_clips_refetch(body: RefetchIn):
    """"Fetch clips again" (Status page): download again every clip from the last hours that Home Assistant now
    has bigger, in the background. Unlabelled visits get new frames; labelled ones keep theirs."""
    if not 0 < body.hours <= 48:
        raise HTTPException(400, "hours must be more than 0 and at most 48")
    if refetch_state["running"]:
        raise HTTPException(409, "already fetching clips")
    refetch_state.update(running=True, hours=body.hours, started=time.time(), finished=None, result=None)

    def run():
        try:
            refetch_state["result"] = collector.refetch_recent(body.hours)
        except Exception as err:   # report, don't kill the thread silently
            refetch_state["result"] = {"error": str(err)[:200]}
        finally:
            refetch_state.update(running=False, finished=time.time())
    threading.Thread(target=run, name="clip-refetch", daemon=True).start()
    return {"ok": True}


@app.get("/api/clips/refetch")
def api_clips_refetch_status():
    return refetch_state


@app.post("/api/model/train")
def api_train():
    if not trainer.start():
        raise HTTPException(409, "training is already running")
    return {"ok": True}


@app.get("/api/bakeoff")
def api_bakeoff():
    return {"status": bakeoff.status, "models": bakeoff.models(), "results": bakeoff.results(),
            "labelled_visits": db.one("SELECT COUNT(*) n FROM labels")["n"]}


class BakeoffIn(BaseModel):
    models: list[str]
    per_species: int = 6
    total: int = 40


@app.post("/api/bakeoff")
def api_bakeoff_run(body: BakeoffIn):
    if not body.models:
        raise HTTPException(400, "pick at least one model")
    if not bakeoff.start(body.models, max(1, min(body.per_species, 20)), max(1, min(body.total, 200))):
        raise HTTPException(409, "a comparison is already running")
    return {"ok": True}


@app.post("/api/models/{model_id}/activate")
def api_activate(model_id: int):
    if not db.one("SELECT 1 FROM models WHERE id=?", model_id):
        raise HTTPException(404)
    with db.tx() as c:
        c.execute("UPDATE models SET active=(id=?)", (model_id,))
    n = trainer.predict_all()
    if settings.ha_publish:
        recognizer.refresh()
    return {"ok": True, "predicted": n}


@app.delete("/api/models/{model_id}")
def api_delete_model(model_id: int):
    """Delete an old model: its database row and its .joblib file. The active model is protected;
    activate another one first. Past suggestions that named it keep their text (history)."""
    row = db.one("SELECT * FROM models WHERE id=?", model_id)
    if not row:
        raise HTTPException(404)
    if row["active"]:
        raise HTTPException(409, "That model is in use. Switch to another model first.")
    with db.tx() as c:
        c.execute("DELETE FROM label_checks WHERE model_id=?", (model_id,))
        c.execute("DELETE FROM models WHERE id=?", (model_id,))
    try:
        Path(row["path"]).unlink(missing_ok=True)
    except OSError:
        pass
    return {"ok": True}


@app.get("/img/{path:path}")
def get_image(request: Request, path: str):
    """A picture under the image folder. Without a login: only a kept frame of a public visit."""
    if not logged_in(request):
        f = db.one("SELECT trace_id FROM frames WHERE (path=? OR thumb=?) AND rejected=0", path, path)
        if not f or not public_visit(f["trace_id"]):
            raise HTTPException(404)
    root = settings.image_dir.resolve()
    file = (root / path).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        raise HTTPException(404)
    return FileResponse(file, headers=private_cache(request))


@app.get("/clips/{key}/{name}")
def get_clip(request: Request, key: str, name: str):
    """A visit's clip served under a readable name (YYYYMMDD_HHMMSS_species.mp4): plays in the browser and
    'Save as' / downloads keep that name. The visit's public id picks the file; a link made with the trace id
    (before 0.32), or before the species was corrected, is sent on to the current address. Without a login: public
    visits only."""
    v = visit_by_key(key)
    if not v or not v["clip"] or not (settings.image_dir / v["clip"]).exists():
        raise HTTPException(404)
    if not logged_in(request) and not public_visit(v["trace_id"]):
        raise HTTPException(404)
    current = visit_json(v, species_index())["clip_name"]
    if name != current or key != v["pid"]:
        return RedirectResponse(f"{base_path(request)}/clips/{v['pid']}/{quote(current)}", status_code=302)
    return FileResponse(settings.image_dir / v["clip"], media_type="video/mp4", filename=current,
                        content_disposition_type="inline", headers=private_cache(request))


def trim_existing_clips() -> None:
    """Once: cut the dark start off clips collected before 0.15.1, shift their frames' clip times to match,
    and remove the old second copies (clip_view.mp4)."""
    import threading

    def run():
        done = 0
        for r in db.q("SELECT trace_id, clip FROM visits WHERE clip IS NOT NULL AND clip_cut IS NULL ORDER BY ts DESC"):
            if collector.stop.is_set():
                return
            p = settings.image_dir / r["clip"]
            try:
                cut = framelib.trim_start(p, settings.clip_skip_s) if p.exists() else 0.0
            except Exception as err:
                LOG.warning("Visit %s: clip cut failed, left as is: %s", r["trace_id"], err)
                continue
            with db.tx() as c:
                c.execute("UPDATE frames SET t = MAX(0, t - ?) WHERE trace_id=? AND kind='clip'", (cut, r["trace_id"]))
                c.execute("UPDATE visits SET clip_cut=? WHERE trace_id=?", (cut, r["trace_id"]))
            p.with_name(framelib.OLD_VIEW_NAME).unlink(missing_ok=True)
            done += 1
        if done:
            LOG.info("Existing clips: cut the first %.1f s from %d", settings.clip_skip_s, done)
    threading.Thread(target=run, name="clip-cut", daemon=True).start()


@app.get("/api/gallery")
def api_gallery(day: str | None = None, species: str | None = None, feeder: int | None = None):
    """A day's visits of one species (confirmed label first, else the recognised result), newest first.
    `feeder` keeps one feeder's; "feeders" always counts the whole day."""
    from datetime import date, datetime, timedelta
    try:
        d = date.fromisoformat(day) if day else datetime.now().date()
    except ValueError:
        raise HTTPException(400, "day must be YYYY-MM-DD")
    start = datetime(d.year, d.month, d.day).astimezone().timestamp()
    end = (datetime(d.year, d.month, d.day) + timedelta(days=1)).astimezone().timestamp()
    rows = db.q(f"""SELECT v.*, COALESCE(l.species, v.rec_species) shown, l.species confirmed, {ALSO} also
                   FROM visits v LEFT JOIN labels l USING(trace_id)
                   WHERE v.ts >= ? AND v.ts < ? AND COALESCE(l.species, v.rec_species) IS NOT NULL
                   ORDER BY v.ts DESC""", start, end)
    also = {r["trace_id"]: [s for s in json.loads(r["also"] or "[]") if s != r["shown"]] for r in rows}
    by_feeder = feeder_counts([r for r in rows if r["shown"] != "Empty" or also[r["trace_id"]]])
    if feeder is not None:
        serial = next((f["serial"] for f in feeders.listing(db) if f["id"] == feeder), None)
        rows = [r for r in rows if r["serial"] == serial and serial]
    counts: dict[str, int] = {}
    for r in rows:
        for s in [r["shown"], *also[r["trace_id"]]]:
            if s != "Empty":
                counts[s] = counts.get(s, 0) + 1
    chosen = [r for r in rows if r["shown"] == species or species in also[r["trace_id"]]] if species else \
        [r for r in rows if r["shown"] not in ("Empty",) or also[r["trace_id"]]]
    index = species_index()
    visits = []
    for r in chosen:
        vj = visit_json(r, index)
        visits.append({k: vj[k] for k in ("trace_id", "time", "ts", "frames", "clip", "clip_url", "rec_species",
                                          "rec_source", "rec_conf", "rec_guess", "clip_name", "clip_href", "feeder")} |
                      {"species": r["shown"], "also": also[r["trace_id"]], "confirmed": r["confirmed"] is not None,
                       "frame_species": (vj["label"] or {}).get("frame_species", {})})
    return {"day": d.isoformat(), "species": species, "counts": dict(sorted(counts.items(), key=lambda kv: -kv[1])),
            "feeders": by_feeder, "visits": visits}


@app.get("/api/patterns")
def api_patterns(days: int = 30, feeder: int | None = None):
    """The Patterns page: visits by hour of day (last `days` days), by week, by temperature, for all feeders or
    one; the feeder check, always for each of them."""
    if not 1 <= days <= 3660:
        raise HTTPException(400, "days must be 1 to 3660")
    serial = feeder_serial(feeder)
    return {"hours": patterns.by_hour(db, days, serial=serial), "weeks": patterns.by_week(db, serial=serial),
            "temperature": patterns.by_temperature(db, days, serial=serial),
            "temp_sensor": {"entity": settings.temp_sensor, "token": bool(settings.ha_token), "error": weather.last_error},
            "feeder": patterns.feeders_quiet(db, settings.feeder_quiet_h)}


@app.get("/api/ebird")
def api_ebird(start: str | None = None, end: str | None = None, format: str = "json"):
    """eBird checklists, one per day from `start` to `end` (default yesterday), as a file to upload to eBird."""
    from datetime import date, timedelta
    from . import ebird
    try:
        first = date.fromisoformat(start) if start else date.today() - timedelta(days=1)
        last = date.fromisoformat(end) if end else first
    except ValueError:
        raise HTTPException(400, "start and end must be YYYY-MM-DD")
    if not 0 <= (last - first).days < 92:
        raise HTTPException(400, "pick up to 92 days, end not before start")
    lists = ebird.checklists(db, settings, first, last)
    if format == "csv":
        return PlainTextResponse(ebird.to_csv(lists, settings), media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="ebird_{first.isoformat()}_{last.isoformat()}.csv"'})
    return {"checklists": lists, "location": settings.ebird_location, "protocol": settings.ebird_protocol,
            "region": f"{settings.ebird_state}, {settings.ebird_country}"}


@app.get("/api/feederwatch")
def api_feederwatch(start: str | None = None, format: str = "json"):
    """A Project FeederWatch count: two days from `start` (default yesterday), most of each species at once."""
    from datetime import date, timedelta
    try:
        first = date.fromisoformat(start) if start else date.today() - timedelta(days=1)
    except ValueError:
        raise HTTPException(400, "start must be YYYY-MM-DD")
    result = feederwatch.count(db, first)
    if format == "csv":
        return PlainTextResponse(feederwatch.to_csv(result), media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="feederwatch_{result["days"][0]}_{result["days"][-1]}.csv"'})
    return result


@app.get("/api/stats")
def api_stats():
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM visits GROUP BY status")}
    LIVE = "FROM labels JOIN visits USING(trace_id) WHERE excluded=0"
    labelled = db.one(f"SELECT COUNT(*) n {LIVE}")["n"]
    by_feeder = [{k: f[k] for k in ("name", "visits")} for f in feeder_counts(db.q("SELECT serial FROM visits"))]
    TRAIN_FRAMES = "CASE WHEN train=1 THEN json_array_length(frame_ids) ELSE 0 END"   # count-only frames don't train
    frames = db.one(f"SELECT COALESCE(SUM({TRAIN_FRAMES}),0) n {LIVE}")["n"]
    count_only = db.one(f"SELECT COUNT(*) n {LIVE} AND train=0")["n"]
    by_species = [dict(r) for r in db.q(f"""SELECT species, COUNT(*) visits,
                  SUM({TRAIN_FRAMES}) frames, SUM(train=0) count_only,
                  SUM(source='corrected') corrected {LIVE} GROUP BY species ORDER BY visits DESC""")]
    agree = db.one(f"SELECT COUNT(*) n, SUM(source='confirmed') ok {LIVE}")
    excluded = db.one("SELECT COUNT(*) n FROM visits WHERE excluded=1")["n"]
    try:
        usage = shutil.disk_usage(settings.image_dir)
        disk = {"free_gb": round(usage.free / 1024 ** 3, 1), "total_gb": round(usage.total / 1024 ** 3, 1)}
    except OSError:
        disk = None
    return {"version": version_label, "visits": counts, **({"feeders": by_feeder} if by_feeder else {}),
            **({"chosen_feeders": chosen} if (chosen := feeders.choice(db, collector.wanted)) else {}),
            **({"portal": portal.stats} if settings.portal_url else {}),
            "labelled_visits": labelled, "labelled_frames": frames,
            "excluded_visits": excluded, "count_only_visits": count_only,
            "by_species": by_species,
            "vlm_agreement": (round(agree["ok"] / agree["n"], 3) if agree["n"] else None),
            "collector": collector.stats, "prelabel": {**prelabeler.stats, "lmstudio": prelabeler.lm.status},
            "recognition": recognizer.stats if settings.ha_publish else "disabled",
            "retention": retention.stats(), "triage": triage.stats(), "disk": disk}
