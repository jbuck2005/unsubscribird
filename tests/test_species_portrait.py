"""Choosing a species' picture for the collection book (a chickadee first in a Purple Finch clip)."""
import os
from datetime import datetime

from fastapi.testclient import TestClient
from PIL import Image

from wbs import main
from wbs.config import settings


def visit(trace, when, species, colours, label=False, frame_species=None):
    main.db.upsert_visit({"trace_id": trace, "serial": "cam", "timestamp": when.timestamp(), "time": when.isoformat()})
    d = settings.image_dir / "visits" / trace
    d.mkdir(parents=True, exist_ok=True)
    ids = []
    for i, (colour, score) in enumerate(colours):
        Image.new("RGB", (64, 36), colour).save(d / f"f{i}.jpg")
        ids.append(main.db.add_frame(trace, "clip", f"visits/{trace}/f{i}.jpg", None, float(i), score, 64, 36))
    main.db.set_visit(trace, rec_species=species, rec_source="model", rec_conf=0.9, rec_at=1)
    if label:
        main.db.set_label(trace, species, ids, None, "confirmed",
                          {ids[i]: s for i, s in (frame_species or {}).items()} or None)
    return ids


def red(jpeg: bytes) -> int:
    import io
    return Image.open(io.BytesIO(jpeg)).convert("RGB").getpixel((5, 5))[0]


def test_chosen_frame_becomes_the_collection_picture_and_can_go_back():
    c = TestClient(main.app)
    # The best-scored frame is the chickadee that landed first (red); the finch (blue) is a later frame.
    chick, finch = visit("pf1", datetime(2024, 11, 24, 8, 45), "Purple Finch", [((250, 0, 0), 0.9), ((0, 0, 250), 0.4)])
    book = lambda: {b["species"]: b for b in c.get("/api/public/collection?year=2024").json()["found"]}  # noqa: E731
    auto = book()["Purple Finch"]
    assert not auto["chosen"] and red(c.get(auto["portrait"]).content) > 200

    r = c.get("/api/species-portrait?species=Purple%20Finch&year=2024").json()
    assert [f["id"] for f in r["frames"]] == [chick, finch] and r["chosen"] is None
    assert c.post("/api/species-portrait", json={"species": "Purple Finch", "frame_id": finch}).json()["chosen"] == finch

    pf = book()["Purple Finch"]
    assert pf["chosen"] and f"pick={finch}" in pf["portrait"]   # a new address: no stale cached picture
    assert red(c.get(pf["portrait"]).content) < 50
    assert red(c.get("/api/public/portrait/pf1?species=Purple%20Finch").content) < 50
    card = c.get("/api/public/species-card?species=Purple%20Finch").json()
    assert card["portrait"] == pf["portrait"]
    home = c.get("/api/public/day?day=2024-11-24").json()["visits"][0]
    shown = main.db.one("SELECT path FROM frames WHERE id=?", int(home["poster"].rsplit("/", 1)[1]))
    assert shown["path"].endswith("/f1.jpg")                      # the home page tile follows too
    assert c.get("/api/species-portrait?species=Purple%20Finch").json()["chosen"] == finch

    c.post("/api/species-portrait", json={"species": "Purple Finch", "frame_id": None})
    back = book()["Purple Finch"]
    assert not back["chosen"] and red(c.get(back["portrait"]).content) > 200


def test_only_a_frame_of_this_bird_can_be_chosen():
    c = TestClient(main.app)
    jay = visit("bj1", datetime(2024, 5, 1, 9), "Blue Jay", [((10, 10, 10), 0.5)])
    hidden = visit("un1", datetime(2024, 5, 1, 10), "Uncertain", [((10, 10, 10), 0.5)])
    # A mixed visit: the second frame is marked as a squirrel, so it isn't a Blue Jay picture.
    mixed = visit("mx1", datetime(2024, 5, 2, 9), "Blue Jay", [((10, 10, 10), 0.5), ((20, 20, 20), 0.4)],
                  label=True, frame_species={1: "Squirrel"})
    post = lambda sp, fid: c.post("/api/species-portrait", json={"species": sp, "frame_id": fid}).status_code  # noqa: E731
    assert post("Northern Cardinal", jay[0]) == 400     # not a cardinal visit
    assert post("Blue Jay", hidden[0]) == 400           # not a public visit
    assert post("Blue Jay", mixed[1]) == 400            # marked as another species
    assert post("Blue Jay", 999999) == 400
    assert post("No such bird", jay[0]) == 404
    listed = {f["id"] for f in c.get("/api/species-portrait?species=Blue%20Jay").json()["frames"]}
    assert mixed[0] in listed and mixed[1] not in listed and hidden[0] not in listed
    assert post("Blue Jay", mixed[0]) == 200


def test_choosing_needs_a_login_but_the_book_does_not():
    os.environ["UNSUB_AUTH"] = "on"
    os.environ["UNSUB_ADMIN_PASSWORD"] = "hunter2-bird"
    try:
        c = TestClient(main.app, follow_redirects=False)
        assert c.get("/api/species-portrait?species=Blue%20Jay").status_code == 401
        assert c.post("/api/species-portrait", json={"species": "Blue Jay", "frame_id": None}).status_code == 401
        page = c.get("/collection")
        assert page.status_code == 200 and 'data-admin="0"' in page.text and 'id="picker"' not in page.text
    finally:
        os.environ["UNSUB_AUTH"] = "off"
        os.environ.pop("UNSUB_ADMIN_PASSWORD", None)
    assert 'data-admin="1"' in TestClient(main.app).get("/collection").text
