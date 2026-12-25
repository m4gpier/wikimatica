"""Relationship consolidation, now its own focused call in the consolidate
pass rather than a fourth job bolted onto the article prompt. The writing pass
no longer touches relationships or facts at all; only the summary and clarifier
come back from it."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from unittest.mock import patch

from wikimatica import consolidate, pages

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
for name in ("Julia", "Utarou", "May"):
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
                "(1, 'character', ?, 'active')", (name,))
# The Julia mess: five Utarou relationships with different types.
for t in ("ally", "enemy", "family", "other", "romantic"):
    con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (1, 2, ?)", (t,))
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'Julia is chronically ill.')")
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'Julia was fully healed.')")
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'Julia has blue eyes.')")
con.commit()

e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
ctx = pages._entity_context(con, 1)
ill_id = next(f["id"] for f in ctx["facts"] if "ill" in f["statement"])

def rels_reply(payload):
    def _f(prompt, model, timeout=600, **kwargs):
        return ({"relationships": payload},
                {"input_tokens": 1, "output_tokens": 1, "log_name": None})
    return _f


with fakecall.patched(side_effect=rels_reply([
        {"with": "Utarou", "type": "romantic",
         "note": "complicated, formerly research subject", "direction": "outgoing"},
        {"with": "May", "type": "ally", "note": ""},   # no direction -> undirected
        {"with": "Nobody Known", "type": "enemy", "note": "should be skipped"}])):
    consolidate.rebuild_relationships(con, None, e, "m", False)
# The summary is the WRITING pass's business now, not consolidation's.
pages._apply_page_meta(con, e, ctx, {"summary": "Slime girl, formerly a dying shut-in."})

rels = [dict(r) for r in con.execute(
    "SELECT entity_a, entity_b, type, note, directed_from FROM relationships").fetchall()]
assert len(rels) == 2, rels
assert {"entity_a": 1, "entity_b": 2, "type": "romantic",
        "note": "complicated, formerly research subject",
        "directed_from": 1} in rels, rels  # outgoing from Julia (entity 1)
may_rel = next(r for r in rels if r["type"] == "ally")
assert may_rel["directed_from"] is None, "missing direction must stay undirected"

# Incoming and junk directions handled.
with fakecall.patched(side_effect=rels_reply([
        {"with": "Utarou", "type": "rival", "direction": "incoming"},
        {"with": "May", "type": "ally", "direction": "sideways??"}])):
    consolidate.rebuild_relationships(con, None, e, "m", False)
rels2 = {r["type"]: r for r in (dict(x) for x in con.execute(
    "SELECT type, directed_from FROM relationships").fetchall())}
assert rels2["rival"]["directed_from"] == 2, rels2   # Utarou drives it
assert rels2["ally"]["directed_from"] is None, rels2  # junk -> undirected
assert con.execute("SELECT summary FROM entities WHERE id=1").fetchone()["summary"] == \
    "Slime girl, formerly a dying shut-in."
# Consolidating relationships must never touch the facts. Retiring one is the
# dedup judge's job and it only ever files a Queue proposal.
assert con.execute("SELECT status FROM facts WHERE id=?", (ill_id,)).fetchone()[
    "status"] == "canon", "a relationship pass must not retire facts"
assert con.execute("SELECT COUNT(*) n FROM facts WHERE status='canon'").fetchone()["n"] == 3
print("relationship consolidation OK: 5 Utarou rels -> 1, unknown skipped, "
      "directions honoured, summary updated, no fact touched")

# --- an omission must not delete: the model forgetting is not evidence -------
# The rebuild used to DELETE every ai row and re-insert whatever came back, so
# a relationship the model failed to mention was destroyed. That silently
# removed the most important connection in a protagonist's story while sixteen
# of his facts still described it. (Entity 1 here is Julia; Greylia is the
# counterpart her facts keep naming.)
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Greylia', 'active')")
GREY = con.execute("SELECT id FROM entities WHERE name='Greylia'").fetchone()["id"]
con.execute("INSERT INTO facts (entity_id, statement) VALUES "
            "(1, 'Greylia was transformed by Julia and it changed everything.')")
con.execute("INSERT INTO facts (entity_id, statement) VALUES "
            "(1, 'Julia banked XP for years before Greylia converted it.')")
con.commit()

with fakecall.patched(side_effect=rels_reply([
        {"with": "Greylia", "type": "ally", "note": "made her what she is"},
        {"with": "Utarou", "type": "romantic"}])):
    consolidate.rebuild_relationships(con, None, e, "m", False)
assert con.execute("SELECT COUNT(*) n FROM relationships WHERE entity_a=? OR entity_b=?",
                   (GREY, GREY)).fetchone()["n"] == 1, "the Greylia row should exist"

with fakecall.patched(side_effect=rels_reply([
        {"with": "Utarou", "type": "romantic"}])):     # Greylia simply omitted
    consolidate.rebuild_relationships(con, None, e, "m", False)
assert con.execute("SELECT COUNT(*) n FROM relationships WHERE entity_a=? OR entity_b=?",
                   (GREY, GREY)).fetchone()["n"] == 1,     "an omitted relationship the FACTS still support must survive"

# A row nothing in the record supports is still cleaned up on omission.
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Nobody Relevant', 'active')")
GHOST = con.execute("SELECT id FROM entities WHERE name='Nobody Relevant'").fetchone()["id"]
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (?, ?, 'ally')",
            (min(1, GHOST), max(1, GHOST)))
con.commit()
with fakecall.patched(side_effect=rels_reply([
        {"with": "Utarou", "type": "romantic"}])):
    consolidate.rebuild_relationships(con, None, e, "m", False)
assert con.execute("SELECT COUNT(*) n FROM relationships WHERE entity_a=? OR entity_b=?",
                   (GHOST, GHOST)).fetchone()["n"] == 0,     "a row no fact mentions is still removable"

# The model is HANDED the entities the facts name, so it answers a checklist
# rather than recalling from nothing.
assert consolidate.named_in_facts(con, 1, 1).get(GREY, 0) >= 2
print("relationship rebuild: omission cannot delete what the facts support OK")
