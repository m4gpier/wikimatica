"""Split workspace, per-section article editing, proposals queue round-trip,
authority badges endpoint."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import authority, pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 41, 'C41', 'Pinklia squealed. Bluelia sulked. Julia watched.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Watcher', 'active')")
for s in ("Pinklia smashed the goblin.", "Bluelia sulks in corners.",
          "Julia caught an arrow."):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES (1, 1, ?)",
                (s,))
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (1, 2, 'rival')")
con.commit()

# --- split workspace: page renders; apply creates two entities, deals facts,
# rewires the relationship, and the source keeps its own fact.
r = c.get("/world/1/entity/1/split")
assert r.status_code == 200 and "Deal out the facts" in r.text
fids = {r_["statement"]: r_["id"] for r_ in con.execute(
    "SELECT id, statement FROM facts").fetchall()}
rel_id = con.execute("SELECT id FROM relationships").fetchone()["id"]
r = c.post("/world/1/entity/1/split", data={
    "new_name_0": "Pinklia", "new_type_0": "character", "new_aliases_0": "Pink Slime",
    "new_name_1": "Bluelia", "new_type_1": "character", "new_aliases_1": "",
    f"fact_assign_{fids['Pinklia smashed the goblin.']}": "0",
    f"fact_assign_{fids['Bluelia sulks in corners.']}": "1",
    f"fact_assign_{fids['Julia caught an arrow.']}": "",
    f"rel_assign_{rel_id}": "0",
}, follow_redirects=False)
assert r.status_code == 303, r.status_code
pink = con.execute("SELECT id, authority FROM entities WHERE name='Pinklia'").fetchone()
blue = con.execute("SELECT id FROM entities WHERE name='Bluelia'").fetchone()
assert pink and blue
assert pink["authority"] == "authorial", "author-created entities use the default"
owner = {s: con.execute("SELECT entity_id FROM facts WHERE id=?",
                        (fids[s],)).fetchone()["entity_id"] for s in fids}
assert owner["Pinklia smashed the goblin."] == pink["id"]
assert owner["Bluelia sulks in corners."] == blue["id"]
assert owner["Julia caught an arrow."] == 1
rel = con.execute("SELECT entity_a, entity_b FROM relationships WHERE id=?",
                  (rel_id,)).fetchone()
assert pink["id"] in (rel["entity_a"], rel["entity_b"]) and \
    1 not in (rel["entity_a"], rel["entity_b"])
assert con.execute("SELECT SUM(count) n FROM mentions WHERE entity_id=?",
                   (pink["id"],)).fetchone()["n"] >= 1, "mentions reindexed"

# --- section editor: splice one section, page becomes manual, others intact.
body = ("<p>Julia leads the trio.</p>"
        "<h2>History</h2><p>Found in a dungeon.</p>"
        "<h2>Powers</h2><p>Splits into colors.</p>")
pages.save_page(con, 1, body, "prose", "sonnet")
r = c.post("/world/1/entity/1/section",
           data={"section_index": "1",
                 "html_body": "<h2>History</h2><p>Found in the OLD dungeon.</p>"
                              "<script>alert(1)</script>"},
           headers={"accept": "application/json"})
assert r.status_code == 200 and r.json()["ok"], r.text
row = con.execute("SELECT html, kind, prior_html FROM pages WHERE entity_id=1").fetchone()
assert row["kind"] == "manual"
assert "OLD dungeon" in row["html"] and "Splits into colors" in row["html"] \
    and "Julia leads the trio" in row["html"]
assert "<script>" not in row["html"], "sanitizer must strip script tags"
assert "Found in a dungeon" in row["prior_html"], "prior version kept"
# Lead edit (index 0) and an out-of-range index.
r = c.post("/world/1/entity/1/section",
           data={"section_index": "0", "html_body": "<p>Julia leads the TRIO.</p>"},
           headers={"accept": "application/json"})
assert r.json()["ok"]
r = c.post("/world/1/entity/1/section",
           data={"section_index": "9", "html_body": "<p>x</p>"},
           headers={"accept": "application/json"})
assert r.status_code == 400

# --- authority cycle endpoint + proposal accept/reject round trip.
fid = fids["Julia caught an arrow."]
r = c.post("/world/1/authority", data={"kind": "fact", "item_id": str(fid), "value": ""},
           headers={"accept": "application/json"})
assert r.json()["authority"] == "semi", r.json()
authority.propose(con, 1, "fact", fid, "obsolete", reason="test")
con.commit()
r = c.get("/world/1/queue")
assert "Proposed updates" in r.text and "Julia caught an arrow." in r.text
pid = con.execute("SELECT id FROM proposals WHERE status='pending'").fetchone()["id"]
r = c.post(f"/world/1/proposals/{pid}", data={"action": "reject"},
           follow_redirects=False)
assert con.execute("SELECT status FROM proposals WHERE id=?", (pid,)).fetchone()[
    "status"] == "rejected"
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "canon"
authority.propose(con, 1, "fact", fid, "obsolete", reason="again")
con.commit()
pid = con.execute("SELECT id FROM proposals WHERE status='pending'").fetchone()["id"]
c.post(f"/world/1/proposals/{pid}", data={"action": "accept"}, follow_redirects=False)
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "obsolete", "accepted proposal applies"

con.close()
print("split workspace, section editor, proposals, badges OK")
