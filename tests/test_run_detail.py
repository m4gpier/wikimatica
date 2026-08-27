"""Verify the run-detail event timeline renders, using a synthetic event."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from wikimatica import db, runner
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
runner._record_event(con, 2, "Test Chapter", "ok", 41.5, 5715, 9655,
                     {"new_entities": 2, "facts": 5, "aliases": 1, "threads": 0})
con.close()
try:
    r = c.get("/world/1/runs/2")
    assert r.status_code == 200, r.status_code
    for probe in ["Test Chapter", "2 ent", "5,715", "all runs"]:
        assert probe in r.text, f"missing: {probe}"
    r = c.get("/world/1/runs")
    assert "/world/1/runs/2" in r.text
    print("run detail page OK")
finally:
    con = db.connect()
    con.execute("DELETE FROM run_events WHERE label='Test Chapter'")
    con.commit()
    con.close()
