"""The show-all-facts switch on Search, its ⋯ quick-edit, and the Stats tiles."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name, tone) VALUES ('W', 'comedic')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'One', 'text', 'h1')")
con.execute("INSERT INTO entities (world_id, type, name, status) "
            "VALUES (1, 'character', 'Utarou', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) "
            "VALUES (1, 'location', 'Porton', 'active')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) "
            "VALUES (1, 1, 'Slays a dire moth')")
con.execute("INSERT INTO facts (entity_id, statement) "
            "VALUES (2, 'Founded on a salt marsh')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) "
            "VALUES (1, 1, 'Old lie', 'obsolete')")
# A notes-style supplemental source: its facts must NOT read as "Ch N".
con.execute("INSERT INTO stories (world_id, name, ord, timeline) "
            "VALUES (1, 'Notes', 9, 'supplemental')")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (2, 'Lore', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, text, content_hash) "
            "VALUES (2, 1, 'note text', 'h2')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) "
            "VALUES (1, 2, 'Prefers marsh tea')")
con.commit()

# Plain search page offers the switch (count matches the stats tile filter).
r = c.get("/world/1/search")
assert "show all facts (3)" in r.text
assert "fx-list" not in r.text

# Open: every canon fact (and only canon), entity/source refs, ⋯ edit drawer.
r = c.get("/world/1/search?facts=1")
assert r.status_code == 200
assert "Slays a dire moth" in r.text
assert "Founded on a salt marsh" in r.text
assert "Old lie" not in r.text
assert "/world/1/entity/1" in r.text
assert 'data-chlabel="Ch 1"' in r.text
assert 'data-chlabel="no source"' in r.text
assert 'data-chlabel="Lore"' in r.text     # supplemental facts never say "Ch N"
assert 'data-fid="1"' in r.text
assert "fx-drawer" in r.text
# THE PICKER, NOT A TYPE-AHEAD (plan 9.4, converted for P6b). These two were
# free text against a datalist, which the plan names by hand as one of the
# things that go: a typo failed with "No entity called X", two entities
# sharing a name could not be told apart, and the page shipped the whole cast
# and every chapter label to the browser to resolve one of them. The picker
# hands back an ID, so there is nothing to resolve and nothing to mistype.
assert 'data-name="fx_owner"' in r.text and 'data-kind="entity"' in r.text
assert 'data-name="fx_src"' in r.text and 'data-kind="chapter"' in r.text
assert "<datalist" not in r.text, "the datalists must be gone, not hidden"
assert "FX_ENTS" not in r.text, \
    "and so must the name-to-id maps the page used to carry"
assert "auth-badge" in r.text     # authority cycles from the drawer
assert "hide the full fact list" in r.text
assert "search-mid" in r.text   # bar stays centered with the list open
print("facts switch: canon-only rows with refs + drawers OK")

# The old /facts URL redirects into the switch.
r = c.get("/world/1/facts", follow_redirects=False)
assert r.status_code == 303 and r.headers["location"] == "/world/1/search?facts=1"

# The ⋯ endpoints the drawer calls: JSON edit, obsolete drops it from the list.
r = c.post("/world/1/fact/1/edit", data={"statement": "Slays TWO dire moths"},
           headers={"accept": "application/json"})
assert r.json()["ok"]
c.post("/world/1/fact/2/status", data={"status": "obsolete"})
r = c.get("/world/1/search?facts=1")
assert "Slays TWO dire moths" in r.text
assert "Founded on a salt marsh" not in r.text
print("drawer endpoints: edit + obsolete round-trip OK")

# Full editor: move owner + clear chapter in one save; bad chapter refused;
# statement-only posts (the Records tab) leave chapter and owner untouched.
r = c.post("/world/1/fact/1/edit",
           data={"statement": "Slays TWO dire moths", "chapter_ordinal": "clear",
                 "target_entity": "2"},
           headers={"accept": "application/json"})
d = r.json()
assert d["ok"] and d["entity_name"] == "Porton" and d["ch_ordinal"] is None
assert d["source_label"] is None
assert d["authority"] in ("ai", "semi", "authorial") and d["auth_label"]
row = con.execute("SELECT entity_id, chapter_id FROM facts WHERE id=1").fetchone()
assert row["entity_id"] == 2 and row["chapter_id"] is None
r = c.post("/world/1/fact/1/edit",
           data={"statement": "Slays TWO dire moths", "chapter_ordinal": "42"},
           headers={"accept": "application/json"})
assert not r.json()["ok"] and "42" in r.json()["detail"]
r = c.post("/world/1/fact/1/edit", data={"statement": "Slays three moths"},
           headers={"accept": "application/json"})
assert r.json()["ok"]
row = con.execute("SELECT entity_id, chapter_id FROM facts WHERE id=1").fetchone()
assert row["entity_id"] == 2 and row["chapter_id"] is None
# The drawer's source picker posts a chapter id; a supplemental chapter
# comes back with its generic label. Bad ids and cross-world ids refused.
r = c.post("/world/1/fact/1/edit",
           data={"statement": "Slays three moths", "chapter_id": "2"},
           headers={"accept": "application/json"})
d = r.json()
assert d["ok"] and d["source_label"] == "Lore" and d["ch_ordinal"] == 1
r = c.post("/world/1/fact/1/edit",
           data={"statement": "Slays three moths", "chapter_id": "77"},
           headers={"accept": "application/json"})
assert not r.json()["ok"]
r = c.post("/world/1/fact/1/edit",
           data={"statement": "Slays three moths", "chapter_id": "clear"},
           headers={"accept": "application/json"})
assert r.json()["ok"] and r.json()["source_label"] is None
print("full fact editor: owner/source round-trip OK")

# Stats tiles link out: chapters, browse, facts switch.
r = c.get("/world/1/stats")
assert 'href="/world/1/search?facts=1"' in r.text
assert 'href="/world/1/chapters"' in r.text
assert 'href="/world/1/wiki"' in r.text
print("stats tiles link to lists OK")

# The dashboard's canon-facts tile opens the list too, not bare search.
r = c.get("/world/1")
assert 'href="/world/1/search?facts=1"' in r.text
print("dashboard facts tile opens the list OK")
