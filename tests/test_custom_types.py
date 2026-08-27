"""Custom entity types (add/use/delete) and the on-demand fact audit."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import extraction
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 1, 'C1', 'The Voidwyrm circles the moon.')")
con.commit()

# Add a custom type; it reaches allowed_types, the queue, and the wiki page.
r = c.post("/world/1/types", data={"label": "Species", "color": "#AA22CC"},
           follow_redirects=False)
assert r.status_code == 303
assert "species" in extraction.allowed_types(con, 1)

# Extraction accepts the custom type for new entities.
extraction.apply_extraction(con, 1, 1, 1, {
    "new_entities": [{"name": "Voidwyrm", "type": "species", "aliases": [],
                      "summary": "A moon-circling wyrm."}],
}, model="haiku")
row = con.execute("SELECT type, status FROM entities WHERE name='Voidwyrm'").fetchone()
assert row and row["type"] == "species", dict(row) if row else None

# Unknown types still coerce to character.
extraction.apply_extraction(con, 1, 1, 1, {
    "new_entities": [{"name": "Blorb", "type": "nonsense", "aliases": [],
                      "summary": "?"}],
}, model="haiku")
assert con.execute("SELECT type FROM entities WHERE name='Blorb'").fetchone()[
    "type"] == "character"

# The custom color reaches pages as a CSS variable.
con.execute("UPDATE entities SET status='active' WHERE name='Voidwyrm'")
con.commit()
r = c.get("/world/1/wiki")
assert r.status_code == 200 and "--type-species: #AA22CC" in r.text, \
    "custom type color must be injected"
assert "Species" in r.text

# Delete is refused while used, allowed when empty.
tid = con.execute("SELECT id FROM entity_types WHERE key='species'").fetchone()["id"]
r = c.post(f"/world/1/types/{tid}/delete", follow_redirects=False)
assert con.execute("SELECT 1 FROM entity_types WHERE id=?", (tid,)).fetchone(), \
    "in-use type must survive deletion"
con.execute("UPDATE entities SET type='character' WHERE type='species'")
con.commit()
c.post(f"/world/1/types/{tid}/delete", follow_redirects=False)
assert not con.execute("SELECT 1 FROM entity_types WHERE id=?", (tid,)).fetchone()

# --- audit: contradictions become flags; consistent facts don't.
eid = con.execute("SELECT id FROM entities WHERE name='Voidwyrm'").fetchone()["id"]
f1 = con.execute("INSERT INTO facts (entity_id, chapter_id, statement) "
                 "VALUES (?, 1, 'The Voidwyrm has three eyes.')", (eid,)).lastrowid
f2 = con.execute("INSERT INTO facts (entity_id, chapter_id, statement) "
                 "VALUES (?, 1, 'The Voidwyrm is eyeless.')", (eid,)).lastrowid
con.commit()

def fake_call(prompt, model, timeout=600, run_id=None, task=None):
    return ([{"a": f1, "b": f2, "why": "eye count conflict"}],
            {"input_tokens": 10, "output_tokens": 5})

with patch("wikimatica.ai.call_json", side_effect=fake_call):
    r = c.post(f"/world/1/entity/{eid}/audit", follow_redirects=False)
assert r.status_code == 303 and "1" in r.headers["location"], r.headers.get("location")
flag = con.execute("SELECT detail FROM flags WHERE kind='audit'").fetchone()
assert flag and "eye count conflict" in flag["detail"] \
    and "three eyes" in flag["detail"], flag and flag["detail"]

con.close()
print("custom types + audit OK")
