"""The feeders (cameras) visits come from: one row each, matched by the camera's serial number.

The camera bridge sends the name from the Vicohome app with each new visit. A person can give a feeder a name of
their own on the Settings page, and that one wins. Visits only hold the serial number, so a new name shows on old
visits too. Serial numbers never leave the database: pages, the API and Home Assistant get a small number (the
row's id) and the name.

With one feeder nothing about feeders shows anywhere: see several().
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

MAX_NAME = 60
# A feeder counts once it has a visit that isn't excluded, so a mistaken or test camera can be made to go away.
IN_USE = "EXISTS (SELECT 1 FROM visits v WHERE v.serial=f.serial AND v.excluded=0)"


def clean_name(value: Any, serial: str = "") -> str | None:
    """A name on one line, or None. The bridge calls a camera it has no name for "Camera <serial>": that is no
    name either, since the serial number must not show."""
    if not isinstance(value, str):
        return None
    name = " ".join(value.split())[:MAX_NAME].strip()
    return None if not name or (serial and serial.lower() in name.lower()) else name


def note(c: sqlite3.Connection, serial: str | None, name: Any = None) -> None:
    """Remember the feeder a visit came from, and the bridge's current name for it (inside the caller's tx)."""
    if not serial:
        return
    name = clean_name(name, serial)
    c.execute("INSERT OR IGNORE INTO feeders(serial, name, created) VALUES (?,?,?)", (serial, name, time.time()))
    if name:
        c.execute("UPDATE feeders SET name=? WHERE serial=? AND name IS NOT ?", (name, serial, name))


def backfill(c: sqlite3.Connection) -> None:
    """List the feeders of visits stored before there was a list, oldest first, each with its newest known name."""
    for r in c.execute("""SELECT serial FROM visits WHERE serial IS NOT NULL AND serial != ''
                          AND serial NOT IN (SELECT serial FROM feeders)
                          GROUP BY serial ORDER BY MIN(ts)""").fetchall():
        named = c.execute("SELECT camera FROM visits WHERE serial=? AND camera IS NOT NULL ORDER BY ts DESC LIMIT 1",
                          (r[0],)).fetchone()
        note(c, r[0], named and named[0])


def wanted_list(value: str) -> list[str]:
    """The entries of UNSUB_FEEDERS (feeder names or serial numbers), ready to compare. Empty = every feeder."""
    return list(dict.fromkeys(n.casefold() for n in map(clean_name, value.split(",")) if n))


def _match(wanted: list[str], serial: str, *names: Any) -> str | None:
    given = [serial, *(clean_name(n, serial) for n in names)]
    return next((g.casefold() for g in given if g and g.casefold() in wanted), None)


def choose(db, wanted: list[str]) -> None:
    """At start-up: mark which known feeders this station collects, now that UNSUB_FEEDERS says `wanted`. Visits
    already stored stay, whatever it says."""
    with db.tx() as c:
        for r in c.execute("SELECT * FROM feeders").fetchall():
            entry = r["wanted"] if r["wanted"] in wanted else _match(wanted, r["serial"], r["name"], r["own_name"])
            c.execute("UPDATE feeders SET wanted=?, collected=? WHERE id=?",
                      (entry, int(not wanted or entry is not None), r["id"]))


def accept(db, wanted: list[str], serial: str, name: Any = None) -> bool:
    """Does this station collect the feeder? Its name isn't always known (only a new visit carries it), and then
    the answer is no until it is. A feeder that matched once stays, also when it is renamed in the camera's app."""
    if not wanted:
        return True
    r = db.one("SELECT wanted, own_name FROM feeders WHERE serial=?", serial)
    if r and r["wanted"] in wanted:
        return True
    entry = _match(wanted, serial, name, r and r["own_name"])
    if entry is None:
        return False
    with db.tx() as c:
        note(c, serial, name)
        c.execute("UPDATE feeders SET wanted=?, collected=1 WHERE serial=?", (entry, serial))
    return True


def choice(db, wanted: list[str]) -> dict[str, Any] | None:
    """For the Status page: how many UNSUB_FEEDERS entries matched a feeder, and the places in the list of those
    that didn't. Never the entries themselves, which can be serial numbers. None when it isn't set."""
    if not wanted:
        return None
    seen = {r["wanted"] for r in db.q("SELECT wanted FROM feeders WHERE collected=1")}
    missing = [i for i, w in enumerate(wanted, 1) if w not in seen]
    return {"listed": len(wanted), "found": len(wanted) - len(missing), "not_found": missing}


def listing(db) -> list[dict[str, Any]]:
    """Every feeder in use, in the order they were first seen: id, serial (for queries only, never sent out),
    name to show, the bridge's name, the person's own, and whether the station still collects it.
    Two with the same name are told apart by a number."""
    out, taken = [], set()
    for r in db.q(f"SELECT * FROM feeders f WHERE {IN_USE} ORDER BY id"):
        base = name = r["own_name"] or r["name"] or f"Feeder {r['id']}"
        n = 2
        while name.lower() in taken:
            name, n = f"{base} ({n})", n + 1
        taken.add(name.lower())
        out.append({"id": r["id"], "serial": r["serial"], "name": name, "bridge_name": r["name"],
                    "own_name": r["own_name"], "collected": bool(r["collected"])})
    return out


def several(db) -> list[dict[str, Any]]:
    """The feeders when there is more than one, else nothing: a station with one feeder never mentions it."""
    feeders = listing(db)
    return feeders if len(feeders) > 1 else []


def of_visit(db, serial: str | None) -> dict[str, Any] | None:
    """What a page shows for a visit's feeder: {"id", "name"}, or None with a single feeder."""
    return next(({"id": f["id"], "name": f["name"]} for f in several(db) if f["serial"] == serial), None)


def serial_of(db, feeder_id: int | None) -> str | None:
    """The serial number behind a feeder's id, for queries. KeyError: no such feeder. None (all feeders) stays None."""
    if feeder_id is None:
        return None
    return {f["id"]: f["serial"] for f in listing(db)}[feeder_id]


def rename(db, feeder_id: int, name: str) -> bool:
    """Set a person's own name for a feeder; an empty one goes back to the bridge's. False: no such feeder."""
    with db.tx() as c:
        return c.execute("UPDATE feeders SET own_name=? WHERE id=?", (clean_name(name), feeder_id)).rowcount > 0
