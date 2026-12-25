"""Fuzzy duplicate hints on new-entity proposals, and JSON repair regression."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app
from wikimatica.ai import _extract_json
from wikimatica.extraction import apply_extraction, similar_entity

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'Avoisan Church', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Potlia', 'active')")
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES "
            "(2, 'the pot fragment', 1)")
con.commit()

# Fuzzy: misspelled faction, alias-contained name, unrelated name.
assert similar_entity(con, 1, "Aviosian Church") == 1
assert similar_entity(con, 1, "Pot Fragment") == 2   # contained in alias
assert similar_entity(con, 1, "Rufus") is None

# Extraction wires the hint onto the pending entity.
apply_extraction(con, 1, 1, None, {"new_entities": [
    {"name": "Aviotican Church", "type": "faction", "aliases": [],
     "summary": "Probably the same church, spelled wrong."},
    {"name": "Grumbold", "type": "character", "aliases": [], "summary": "A dwarf."},
]}, "haiku")
hint = con.execute("SELECT dup_hint_entity_id FROM entities WHERE name='Aviotican Church'"
                   ).fetchone()["dup_hint_entity_id"]
assert hint == 1, hint
assert con.execute("SELECT dup_hint_entity_id FROM entities WHERE name='Grumbold'"
                   ).fetchone()["dup_hint_entity_id"] is None

# Queue shows the hint, and the merge button carries it so the shared dialog
# preselects the target (the flat per-card <select> is gone).
r = c.get("/world/1/queue/classic")
assert "possibly Avoisan Church" in r.text
assert 'data-hint="1"' in r.text, "merge preselect hint missing"

# JSON repair: unescaped quotes inside a long string value.
broken = ('{"article_html": "<p>He called her "the new Julia," and she '
          'laughed "twice" that day.</p>", "summary": "ok"}')
data = _extract_json(broken)
assert data and "the new Julia" in data["article_html"] and data["summary"] == "ok", data
print("dup hints + JSON repair OK")
