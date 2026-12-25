"""Generate endpoint returns JSON for the modal; status endpoint serves steps;
progress narration flows through generate_prose's callback."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import json
import time

from fastapi.testclient import TestClient

from wikimatica import pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO entities (world_id, type, name, status, summary) VALUES "
            "(1, 'character', 'Pinklia', 'active', 'A slime.')")
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'Pinklia is pink.')")
con.commit()

fake = {"article_html": "<h2>Overview</h2><p>Pinklia is pink. (Ch 41)</p>",
        "summary": "A pink slime split.", "relationships": [], "obsolete_fact_ids": []}

with fakecall.patched(
           return_value=(fake, {"input_tokens": 1000, "output_tokens": 500})):
    r = c.post("/world/1/entity/1/generate", data={"model": "sonnet"},
               headers={"Accept": "application/json"})
    assert r.status_code == 200, r.text
    payload = r.json()
    assert "run_id" in payload and payload["est_seconds"] >= 15, payload
    run_id = payload["run_id"]
    # Background thread: wait for completion.
    for _ in range(60):
        st = c.get(f"/world/1/runs/{run_id}/status.json").json()
        if st["status"] != "running":
            break
        time.sleep(0.2)
    assert st["status"] == "done", st
    # ONE NARRATION VOCABULARY (2026-09-03). A generate wrote `detail.steps`
    # and a scan `detail.log` — the same list of lines under two names — so
    # the run PAGE, which renders `log`, showed "No events yet" for the whole
    # of an article while the modal beside it narrated every step. Everything
    # narrates into `log` now.
    assert "steps" not in st["detail"],         "a second name for the run's narration is how the page lost it"
    steps = st["detail"].get("log", [])
    assert steps, "progress must be recorded in the run's log"
    msgs = " | ".join(s["msg"] for s in steps)
    assert "Assembling context" in msgs and "Done" in msgs, msgs
    # AND THE PAGE RENDERS IT, which is the whole point of the change.
    page_html = c.get(f"/world/1/runs/{run_id}").text
    assert "Assembling context" in page_html,         "the run page must show what the run narrated"
    # AND IT COUNTS THE RIGHT THING. The tile said "0/1 chapters" over a
    # generate, which writes articles (his screenshot, 2026-09-03).
    assert "articles" in page_html and "1/1" in page_html,         "a generate counts articles, not chapters"
    print("steps:", len(steps))
    for s in steps:
        print(f"  {s['t']}s {s['msg']}")

page = con.execute("SELECT kind, html FROM pages WHERE entity_id=1").fetchone()
assert page["kind"] == "prose" and "Pinklia is pink" in page["html"]
print("generation modal plumbing OK")

# The modal is universal now: every run launcher answers the same JSON
# contract ({run_id, est_seconds}) when asked, so one shared #run-modal in
# base.html can drive them all. Runner launches are stubbed — no threads.
from unittest.mock import patch as _patch

hdr = {"Accept": "application/json"}
con.execute("INSERT INTO groups (world_id, name, kind) VALUES (1, 'G', 'manual')")
con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (1, 1)")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'One', 'words here', 'h1')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, 1, 3)")
con.commit()
with _patch("wikimatica.runner.start_group_prose", return_value=71):
    r = c.post("/world/1/group/1/generate", data={"model": "sonnet"}, headers=hdr)
assert r.json() == {"run_id": 71, "est_seconds": r.json()["est_seconds"]} \
    and r.json()["est_seconds"] >= 15, r.text
with _patch("wikimatica.runner.start_generate", return_value=72):
    r = c.post("/world/1/generate_selected",
               data={"entity_ids": "1", "model": "sonnet"}, headers=hdr)
assert r.json()["run_id"] == 72 and r.json()["est_seconds"] >= 15, r.text
# Refine is offline for the cutover: the modal gets a reason, not a run.
r = c.post("/world/1/refine",
           data={"entity_ids": "1", "model": "sonnet"}, headers=hdr)
assert r.status_code == 409 and "no citation" in r.json()["error"], r.text
with _patch("wikimatica.web.REFINE_OFFLINE", False),      _patch("wikimatica.runner.start_run", return_value=73):
    r = c.post("/world/1/refine",
               data={"entity_ids": "1", "model": "sonnet"}, headers=hdr)
assert r.json()["run_id"] == 73, r.text
assert "est_seconds" in r.json(), r.text   # None allowed: untimed model
# Blocked launches answer {error} with 409 so the modal can show the reason.
with _patch("wikimatica.budget.check", return_value=(False, "cap says no")):
    r = c.post("/world/1/group/1/generate", data={"model": "sonnet"}, headers=hdr)
assert r.status_code == 409 and "cap says no" in r.json()["error"], r.text
# THE PREFLIGHT GATE ANSWERS IN THE CALLER'S SHAPE. It used to render its HTML
# "Before this runs" page no matter who asked, so the modal's `r.json()` threw
# on the doctype and reported a network error for a run that was only waiting
# to be confirmed. JSON callers get the same question as data, plus the flag
# the modal needs to offer "Run it anyway".
from wikimatica import budget as _budget
_info = {"reasons": ["48 calls"], "needs_ok": True}
with _patch("wikimatica.budget.preflight", return_value=_info):
    r = c.post("/world/1/generate_selected",
               data={"entity_ids": "1", "model": "sonnet"}, headers=hdr)
assert r.status_code == 409, (r.status_code, r.text[:200])
assert r.headers["content-type"].startswith("application/json"), r.headers
body = r.json()
assert body["needs_confirm"] is True and "48 calls" in body["error"], body
# ...and saying yes runs exactly what was asked for.
with _patch("wikimatica.budget.preflight", return_value=_info),      _patch("wikimatica.runner.start_generate", return_value=74):
    r = c.post("/world/1/generate_selected",
               data={"entity_ids": "1", "model": "sonnet", "confirm": "true"},
               headers=hdr)
assert r.status_code == 200 and r.json()["run_id"] == 74, r.text
print("preflight gate answers JSON callers in JSON OK")

# The shared modal ships on any world page; the old per-page one is gone.
page_html = c.get("/world/1/entity/1").text
assert 'id="run-modal"' in page_html and "data-run-modal=" in page_html
assert 'id="gen-modal"' not in page_html
print("universal run modal contract OK")

# Run-output links (plan item n): the real generate run above stamped its
# event with the entity it wrote, and the run page links straight to it.
ev = con.execute("SELECT target_kind, target_id FROM run_events "
                 "WHERE run_id=?", (run_id,)).fetchone()
assert (ev["target_kind"], ev["target_id"]) == ("entity", 1), dict(ev)
detail = c.get(f"/world/1/runs/{run_id}").text
assert 'href="/world/1/entity/1"' in detail, "run row must link its output"
print("run events link to what they wrote OK")
