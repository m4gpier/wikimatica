"""Verify the run-detail event timeline renders, using a synthetic event.

This was the ONE test that never redirected db.DB_PATH: it ran against the
developer's real wikimatica.db (passing only because a run id 2 happened to
exist there) and failed on any fresh checkout — CI found it on the first
public push. It builds its own world and run in a temp database now, like
every other test.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import runner
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO runs (world_id, kind, model, status, created_at) "
            "VALUES (1, 'scan', 'test-model', 'done', ?)", (time.time(),))
run_id = con.execute("SELECT id FROM runs").fetchone()["id"]
con.commit()
runner._record_event(con, run_id, "Test Chapter", "ok", 41.5, 5715, 9655,
                     {"new_entities": 2, "facts": 5, "aliases": 1, "threads": 0})
con.close()

r = c.get(f"/world/1/runs/{run_id}")
assert r.status_code == 200, r.status_code
for probe in ["Test Chapter", "2 ent", "5,715", "all runs"]:
    assert probe in r.text, f"missing: {probe}"
r = c.get("/world/1/runs")
assert f"/world/1/runs/{run_id}" in r.text
print("run detail page OK")


# --------------------------------- THE LOG READS NEWEST FIRST
# His ruling, 2026-08-31: the line anyone opens this page for is the one
# written LAST, and a 48-chapter run narrates hundreds of them - oldest-first
# meant scrolling to the bottom every single time.
#
# DISPLAY ONLY. The stored log stays chronological, because the export, the
# live modal and anything else reading `detail.log` must still read a run the
# way it happened.
import json  # noqa: E402

con = db.connect()
LINES = [{"t": 0.0, "msg": "Starting.", "lv": "headline"},
         {"t": 9.0, "msg": "Ch 1 - done", "lv": "headline"},
         {"t": 99.0, "msg": "FINISHED - 1 chapter read", "lv": "headline"}]
con.execute("UPDATE runs SET detail=? WHERE id=?",
            (json.dumps({"total": 1, "done": 1, "log": LINES}), run_id))
con.commit()
stored = json.loads(con.execute("SELECT detail FROM runs WHERE id=?",
                                (run_id,)).fetchone()["detail"])["log"]
con.close()
assert [l["msg"] for l in stored] == [l["msg"] for l in LINES], \
    "the STORED order is chronological and this must not have changed it"

page = c.get(f"/world/1/runs/{run_id}").text
at = [page.index(l["msg"]) for l in LINES]
assert at == sorted(at, reverse=True), \
    "the last line the run wrote must be the first line on the page"
assert "newest first" in page, "and the heading must say so"
print("the run log renders newest first, and the stored log still does not OK")
