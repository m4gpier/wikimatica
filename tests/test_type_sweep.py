"""Entity reorganization: a custom type sweeps the cast, hits land in the
Queue as proposals, and nothing moves until the author approves."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import authority, runner
import _fakecall as fakecall  # noqa: E402
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
for name, etype in [("Firebolt", "concept"), ("Utarou", "character"),
                    ("Mending", "item"), ("Porton", "location")]:
    con.execute("INSERT INTO entities (world_id, type, name, status) "
                "VALUES (1, ?, ?, 'active')", (etype, name))
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'A fire spell.')")
con.execute("INSERT INTO entity_types (world_id, key, label, color) "
            "VALUES (1, 'spell', 'Spell', '#884488')")
con.commit()
tid = con.execute("SELECT id FROM entity_types").fetchone()["id"]

# The sweep only offers entities NOT already in the type, and proposes rather
# than retyping. The model names two; one id is bogus and must be dropped.
seen = {}


def fake_sweep(prompt, model, **kw):
    seen["prompt"] = prompt
    return ({"1": "a fire spell, not a concept",
             "3": "a healing spell",
             "999": "not an entity we offered"},
            {"input_tokens": 400, "output_tokens": 60})


with fakecall.patched(fake_sweep):
    r = c.post("/world/1/types/%d/sweep" % tid, data={"model": "haiku"},
               headers={"Accept": "application/json"})
    assert r.status_code == 200 and "run_id" in r.json(), r.text
    for _ in range(60):
        st = c.get("/world/1/runs/%d/status.json" % r.json()["run_id"]).json()
        if st["status"] != "running":
            break
        time.sleep(0.1)
assert st["status"] == "done", st
assert "Spell" in seen["prompt"] and "Firebolt" in seen["prompt"]
assert "[2]" in seen["prompt"], "other-typed entities are candidates"

props = authority.pending(con, 1)
assert len(props) == 2, props           # the bogus id was ignored
assert {p["target_id"] for p in props} == {1, 3}
assert all(p["target_kind"] == "entity" and p["action"] == "retype"
           and p["proposed"] == "spell" for p in props), props
types = dict(con.execute("SELECT id, type FROM entities").fetchall())
assert types[1] == "concept" and types[3] == "item", "a sweep must not retype"
print("sweep proposes, never moves, OK")

# The Queue shows them with checkboxes and the recategorize label.
page = c.get("/world/1/queue/classic").text
assert "recategorize" in page and 'name="proposal_ids"' in page
assert "Accept selected" in page and "Reject selected" in page
assert "Firebolt" in page and "spell" in page

# Bulk approve applies every ticked proposal in one go.
r = c.post("/world/1/proposals/bulk",
           data={"action": "accept", "proposal_ids": [p["id"] for p in props]},
           follow_redirects=False)
assert r.status_code == 303
types = dict(con.execute("SELECT id, type FROM entities").fetchall())
assert types[1] == "spell" and types[3] == "spell", types
assert not authority.pending(con, 1), "queue must be empty after a bulk apply"
print("bulk apply OK")

# Bulk reject leaves the entity alone and clears the proposal.
authority.propose(con, 1, "entity", 2, "retype", proposed="spell", reason="no")
con.commit()
pid = authority.pending(con, 1)[0]["id"]
c.post("/world/1/proposals/bulk", data={"action": "reject", "proposal_ids": [pid]},
       follow_redirects=False)
assert con.execute("SELECT type FROM entities WHERE id=2").fetchone()["type"] == "character"
assert not authority.pending(con, 1)

# A proposal into a type deleted since the sweep refuses instead of writing
# a dangling type string.
authority.propose(con, 1, "entity", 2, "retype", proposed="ghost", reason="x")
con.commit()
pid = authority.pending(con, 1)[0]["id"]
msg = authority.resolve(con, pid, ruling="accept")
assert "no longer exists" in msg, msg
assert con.execute("SELECT type FROM entities WHERE id=2").fetchone()["type"] == "character"
print("stale-type proposal refused OK")

# The dashboard offers the sweep beside the custom type, through the run modal.
dash = c.get("/world/1/admin").text
assert "/types/%d/sweep" % tid in dash and "data-run-modal=" in dash
# ...and finishing it takes you where the proposals actually are.
assert 'data-run-done="/world/1/queue/classic"' in dash, "sweep must lead to the queue"

# The suggested color for the NEXT type differs from every type already
# added, so a run of new types doesn't come out identically colored.
from wikimatica.web import TYPE_PALETTE

seen_colors = {"#884488"}
for i, label in enumerate(["Ritual", "Beast", "Relic"]):
    dash = c.get("/world/1/admin").text
    # the ADD form's swatch, not an existing type's edit form
    add_form = dash.split('action="/world/1/types"')[1]
    offered = add_form.split('name="color" value="')[1][:7]
    assert offered in TYPE_PALETTE, offered
    assert offered not in seen_colors, f"{label}: color {offered} reused"
    seen_colors.add(offered)
    c.post("/world/1/types", data={"label": label, "color": offered},
           follow_redirects=False)
print("new types get distinct colors OK")

# Renaming a type changes its label and colour but NEVER its key, so the
# entities filed under it stay filed.
con.execute("UPDATE entities SET type='spell' WHERE id=1")
con.commit()
c.post("/world/1/types/%d/edit" % tid,
       data={"label": "Sorcery", "color": "#123456"}, follow_redirects=False)
row = con.execute("SELECT key, label, color FROM entity_types WHERE id=?",
                  (tid,)).fetchone()
assert (row["key"], row["label"], row["color"]) == ("spell", "Sorcery", "#123456"), dict(row)
assert con.execute("SELECT type FROM entities WHERE id=1").fetchone()["type"] == "spell"
# A blank name is refused rather than wiping the label.
c.post("/world/1/types/%d/edit" % tid, data={"label": "  "}, follow_redirects=False)
assert con.execute("SELECT label FROM entity_types WHERE id=?",
                   (tid,)).fetchone()["label"] == "Sorcery"
dash = c.get("/world/1/admin").text
assert "/types/%d/edit" % tid in dash, "no edit affordance on World admin"
print("type rename keeps the key OK")
print("all type-sweep tests passed")
