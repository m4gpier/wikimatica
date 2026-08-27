"""Merge test on an isolated database: The Church folds into Aviosian Church."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

import time

from wikimatica import mentions

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 1, 'C1', 'The Church rose. The Aviosian Church ruled. Mira prayed.')")
con.execute("INSERT INTO entities (world_id, type, name, status, summary) "
            "VALUES (1, 'faction', 'Aviosian Church', 'active', 'The faith.')")
con.execute("INSERT INTO entities (world_id, type, name, status, summary) "
            "VALUES (1, 'faction', 'The Church', 'active', 'Duplicate.')")
con.execute("INSERT INTO entities (world_id, type, name, status) "
            "VALUES (1, 'character', 'Mira', 'active')")
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (2, 'the holy order')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES (2, 1, 'It rules.')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (2, 3, 'member')")
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (1, 2, 'same')")
con.execute("INSERT INTO notes (type, body, target_kind, target_id, created_at) "
            "VALUES ('intent', 'secretly evil', 'entity', 2, ?)", (time.time(),))
con.commit()

# The modern referencers that used to break merge with FK errors:
con.execute("INSERT INTO groups (world_id, name, kind, auto_key) VALUES "
            "(1, 'The Faith', 'affiliation', 'affiliation:1')")
gid = con.execute("SELECT id FROM groups").fetchone()["id"]
con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (?, 2)", (gid,))
con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (?, 1)", (gid,))
con.execute("UPDATE relationships SET directed_from=2 WHERE entity_a=2 AND entity_b=3")
con.execute("INSERT INTO entities (world_id, type, name, status, dup_hint_entity_id) "
            "VALUES (1, 'concept', 'Pending Thing', 'pending_approval', 2)")
pend = con.execute("SELECT id FROM entities WHERE name='Pending Thing'").fetchone()["id"]
con.execute("INSERT INTO spinoff_proposals (entity_id, source_entity_id, reason, fact_ids) "
            "VALUES (?, 2, 'test', '[]')", (pend,))
con.commit()

mentions.merge_entities(con, 1, source_id=2, target_id=1)

# Group membership moved, direction remapped, proposals retargeted, hints updated.
assert con.execute("SELECT COUNT(*) n FROM group_members WHERE entity_id=2").fetchone()["n"] == 0
assert con.execute("SELECT COUNT(*) n FROM group_members WHERE group_id=? AND entity_id=1",
                   (gid,)).fetchone()["n"] == 1
d = con.execute("SELECT directed_from FROM relationships WHERE type='member'").fetchone()
assert d["directed_from"] == 1, dict(d)
assert con.execute("SELECT source_entity_id FROM spinoff_proposals WHERE entity_id=?",
                   (pend,)).fetchone()["source_entity_id"] == 1
assert con.execute("SELECT dup_hint_entity_id FROM entities WHERE id=?",
                   (pend,)).fetchone()["dup_hint_entity_id"] == 1

assert con.execute("SELECT COUNT(*) n FROM entities WHERE id=2").fetchone()["n"] == 0
aliases = {r["alias"] for r in con.execute("SELECT alias FROM aliases WHERE entity_id=1")}
assert aliases == {"The Church", "the holy order"}, aliases
assert con.execute("SELECT entity_id FROM facts").fetchone()["entity_id"] == 1
rels = [tuple(r) for r in con.execute(
    "SELECT entity_a, entity_b, type FROM relationships").fetchall()]
assert (1, 3, "member") in rels, rels
assert all(2 not in (a, b) for a, b, _ in rels), rels
assert len([r for r in rels if r[0] == r[1]]) == 0, rels  # self-link dropped
note = con.execute("SELECT target_id FROM notes").fetchone()
assert note["target_id"] == 1
m = con.execute("SELECT count FROM mentions WHERE entity_id=1 AND chapter_id=1").fetchone()
assert m and m["count"] >= 2, "target should now match both 'Aviosian Church' and 'The Church'"
print("merge OK: aliases, facts, relationships, notes moved; mentions reindexed; "
      f"target now has {m['count']} mentions in ch1")
