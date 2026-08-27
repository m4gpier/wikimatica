"""Disambiguation blocks, scene-marked refine, fact management, variant/family groups."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import grouping
from wikimatica.app import app
from wikimatica.extraction import build_prompt, mark_scenes

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO entities (world_id, type, name, status, summary) VALUES "
            "(1, 'character', 'Julia', 'active', 'The original, full-sized.')")
con.execute("INSERT INTO entities (world_id, type, name, status, summary) VALUES "
            "(1, 'character', 'Pinklia', 'active', 'Pink fragment.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Henrek', 'active')")
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (2, 'Julia')")
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (1, 'Porak')")
con.execute("INSERT INTO notes (type, body, target_kind, target_id, created_at) VALUES "
            "('disambiguation', 'pink, half-height, woke in Burtcons lab', 'entity', 2, ?)",
            (time.time(),))
con.commit()

# --- #1 disambiguation block ---
text = "Julia paced the garden. Later, Julia split into three."
prompt = build_prompt(con, 1, "C36", text, False, story_id=1)
assert 'DISAMBIGUATION: the name "Julia"' in prompt, "block missing"
assert "pink, half-height, woke in Burtcons lab" in prompt
assert "The original, full-sized." in prompt
assert "attribute it to Julia" in prompt  # primary-name owner wins ambiguity
# No block when the shared name is absent from the text.
p2 = build_prompt(con, 1, "C1", "Henrek chopped wood alone.", False, story_id=1)
assert "DISAMBIGUATION" not in p2
print("disambiguation block OK")

# --- #2 scene marking ---
marked = mark_scenes("Scene A.\n\n...\n\nScene B.")
assert "--- SCENE 1 ---" in marked and "--- SCENE 2 ---" in marked
assert mark_scenes("No breaks here.") == "No breaks here."
prompt = build_prompt(con, 1, "C36", marked, False, focus=["Pinklia"], story_id=1)
assert "never carry an identity across a scene break" in prompt
print("scene marking OK")

# --- #3 fact management ---
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 25, 'C25', 'x')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(2, 1, 'Beheaded Utarou with bare hands.')")  # misattributed to Pinklia
con.commit()
fid = con.execute("SELECT id FROM facts").fetchone()["id"]
r = c.post(f"/world/1/fact/{fid}/move", data={"target_entity": "3"})
assert r.status_code in (200, 303)
assert con.execute("SELECT entity_id FROM facts WHERE id=?", (fid,)).fetchone()[
    "entity_id"] == 3
c.post(f"/world/1/fact/{fid}/status", data={"status": "obsolete"})
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "obsolete"
c.post(f"/world/1/fact/{fid}/status", data={"status": "canon"})
assert con.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()[
    "status"] == "canon"
print("fact management OK")

# --- #4 variant + family groups ---
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES "
            "(1, 3, 'family sister')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES "
            "(1, 2, 'family variant')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(3, 1, 'His surname is Porak, shared with Julia.')")
con.commit()
g = grouping.compute_groups(con, 1)
v = g["variants"]
assert len(v) == 1 and v[0]["label"] == "Julia variants", v
assert {m["name"] for m in v[0]["members"]} == {"Julia", "Pinklia"}, v
fam = g["families"]
assert len(fam) == 1, fam
assert fam[0]["label"] == "Porak family", fam
assert {m["name"] for m in fam[0]["members"]} == {"Julia", "Pinklia", "Henrek"}, fam
r = c.get("/world/1/wiki")
assert "Julia variants" in r.text and "Porak family" in r.text
r = c.get("/world/1/entity/2")
assert "Julia variants" in r.text  # categories footer
print("variant + family groups OK")
print("all complex-identity tests passed")
