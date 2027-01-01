"""SQLite storage (keep it on a local disk; images can live on a NAS)."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import feeders
from .species import BIRDS, NON_BIRD, PRIVATE

# The other species in a visit, as a JSON list or NULL (visits v LEFT JOIN labels l): a person's once it is labelled,
# until then the ones the station recognised.
ALSO = "(CASE WHEN l.trace_id IS NULL THEN v.rec_also ELSE l.also END)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS visits (
    trace_id TEXT PRIMARY KEY,
    serial TEXT, camera TEXT,
    ts REAL NOT NULL, time TEXT,
    vicohome_bird TEXT, vicohome_conf REAL, period REAL,
    snapshot TEXT, clip TEXT, clip_url TEXT,
    status TEXT NOT NULL DEFAULT 'new',      -- new | frames | prelabelled | failed
    error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS visits_ts ON visits(ts);
CREATE INDEX IF NOT EXISTS visits_status ON visits(status);
CREATE INDEX IF NOT EXISTS visits_serial ON visits(serial, ts);

-- The feeders (cameras) visits come from, matched by serial number (feeders.py). name = the bridge's,
-- own_name = a person's, which wins.
CREATE TABLE IF NOT EXISTS feeders (
    id INTEGER PRIMARY KEY,
    serial TEXT NOT NULL UNIQUE,
    name TEXT, own_name TEXT,
    created REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY,
    trace_id TEXT NOT NULL REFERENCES visits(trace_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                       -- snapshot | clip
    path TEXT NOT NULL, thumb TEXT,
    t REAL, score REAL, width INTEGER, height INTEGER,
    UNIQUE(trace_id, path)
);
CREATE INDEX IF NOT EXISTS frames_visit ON frames(trace_id);

CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY,
    trace_id TEXT NOT NULL REFERENCES visits(trace_id) ON DELETE CASCADE,
    frame_id INTEGER REFERENCES frames(id) ON DELETE CASCADE,
    source TEXT NOT NULL, model TEXT,
    bird_present INTEGER, count INTEGER,
    species TEXT, scientific TEXT, confidence REAL,
    other_animal TEXT, notes TEXT, raw TEXT,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS suggestions_visit ON suggestions(trace_id);

-- Every label was confirmed by a person. Training uses the ones with train=1 (count-only visits have train=0).
CREATE TABLE IF NOT EXISTS labels (
    trace_id TEXT PRIMARY KEY REFERENCES visits(trace_id) ON DELETE CASCADE,
    species TEXT NOT NULL,
    count INTEGER,
    frame_ids TEXT NOT NULL,                  -- JSON list of the frames that show it
    source TEXT NOT NULL,                     -- confirmed | corrected
    created REAL NOT NULL, updated REAL NOT NULL
);

-- BioCLIP 2 image embeddings per frame: float32 array of shape (views, dim); views = full, left, centre, right.
CREATE TABLE IF NOT EXISTS embeddings (
    frame_id INTEGER PRIMARY KEY REFERENCES frames(id) ON DELETE CASCADE,
    embedder TEXT NOT NULL, views INTEGER NOT NULL, dim INTEGER NOT NULL,
    data BLOB NOT NULL, created REAL NOT NULL
);

-- Trained classifiers (v1: logistic regression on embeddings). Exactly one may be active.
CREATE TABLE IF NOT EXISTS models (
    id INTEGER PRIMARY KEY,
    created REAL NOT NULL, embedder TEXT NOT NULL, kind TEXT NOT NULL,
    classes TEXT NOT NULL,                    -- JSON list
    n_visits INTEGER NOT NULL, n_frames INTEGER NOT NULL,
    metrics TEXT NOT NULL,                    -- JSON (cross-validation results)
    path TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0
);

-- Outdoor temperature from Home Assistant, every 10 minutes (patterns.WeatherSampler), for the Patterns page.
CREATE TABLE IF NOT EXISTS weather (
    ts REAL PRIMARY KEY, temp REAL NOT NULL, unit TEXT
);

-- Each camera's usual view as 80 numbers for edges and 80 for brightness (JSON), to notice a covered lens (lens.py).
CREATE TABLE IF NOT EXISTS lens_views (
    serial TEXT PRIMARY KEY, n INTEGER NOT NULL,
    edges TEXT NOT NULL, light TEXT NOT NULL, covered_since REAL
);

CREATE TABLE IF NOT EXISTS species (
    name TEXT PRIMARY KEY,
    scientific TEXT, kind TEXT NOT NULL,      -- bird | other
    note TEXT, active INTEGER NOT NULL DEFAULT 1
);
"""


