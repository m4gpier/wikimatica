"""Custom entity types (add/use/delete) and the on-demand fact audit."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import extraction
import _fakecall as fakecall  # noqa: E402
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 1, 'C1', 'The Voidwyrm circles the moon.')")
con.commit()

# SPECIES IS A BUILT-IN KIND SINCE 2026-08-31, so it can no longer be added
# as a custom one - the route refuses a name that collides with the six, and
# this test used to prove custom types by adding exactly that word.
assert "species" in extraction.allowed_types(con, 1), "built in, before adding"
r = c.post("/world/1/types", data={"label": "Species", "color": "#AA22CC"},
           follow_redirects=False)
assert r.status_code == 303 and "taken%20or%20empty" in r.headers["location"],     "a custom type may not shadow a built-in kind"
assert not con.execute("SELECT 1 FROM entity_types").fetchone()

# Add a REAL custom type; it reaches allowed_types, the queue and the wiki.
r = c.post("/world/1/types", data={"label": "Vessel", "color": "#AA22CC"},
           follow_redirects=False)
assert r.status_code == 303
assert "vessel" in extraction.allowed_types(con, 1)

# Extraction accepts the custom type for new entities.
extraction.apply_extraction(con, 1, 1, 1, {
    "new_entities": [{"name": "Voidwyrm", "type": "vessel", "aliases": [],
                      "summary": "A moon-circling wyrm."}],
}, model="haiku")
row = con.execute("SELECT type, status FROM entities WHERE name='Voidwyrm'").fetchone()
assert row and row["type"] == "vessel", dict(row) if row else None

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
assert r.status_code == 200 and "--type-vessel: #AA22CC" in r.text, \
    "custom type color must be injected"
assert "Vessel" in r.text

# Delete is refused while used, allowed when empty.
tid = con.execute("SELECT id FROM entity_types WHERE key='vessel'").fetchone()["id"]
r = c.post(f"/world/1/types/{tid}/delete", follow_redirects=False)
assert con.execute("SELECT 1 FROM entity_types WHERE id=?", (tid,)).fetchone(), \
    "in-use type must survive deletion"
con.execute("UPDATE entities SET type='character' WHERE type='vessel'")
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

with fakecall.patched(fake_call):
    r = c.post(f"/world/1/entity/{eid}/audit", follow_redirects=False)
assert r.status_code == 303 and "1" in r.headers["location"], r.headers.get("location")
# A CONTRADICTION IS A RULING, so it goes where rulings go (plan §18.9,
# fault 4). The old audit wrote a `flags` row directly, which is a fifth way
# to decide something; it is a queue proposal now, and only `all` authority
# writes the flag instead.
prop = con.execute(
    "SELECT reason FROM proposals WHERE target_kind='fact' AND action='flag'"
).fetchone()
assert prop and "eye count conflict" in prop["reason"] \
    and "three eyes" in prop["reason"], prop and prop["reason"]

con.close()
print("custom types + audit OK")
