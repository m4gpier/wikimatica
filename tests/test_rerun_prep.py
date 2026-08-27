"""Rerun preparation: fuzzy fact dedupe, tombstones, blank-slate reset,
scene markers on scans, run-event log links."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

tmp = Path(tempfile.mkdtemp())
db.DB_PATH = tmp / "t.db"
db.BACKUP_DIR = tmp / "backups"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app
from wikimatica.extraction import apply_extraction, mark_scenes

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('Monster Girls')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash, "
            "last_extracted_hash) VALUES (1, 1, 'C1', 'Julia fought.', 'h1', 'h1')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1, 1, 'Julia was healed dramatically by May''s recipe after twenty years "
            "of chronic illness.', ?)", (time.time(),))
con.commit()

# Fuzzy dedupe: a reworded version of the same fact must be skipped.
stats = apply_extraction(con, 1, 1, 1, {"facts": [
    {"entity": "Julia", "statement":
     "After twenty years of chronic illness, Julia was dramatically healed by May's recipe."},
    {"entity": "Julia", "statement": "Julia later learned to pilot an airship."},
]}, "haiku")
assert stats["dup_facts_skipped"] == 1 and stats["facts"] == 1, stats
print("fuzzy fact dedupe OK")

# Tombstones: rejected entity and deleted alias stay gone on re-proposal.
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'concept', 'Skill Points', 'pending_approval')")
con.commit()
sp = con.execute("SELECT id FROM entities WHERE name='Skill Points'").fetchone()["id"]
c.post(f"/world/1/queue/{sp}", data={"action": "reject"})
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (1, 'M', 1)")
con.commit()
aid = con.execute("SELECT id FROM aliases WHERE alias='M'").fetchone()["id"]
c.post(f"/world/1/entity/1/alias/{aid}/delete")
stats = apply_extraction(con, 1, 1, 1, {
    "new_entities": [{"name": "Skill Points", "type": "concept", "aliases": []}],
    "entities_present": [{"name": "Julia", "new_aliases": ["M", "Jules"]}],
}, "haiku")
assert stats["new_entities"] == 0, "rejected entity must stay rejected"
aliases = {r["alias"] for r in con.execute("SELECT alias FROM aliases WHERE entity_id=1")}
assert "M" not in aliases and "Jules" in aliases, aliases
print("tombstones OK")

# Scene markers appear on ordinary scans (not just refines).
assert "--- SCENE 1 ---" in mark_scenes("A.\n\n…\n\nB.")

# Blank-slate reset: wrong name aborts; right name wipes and un-stamps chapters.
r = c.post("/world/1/reset", data={"confirm_name": "monster girls"})
assert r.status_code == 400
assert con.execute("SELECT COUNT(*) n FROM entities").fetchone()["n"] > 0
r = c.post("/world/1/reset", data={"confirm_name": "Monster Girls"})
assert r.status_code in (200, 303)
for table in ("entities", "aliases", "facts", "mentions", "relationships",
              "pages", "notes", "groups", "tombstones", "threads", "events"):
    n = con.execute(f"SELECT COUNT(*) n FROM {table}").fetchone()["n"]
    assert n == 0, f"{table} not emptied: {n}"
ch = con.execute("SELECT last_extracted_hash FROM chapters WHERE ordinal=1").fetchone()
assert ch["last_extracted_hash"] is None, "chapters must be un-stamped for the rerun"
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 1, \
    "manuscript chapters must survive"
assert list(db.BACKUP_DIR.glob("wikimatica-*.db")), "reset must take a backup"
print("blank-slate reset OK")
print("all rerun-prep tests passed")
