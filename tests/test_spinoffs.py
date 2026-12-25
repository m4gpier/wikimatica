"""Spin-off proposals from the refinement pass: queue display, approve moves
nominated facts, reject tombstones without FK errors."""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from unittest.mock import patch

from wikimatica import consolidate, pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")
for s in ("Julia splits into fragments.", "The sealed-pot fragment stays contained.",
          "The sealed-pot fragment sings at night.", "Julia loves tea."):
    con.execute("INSERT INTO facts (entity_id, statement, created_at) VALUES (1, ?, ?)",
                (s, time.time()))
con.commit()

e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
ctx = pages._entity_context(con, 1)
pot_ids = [f["id"] for f in ctx["facts"] if "sealed-pot" in f["statement"]]

def spin_reply(payload):
    def _f(prompt, model, timeout=600, **kwargs):
        return ({"spinoff_articles": payload},
                {"input_tokens": 1, "output_tokens": 1, "log_name": None})
    return _f


with fakecall.patched(side_effect=spin_reply([
        {"name": "Potlia", "type": "character", "aliases": ["the pot fragment"],
         "summary": "The Julia fragment sealed in a pot.",
         "reason": "Three facts describe a distinct contained fragment.",
         "fact_ids": pot_ids + [999999]},
        {"name": "Julia", "type": "character", "fact_ids": []},  # existing -> skipped
    ])):
    consolidate.propose_spinoffs(con, None, e, "m", False)
sp = con.execute("SELECT * FROM entities WHERE name='Potlia'").fetchone()
assert sp and sp["status"] == "provisional", "spinoff must be queued"
prop = con.execute("SELECT * FROM spinoff_proposals WHERE entity_id=?", (sp["id"],)).fetchone()
assert json.loads(prop["fact_ids"]) == pot_ids, "invalid fact ids must be filtered"
assert con.execute("SELECT COUNT(*) n FROM entities WHERE name='Julia'").fetchone()["n"] == 1

# Queue shows the proposal context.
r = c.get("/world/1/queue/classic")
assert "spin-off from Julia" in r.text and "distinct contained fragment" in r.text

# Approve: facts move to the spinoff; proposal consumed.
r = c.post(f"/world/1/queue/classic/{sp['id']}", data={"action": "approve", "etype": "character"})
assert r.status_code in (200, 303)
owners = {r_["id"]: r_["entity_id"] for r_ in con.execute("SELECT id, entity_id FROM facts")}
for fid in pot_ids:
    assert owners[fid] == sp["id"], "nominated facts must move"
assert con.execute("SELECT COUNT(*) n FROM facts WHERE entity_id=1").fetchone()["n"] == 2
assert con.execute("SELECT COUNT(*) n FROM spinoff_proposals").fetchone()["n"] == 0

# Reject path: another proposal, rejected without FK explosion, tombstoned.
with fakecall.patched(side_effect=spin_reply([
        {"name": "Tealia", "type": "concept", "reason": "tea obsession",
         "fact_ids": []}])):
    consolidate.propose_spinoffs(con, None, e, "m", False)
t = con.execute("SELECT id FROM entities WHERE name='Tealia'").fetchone()
r = c.post(f"/world/1/queue/classic/{t['id']}", data={"action": "reject"})
assert r.status_code in (200, 303)
assert con.execute("SELECT COUNT(*) n FROM entities WHERE name='Tealia'").fetchone()["n"] == 0
assert con.execute("SELECT COUNT(*) n FROM tombstones WHERE value='Tealia'").fetchone()["n"] == 1
print("spinoff proposals OK: queued, displayed, approve-moves-facts, reject-tombstones")
