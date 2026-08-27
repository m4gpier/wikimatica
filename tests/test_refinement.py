"""The prose pass's structured refinement: relationships consolidated,
summary updated, duplicate facts marked obsolete."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import pages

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

pages._apply_refinement(con, e, ctx, {
    "summary": "Slime girl, formerly a dying shut-in.",
    "relationships": [
        {"with": "Utarou", "type": "romantic", "note": "complicated, formerly research subject",
         "direction": "outgoing"},
        {"with": "May", "type": "ally", "note": ""},  # no direction -> undirected
        {"with": "Nobody Known", "type": "enemy", "note": "should be skipped"},
    ],
    "obsolete_fact_ids": [ill_id, 999999],
})

rels = [dict(r) for r in con.execute(
    "SELECT entity_a, entity_b, type, note, directed_from FROM relationships").fetchall()]
assert len(rels) == 2, rels
assert {"entity_a": 1, "entity_b": 2, "type": "romantic",
        "note": "complicated, formerly research subject",
        "directed_from": 1} in rels, rels  # outgoing from Julia (entity 1)
may_rel = next(r for r in rels if r["type"] == "ally")
assert may_rel["directed_from"] is None, "missing direction must stay undirected"

# Incoming and junk directions handled.
pages._apply_refinement(con, e, ctx, {"relationships": [
    {"with": "Utarou", "type": "rival", "direction": "incoming"},
    {"with": "May", "type": "ally", "direction": "sideways??"},
]})
rels2 = {r["type"]: r for r in (dict(x) for x in con.execute(
    "SELECT type, directed_from FROM relationships").fetchall())}
assert rels2["rival"]["directed_from"] == 2, rels2   # Utarou drives it
assert rels2["ally"]["directed_from"] is None, rels2  # junk -> undirected
assert con.execute("SELECT summary FROM entities WHERE id=1").fetchone()["summary"] == \
    "Slime girl, formerly a dying shut-in."
assert con.execute("SELECT status FROM facts WHERE id=?", (ill_id,)).fetchone()[
    "status"] == "obsolete"
assert con.execute("SELECT COUNT(*) n FROM facts WHERE status='canon'").fetchone()["n"] == 2
print("refinement apply OK: 5 Utarou rels -> 1 consolidated, unknown skipped, "
      "superseded fact obsoleted, summary updated")