def new_pid() -> str:
    """A visit's public name: 16 random letters and digits, nothing of the camera's in it."""
    return secrets.token_hex(8)


class DB:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._local = threading.local()
        with self.tx() as c:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(frames)")}
            if "rejected" not in cols:  # 0.3: a person can reject a frame (e.g. blurry) and grab another
                c.execute("ALTER TABLE frames ADD COLUMN rejected INTEGER NOT NULL DEFAULT 0")
            if "motion_box" not in cols:  # 0.9: where the frame changed (JSON [x1,y1,x2,y2] in 0..1)
                c.execute("ALTER TABLE frames ADD COLUMN motion_box TEXT")
            if "brief" not in cols:     # 0.33: found by a second look at a clip that seemed empty (secondlook.py):
                # the share of the picture that was in front of the usual view, above 0
                c.execute("ALTER TABLE frames ADD COLUMN brief REAL NOT NULL DEFAULT 0")
            c.execute("""CREATE TABLE IF NOT EXISTS detections (
                frame_id INTEGER PRIMARY KEY REFERENCES frames(id) ON DELETE CASCADE,
                source TEXT NOT NULL, label TEXT, score REAL,
                x1 REAL, y1 REAL, x2 REAL, y2 REAL, created REAL NOT NULL)""")
            # Every animal the trained model named in a frame (birds.py). n=0 is the frame's main animal, whose box is in
            # `detections` and whose features are in `embeddings`; n>=1 are others in the same frame, with their own
            # box and crop features (data, one float32 vector).
            c.execute("""CREATE TABLE IF NOT EXISTS frame_birds (
                frame_id INTEGER NOT NULL REFERENCES frames(id) ON DELETE CASCADE, n INTEGER NOT NULL,
                source TEXT, label TEXT, score REAL, x1 REAL, y1 REAL, x2 REAL, y2 REAL, data BLOB,
                species TEXT, confidence REAL, model TEXT, PRIMARY KEY (frame_id, n))""")
            lcols = {r[1] for r in c.execute("PRAGMA table_info(labels)")}
            if "checked" not in lcols:   # 0.12: when a person last confirmed this label is right
                c.execute("ALTER TABLE labels ADD COLUMN checked REAL")
            # 0.24: mixed visits. frame_species = {"<frame id>": species} for frames that show something other than
            # the visit's main species; also = the other species seen (JSON list, no Empty), kept for SQL.
            # 0.28: also_seen = species a person saw in the visit without a frame of their own (two birds in one
            # frame); never training data. also includes them.
            for col in ("frame_species", "also", "also_seen"):
                if col not in lcols:
                    c.execute(f"ALTER TABLE labels ADD COLUMN {col} TEXT")
            # train=0 is a count-only label: the species and count go into counts and eBird, but its
            # frames never train the model (a bird hidden behind the feeder, a blurry clip).
            if "train" not in lcols:
                c.execute("ALTER TABLE labels ADD COLUMN train INTEGER NOT NULL DEFAULT 1")
            # Cross-validated (out-of-fold) check of every confirmed visit, per trained model.
            c.execute("""CREATE TABLE IF NOT EXISTS label_checks (
                model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
                trace_id TEXT NOT NULL, label TEXT NOT NULL, predicted TEXT NOT NULL,
                p_label REAL NOT NULL, p_predicted REAL NOT NULL,
                PRIMARY KEY (model_id, trace_id))""")
            ecols = {r[1] for r in c.execute("PRAGMA table_info(embeddings)")}
            if "version" not in ecols:   # 0.9: version 2 adds a bird-crop view
                c.execute("ALTER TABLE embeddings ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
            # 0.32: visits sent to the viewing portal (portal.py). id = its random name there; state: new, sent, refused
            # (tried again when it changes), or removed (by a viewer or the portal's age limit: never sent again).
            c.execute("""CREATE TABLE IF NOT EXISTS portal_visits (
                trace_id TEXT PRIMARY KEY, id TEXT NOT NULL UNIQUE, portal TEXT NOT NULL, digest TEXT NOT NULL,
                state TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS prefs (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL)""")
            vcols = {r[1] for r in c.execute("PRAGMA table_info(visits)")}
            for col, typ in (("rec_species", "TEXT"), ("rec_source", "TEXT"), ("rec_conf", "REAL"),
                             ("rec_guess", "TEXT"), ("rec_at", "REAL"),
                             ("rec_also", "TEXT"),   # other species recognised in the visit (JSON list; birds.py)
                             ("activity", "REAL"), ("quiet", "INTEGER NOT NULL DEFAULT 0"),
                             ("excluded", "INTEGER NOT NULL DEFAULT 0"),
                             ("clip_cut", "REAL"),    # 0.15.1: seconds cut from the clip's start (NULL = not yet)
                             ("clip_removed", "REAL"),    # 0.22: when retention deleted the clip (Empty visits)
                             ("flagged", "REAL"), ("flag_note", "TEXT"),   # 0.29: "Wrong bird?" on the home page
                             ("clip_bytes", "INTEGER"),   # 0.29: size of the clip as downloaded, before the cut
                             # 0.31: sure Empty visits kept out of To review (triage.py): filed, sample or kept;
                             # and sure named ones (autoconfirm.py): auto, spot, spot-right, spot-wrong or kept
                             ("triage", "TEXT"), ("triaged", "REAL"),
                             ("looked", "REAL"),      # 0.33: when the clip got its second look (secondlook.py)
                             ("lens", "INTEGER"),     # 1: snow or ice on the lens, 0: clear, NULL: can't tell (lens.py)
                             # 0.33: a portal viewer asked to remove the visit: when, and why. It is off every public
                             # page until someone answers in Review. withheld=1: they agreed, so it stays off.
                             ("removal", "REAL"), ("removal_note", "TEXT"),
                             ("withheld", "INTEGER NOT NULL DEFAULT 0")):
                if col not in vcols:  # 0.5: live recognition result published to Home Assistant
                    c.execute(f"ALTER TABLE visits ADD COLUMN {col} {typ}")
            feeders.backfill(c)
            fcols = {r[1] for r in c.execute("PRAGMA table_info(feeders)")}
            if "collected" not in fcols:   # 0.32: a station can collect only some feeders (UNSUB_FEEDERS)
                c.execute("ALTER TABLE feeders ADD COLUMN collected INTEGER NOT NULL DEFAULT 1")
                c.execute("ALTER TABLE feeders ADD COLUMN wanted TEXT")   # the UNSUB_FEEDERS entry it matched
            scols = {r[1] for r in c.execute("PRAGMA table_info(species)")}
            if "portrait_frame" not in scols:   # 0.31: the frame a person chose as the species' picture
                c.execute("ALTER TABLE species ADD COLUMN portrait_frame INTEGER")
            if not c.execute("SELECT 1 FROM species LIMIT 1").fetchone():
                c.executemany("INSERT INTO species(name, scientific, kind, note) VALUES (?,?,?,?)",
                              [(n, s, "other", note) for n, s, note in NON_BIRD] +
                              [(n, s, "bird", "") for n, s in BIRDS])
            # 0.32: the label for a person at the feeder, also in a species list made before there was one. If someone
            # added their own "person" (any capitals), that one stays and is treated the same (main.NOT_PRIVATE).
            if not c.execute("SELECT 1 FROM species WHERE LOWER(name)=LOWER(?)", (PRIVATE,)).fetchone():
                c.execute("INSERT INTO species(name, scientific, kind, note) VALUES (?,?,?,?)",
                          (PRIVATE, "", "other", next(note for n, _, note in NON_BIRD if n == PRIVATE)))
            # 0.32: the name pages without a login know a visit by (random). The trace id is the camera cloud's own
            # and stays on pages that need the login.
            if "pid" not in vcols:
                c.execute("ALTER TABLE visits ADD COLUMN pid TEXT")
            for r in c.execute("SELECT trace_id FROM visits WHERE pid IS NULL").fetchall():
                c.execute("UPDATE visits SET pid=? WHERE trace_id=?", (new_pid(), r[0]))
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS visits_pid ON visits(pid)")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        c = self.conn()
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise

    def q(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return self.conn().execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        return self.conn().execute(sql, args).fetchone()

    # ---- visits ---------------------------------------------------------
    def upsert_visit(self, rec: dict[str, Any]) -> bool:
        """Insert a visit from a bridge record; update fields that arrive later. True if new."""
        with self.tx() as c:
            new = c.execute("SELECT 1 FROM visits WHERE trace_id=?", (rec["trace_id"],)).fetchone() is None
            if new:
                c.execute("""INSERT INTO visits(trace_id, serial, camera, ts, time, vicohome_bird, vicohome_conf,
                             period, clip_url, created, pid) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                          (rec["trace_id"], rec.get("serial"), rec.get("camera_name"), rec["timestamp"],
                           rec.get("time"), rec.get("bird"), rec.get("confidence"), rec.get("period"),
                           rec.get("clip_url"), time.time(), new_pid()))
            else:
                c.execute("""UPDATE visits SET clip_url=COALESCE(?, clip_url),
                             vicohome_bird=COALESCE(?, vicohome_bird), vicohome_conf=COALESCE(?, vicohome_conf)
                             WHERE trace_id=?""",
                          (rec.get("clip_url"), rec.get("bird"), rec.get("confidence"), rec["trace_id"]))
            feeders.note(c, rec.get("serial"), rec.get("camera_name"))
            return new

    def set_visit(self, trace_id: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE visits SET {cols} WHERE trace_id=?", (*fields.values(), trace_id))

    def add_frame(self, trace_id: str, kind: str, path: str, thumb: str | None, t: float | None,
                  score: float | None, width: int | None, height: int | None,
                  motion_box: list[float] | None = None) -> int:
        with self.tx() as c:
            c.execute("""INSERT OR IGNORE INTO frames(trace_id, kind, path, thumb, t, score, width, height, motion_box)
                         VALUES (?,?,?,?,?,?,?,?,?)""", (trace_id, kind, path, thumb, t, score, width, height,
                                                       json.dumps(motion_box) if motion_box else None))
            return c.execute("SELECT id FROM frames WHERE trace_id=? AND path=?", (trace_id, path)).fetchone()[0]

    def add_suggestion(self, trace_id: str, frame_id: int | None, source: str, model: str,
                       result: dict[str, Any], raw: str) -> None:
        with self.tx() as c:
            c.execute("""INSERT INTO suggestions(trace_id, frame_id, source, model, bird_present, count, species,
                         scientific, confidence, other_animal, notes, raw, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (trace_id, frame_id, source, model,
                       None if result.get("bird_present") is None else int(bool(result.get("bird_present"))),
                       result.get("count"), result.get("species"), result.get("scientific_name"),
                       result.get("confidence"), result.get("other_animal"), result.get("notes"), raw, time.time()))

    def set_label(self, trace_id: str, species: str, frame_ids: list[int], count: int | None,
                  source: str, frame_species: dict[int, str] | None = None, also_seen: list[str] | None = None,
                  train: bool = True) -> None:
        """frame_species: frames (from frame_ids) that show a different species than `species`.
        also_seen: other species in the visit that have no frame of their own.
        train=False: count only, never training data."""
        now = time.time()
        fs = {str(f): s for f, s in (frame_species or {}).items() if f in frame_ids and s != species}
        seen = sorted({s for s in also_seen or [] if s not in (species, "Empty")})
        also = sorted({s for s in fs.values() if s != "Empty"} | set(seen))
        with self.tx() as c:   # a person just confirmed it, so it also counts as checked now
            c.execute("""INSERT INTO labels(trace_id, species, count, frame_ids, source, created, updated, checked,
                                            frame_species, also, also_seen, train)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(trace_id) DO UPDATE SET species=excluded.species, count=excluded.count,
                         frame_ids=excluded.frame_ids, source=excluded.source, updated=excluded.updated,
                         checked=excluded.checked, frame_species=excluded.frame_species, also=excluded.also,
                         also_seen=excluded.also_seen, train=excluded.train""",
                      (trace_id, species, count, json.dumps(frame_ids), source, now, now, now,
                       json.dumps(fs) if fs else None, json.dumps(also) if also else None,
                       json.dumps(seen) if seen else None, int(bool(train))))

    def set_label_frames(self, trace_id: str, frame_ids: list[int], frame_species: dict[str, str] | None,
                         touch: bool = True) -> None:
        """Change which frames a label uses (a frame swapped or re-picked), keeping its species.
        touch=False also keeps its `updated` time."""
        fs = {k: s for k, s in (frame_species or {}).items() if int(k) in frame_ids}
        row = self.one("SELECT also_seen FROM labels WHERE trace_id=?", trace_id)
        also = sorted({s for s in fs.values() if s != "Empty"} | set(json.loads((row and row["also_seen"]) or "[]")))
        with self.tx() as c:
            c.execute("UPDATE labels SET frame_ids=?, frame_species=?, also=?, updated=CASE WHEN ? THEN ? ELSE updated END "
                      "WHERE trace_id=?",
                      (json.dumps(frame_ids), json.dumps(fs) if fs else None, json.dumps(also) if also else None,
                       int(touch), time.time(), trace_id))

    def delete_label(self, trace_id: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM labels WHERE trace_id=?", (trace_id,))
