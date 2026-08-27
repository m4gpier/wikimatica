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
