"""Automatic grouping: faction affiliations and co-occurrence cast clusters."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import grouping

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
names = [("Utarou", "character"), ("Henrek", "character"), ("Julia", "character"),
         ("Adam", "character"), ("Vicar", "character"), ("Loner", "character"),
         ("The Church", "faction")]
for n, t in names:
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES (1, ?, ?, 'active')",
                (t, n))
# ids: 1 Utarou, 2 Henrek, 3 Julia, 4 Adam, 5 Vicar, 6 Loner, 7 Church
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (4, 7, 'member')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (5, 7, 'member')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (1, 3, 'ally')")
# Co-occurrence: Utarou+Henrek share 4 chapters; Loner shares nothing.
for ch in range(1, 5):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, ?, '', '')",
                (ch,))
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, ?, 5)", (ch,))
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (2, ?, 2)", (ch,))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (6, 1, 1)")
con.commit()

g = grouping.compute_groups(con, 1)
aff = g["affiliations"]
assert len(aff) == 1 and aff[0]["name"] == "The Church", aff
assert {m["name"] for m in aff[0]["members"]} == {"Adam", "Vicar"}, aff

clusters = g["clusters"]
assert len(clusters) == 1, clusters
members = {m["name"] for m in clusters[0]["members"]}
# Utarou-Julia via relationship, Utarou-Henrek via 4 shared chapters.
assert members == {"Utarou", "Henrek", "Julia"}, members
assert clusters[0]["label"].startswith("Cast around Utarou"), clusters[0]["label"]
assert "Loner" not in members
print("grouping OK:", aff[0]["name"], "->", sorted(m["name"] for m in aff[0]["members"]),
      "|", clusters[0]["label"], "->", sorted(members))
