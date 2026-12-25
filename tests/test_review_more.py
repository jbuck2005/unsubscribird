"""Review loads the next batch as you scroll: labelling and new visits in between must not skip or repeat any."""
import time

import pytest
from fastapi.testclient import TestClient

from wbs import main

SERIAL = "more-cam"


def add(trace: str, ago: float, **fields) -> None:
    main.db.upsert_visit({"trace_id": trace, "serial": SERIAL, "timestamp": time.time() - ago, "time": "t", "bird": "x"})
    main.db.set_visit(trace, status="prelabelled", **fields)


@pytest.fixture
def queue_of_nine():
    for i in range(9):
        add(f"more-{i}", 100 + i)
    yield [f"more-{i}" for i in range(9)]
    with main.db.tx() as c:
        c.execute("DELETE FROM labels WHERE trace_id LIKE 'more-%'")
        c.execute("DELETE FROM visits WHERE trace_id LIKE 'more-%'")
        c.execute("DELETE FROM feeders WHERE serial=?", (SERIAL,))


def more(c, loaded, **kw):
    r = c.post("/api/visits/more", json={"loaded": loaded, "limit": 3, **kw})
    assert r.status_code == 200, r.text
    return [v["trace_id"] for v in r.json()["visits"]], r.json()["total"]


def rest(c, loaded, **kw):
    """Everything still to come, batch by batch, as the page asks for it."""
    out = []
    while True:
        batch, total = more(c, loaded + out, **kw)
        out += batch
        assert len(batch) <= 3
        if len(batch) >= total:
            return out


def mine(ids):
    return [t for t in ids if t.startswith("more-")]


def test_labelled_visits_do_not_shift_the_next_batch(queue_of_nine):
    c = TestClient(main.app)
    first = queue_of_nine[:3]
    main.db.set_label("more-0", "Empty", [], None, "confirmed")
    c.post("/api/visits/more-1/exclude", json={"excluded": True})
    assert mine(rest(c, first)) == queue_of_nine[3:]


def test_new_visits_are_not_repeats(queue_of_nine):
    c = TestClient(main.app)
    first = queue_of_nine[:3]
    add("more-new", 1)
    got = mine(rest(c, first))
    assert sorted(got) == sorted(["more-new", *queue_of_nine[3:]]) and len(got) == len(set(got))


def test_total_is_what_is_left_and_bad_input(queue_of_nine):
    c = TestClient(main.app)
    everything = c.get("/api/visits?queue=review&limit=0").json()["total"]
    assert more(c, queue_of_nine[:3])[1] == everything - 3
    assert more(c, [])[1] == everything
    assert more(c, ["no-such-visit", "x' OR 1=1 --"])[1] == everything
    assert mine(rest(c, [], queue="disagree")) == []   # its own path through visits_page
    assert c.post("/api/visits/more", json={"loaded": [], "queue": "nope"}).status_code == 400
    assert c.post("/api/visits/more", json={}).status_code == 422


def guess(trace, model=None, vlm=None):
    if model:
        main.db.add_suggestion(trace, None, "model", "v1", {"species": model[0], "confidence": model[1]}, "")
    if vlm:
        main.db.add_suggestion(trace, None, "vlm", "m", {"bird_present": True, "species": vlm[0], "confidence": vlm[1]}, "")


def test_uncertain_filter(queue_of_nine):
    c = TestClient(main.app)
    sure, low = 0.99, 0.3
    guess("more-0", model=("Blue Jay", sure))
    guess("more-1", model=("Blue Jay", low))                                   # below both limits
    guess("more-2", model=("Blue Jay", sure), vlm=("Northern Cardinal", sure))   # they disagree
    guess("more-3", vlm=("blue jay", sure))
    guess("more-4", model=("Blue Jay", sure), vlm=("Blue Jay", low))
    guess("more-5", model=("Blue Jay", sure))
    main.db.set_visit("more-5", flagged=time.time())                           # Wrong bird?
    guess("more-6", vlm=("Not A Listed Bird", sure))                           # Confirm all would skip it anyway
    guess("more-7", model=("Blue Jay", sure))                                  # more-8 has no guess at all
    hide = ["more-0", "more-3", "more-4", "more-7"]
    only = ["more-1", "more-2", "more-5", "more-6", "more-8"]

    def first(q):
        return mine(v["trace_id"] for v in c.get(f"/api/visits?queue=review&limit=100{q}").json()["visits"])
    assert first("&uncertain=false") == hide and first("&uncertain=true") == only
    assert sorted(first("")) == queue_of_nine
    # Batch by batch, with a visit labelled in between: none skipped, none repeated, none from the other half.
    main.db.set_label("more-0", "Blue Jay", [], None, "confirmed")
    assert mine(rest(c, ["more-0"], uncertain=False)) == hide[1:]
    assert mine(rest(c, ["more-1"], uncertain=True)) == only[1:]


def test_review_page_has_the_filter():
    page = TestClient(main.app).get("/admin").text
    assert 'id="r-sure"' in page and "Hide uncertain" in page and "Only uncertain" in page
