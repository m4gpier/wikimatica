"""Shared alias: 'Julia' is Julia's name AND Pinklia's alias; 'Pinklia' is
Pinklia's name AND (hypothetically) Julia's alias. Primary names must win."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import mentions, pages
from wikimatica.extraction import find_entity

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 1, 'C1', 'Julia slept while Pinklia fought. Julia dreamed.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")     # id 1
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Pinklia', 'active')")   # id 2
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (2, 'Julia')")   # shared!
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (1, 'Bluelia')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Utarou', 'active')")    # id 3, page to linkify
con.commit()

# find_entity: primary name owner wins regardless of insertion order.
assert find_entity(con, 1, "Julia") == 1
assert find_entity(con, 1, "Pinklia") == 2
assert find_entity(con, 1, "Bluelia") == 1

# Mentions: one occurrence, one entity (2026-12-19). 'Julia' is Julia's NAME,
# so both go to her; Pinklia holding it as an alias is credited with neither.
mentions.reindex_world(con, 1)
julia = con.execute("SELECT SUM(count) n FROM mentions WHERE entity_id=1").fetchone()["n"]
pink = con.execute("SELECT SUM(count) n FROM mentions WHERE entity_id=2").fetchone()["n"]
assert julia == 2, julia   # two 'Julia' occurrences
assert pink == 1, pink     # 'Pinklia' once

# Linkify on a third entity's page: 'Julia' links to Julia (id 1), not Pinklia.
out = pages.linkify(con, 1, "<p>Julia and Pinklia argued.</p>", exclude_id=3)
assert 'entity/1">Julia</a>' in out, out
assert 'entity/2">Pinklia</a>' in out, out
print("shared-alias handling OK: name-owner wins resolution and the count")
