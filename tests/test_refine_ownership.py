"""Refine's ownership stage: name-clusters, authority-gated fact moves (the
Julia / split-off problem), the 'move' proposal in the Queue, the per-entity
refine launcher in Author Tools, and the run modal's verbose log."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: the refine it books runs for
# real on a background thread.
import _offline  # noqa: E402,F401
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import authority, extraction
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
for i in range(1, 4):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'Julia laughed. The pink one giggled.', ?)",
                (i, f"Ch{i}", f"h{i}"))


def entity(name, summary=""):
    con.execute("INSERT INTO entities (world_id, type, name, status, summary, "
                "created_at) VALUES (1, 'character', ?, 'active', ?, ?)",
                (name, summary, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


julia = entity("Julia", "Henrek's chronically ill sister.")
pinklia = entity("Pinklia", "Pink slime version of Julia.")
bluelia = entity("Bluelia", "Blue slime version of Julia.")
henrek = entity("Henrek", "Julia's brother.")
# Julia still answers to the split-off names; Pinklia has her own alias.
for alias in ("Pinklia", "Bluelia"):
    con.execute("INSERT INTO aliases (entity_id, alias) VALUES (?, ?)", (julia, alias))
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'Pink Julia', 1)",
            (pinklia,))


def fact(eid, statement, auth="ai"):
    con.execute("INSERT INTO facts (entity_id, statement, authority, created_at) "
                "VALUES (?, ?, ?, ?)", (eid, statement, auth, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


f_ai = fact(julia, "Turned into a pink slime and giggles at everything.")
f_semi = fact(julia, "Absorbed a healing potion meant for the blue one.", "semi")
f_lock = fact(julia, "Was born in Dryholm before the transformation.", "authorial")
f_dup = fact(julia, "Loves strawberry jam and sweet things very much.")
f_out = fact(julia, "Once borrowed a sword from the armory.")
fact(pinklia, "Loves strawberry jam and sweet things.")   # f_dup's twin
con.commit()

# --- name_cluster: shared aliases pull the split-offs together, transitively ---
cluster = extraction.name_cluster(con, 1, pinklia)
assert set(cluster) == {julia, pinklia, bluelia}, cluster
assert extraction.name_cluster(con, 1, henrek) == [henrek]
print("name cluster OK")

# --- the ownership stage: authority gates every ruled move ---
MOVES = {"moves": [
    {"fact_id": f_ai, "to": "Pinklia", "why": "the pink slime is Pinklia"},
    {"fact_id": f_semi, "to": "Bluelia", "why": "it happened to the blue one"},
    {"fact_id": f_lock, "to": "Pinklia", "why": "transformation backstory"},
    {"fact_id": f_dup, "to": "Pinklia", "why": "her jam habit"},
    {"fact_id": f_out, "to": "Henrek", "why": "outside the cluster"},
    {"fact_id": 99999, "to": "Pinklia", "why": "no such fact"},
]}
with fakecall.patched(
           return_value=(MOVES, {"input_tokens": 10, "output_tokens": 5})):
    own = extraction.redistribute_facts(con, None, 1, ["Pinklia"], "m", False)

assert (own["moved"], own["proposed"], own["flagged"], own["skipped"]) == (1, 1, 1, 1), own
assert len(own["clusters"]) == 1 and "Julia" in own["clusters"][0]["label"]
owner = lambda fid: con.execute(  # noqa: E731
    "SELECT entity_id FROM facts WHERE id=?", (fid,)).fetchone()["entity_id"]
assert owner(f_ai) == pinklia, "ai fact moves directly"
assert owner(f_semi) == julia, "guarded fact stays until the proposal is ruled on"
assert owner(f_lock) == julia and owner(f_dup) == julia and owner(f_out) == julia
flag = con.execute("SELECT detail FROM flags WHERE kind='curated-fact' "
                   "AND entity_id=?", (julia,)).fetchone()
assert flag and "belongs to Pinklia" in flag["detail"], flag
print("ownership stage authority gates OK")

# --- the guarded move is a Queue proposal; accepting it moves the fact ---
props = authority.pending(con, 1)
mv = next(p for p in props if p["action"] == "move")
assert mv["target_label"] == "Julia" and mv["proposed"] == "belongs to Bluelia", mv
page = c.get("/world/1/queue/classic").text
assert "move fact" in page and "belongs to Bluelia" in page
assert authority.resolve(con, mv["id"], ruling="accept") == "Proposal accepted."
assert owner(f_semi) == bluelia
# A move whose destination has since vanished rejects instead of applying.
f_semi2 = fact(julia, "Kept a diary of the grey one's rampages.", "semi")
con.commit()
authority.propose(con, 1, "fact", f_semi2, "move", proposed="424242", reason="x")
con.commit()
gone = next(p for p in authority.pending(con, 1) if p["action"] == "move")
assert gone["proposed"] == "belongs to a deleted entity"
assert "no longer exists" in authority.resolve(con, gone["id"], ruling="accept")
assert owner(f_semi2) == julia
print("move proposals in the Queue OK")

# --- per-entity refine launcher: JSON contract for the run modal ---
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, 1, 9)",
            (pinklia,))
con.commit()
captured = {}


def fake_start(kind, model, world_id, items, overridden,
               target_entities=None, **kw):
    captured.update(kind=kind, model=model, items=items,
                    targets=target_entities)
    return 77


r = c.post("/world/1/entity/%d/refine" % pinklia,
           data={"model": "m"}, headers={"Accept": "application/json"})
# REFINE IS BACK ONLINE (plan §18.10). `web.REFINE_OFFLINE` was never
# about the feature -- it shut the LEGACY write door, which files facts
# with no citation. The per-entity button now runs the rebuilt path,
# where every fact goes through `intake` anchored and scored, so it
# books a run instead of refusing.
assert r.status_code == 200 and r.json().get("run_id"), r.text

# The button books a REFINE now, not a legacy run, so patch what it calls.
booked = {}


def fake_refine(world_id, model, **kw):
    booked.update(kw)
    booked["world_id"] = world_id
    return 77


with patch("wikimatica.runner.start_refine", side_effect=fake_refine):
    r = c.post("/world/1/entity/%d/refine" % pinklia,
               data={"model": "m"}, headers={"Accept": "application/json"})
assert r.status_code == 200 and r.json()["run_id"] == 77, r.text
assert booked["selection"]["entities"] == [pinklia], booked["selection"]
assert booked["mode"] == ("reread",)

# No mentions yet → a real error in the modal, not a silent empty run.
with patch("wikimatica.web.REFINE_OFFLINE", False):
    r = c.post("/world/1/entity/%d/refine" % henrek,
               data={"model": "m"}, headers={"Accept": "application/json"})
assert r.status_code == 409 and "scan first" in r.json()["error"], r.text
print("entity-page refine launcher OK")

# --- the page carries the launcher; the modal renders the verbose log ---
epage = c.get("/world/1/entity/%d" % pinklia).text
assert 'id="tool-refine"' in epage
assert "/world/1/entity/%d/refine" % pinklia in epage
assert "d.log || []" in epage, "run modal must render the rolling log"
assert "the log above has each error" in epage, "partial failures must surface"
print("author tools + modal markup OK")

print("all refine-ownership tests passed")
