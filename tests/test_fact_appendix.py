"""Categorized fact appendix on prose pages."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 23, 'C', 'x')")
for n in ("Julia", "May"):
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
                "(1, 'character', ?, 'active')", (n,))
facts = [
    "Julia unlocked the Tier 4 skill Total Cellular Control.",   # Abilities
    "Julia has pink slime hair and a fluid body.",               # Appearance
    "Julia's surname is Porak.",                                 # Background
    "Julia trusts Utarou completely.",                           # Beliefs
    "Julia smashed the goblin and defended Dryholm.",            # Deeds
    "Julia received a recipe from May.",                         # People & dealings
    "Julia hums quietly.",                                       # Miscellaneous
]
for s in facts:
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES (1, 1, ?)", (s,))
con.commit()

groups = pages.fact_appendix(con, 1, 1)
names = [g["category"] for g in groups]
print("categories:", names)
expected = ["Abilities & powers", "Appearance & physiology", "Background & identity",
            "Beliefs & goals", "Deeds & events", "People & dealings", "Miscellaneous"]
assert names == expected, names
people = next(g for g in groups if g["category"] == "People & dealings")
assert "entity/2" in people["facts"][0]["html"], "May must be linked in the appendix"

# Appendix renders on prose pages, not stubs.
r = c.get("/world/1/entity/1")
assert "<h2>Fact appendix" not in r.text, "stub pages must not get the fact appendix"
pages.save_page(con, 1, "<h2>Overview</h2><p>Julia.</p>", "prose", "sonnet")
r = c.get("/world/1/entity/1")
assert "<h2>Fact appendix" in r.text
assert "Abilities &amp; powers" in r.text and "(Ch 23)" in r.text
print("fact appendix OK")
