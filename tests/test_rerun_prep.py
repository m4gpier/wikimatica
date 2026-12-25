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
            "(1, 'concept', 'Skill Points', 'provisional')")
con.commit()
sp = con.execute("SELECT id FROM entities WHERE name='Skill Points'").fetchone()["id"]
c.post(f"/world/1/queue/classic/{sp}", data={"action": "reject"})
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

# A REJECTION MUST NOT SURVIVE A RESET. `intake.refused_before` matches on the
# fingerprint alone, so one that outlives its world silently suppresses that
# claim in every later scan - and on a reset-and-rescan loop each cycle then
# produces fewer facts than the last for no visible reason. The lapse rule
# cannot save it either: it runs only through `reanchor`, and a reset makes
# every chapter NEW rather than revised.
con.execute("INSERT INTO rejections (world_id, target_kind, fingerprint, "
            "ruled_at) VALUES (1,'fact','hope|invest|xp',0)")

# NEITHER MUST A DIGEST. Since 2026-09-01 `_digest_key` hashes the scene TEXT
# and nothing else (finding 19), and a reset leaves the manuscript alone — so
# a surviving row keys identically after the rescan. It would be handed to
# whichever entity next takes the freed id, which on an emptied table is the
# SAME id: SQLite hands out max(rowid)+1, and after a wipe that is 1 again.
# The wipe does clear them; this is the assertion that keeps it true, because
# before the key changed a stale row would merely have missed.
con.execute("INSERT INTO scene_digests (entity_id, chapter_id, scene_ix, "
            "source_hash, digest, model, created_at) "
            "VALUES (1, 1, 0, 'h', 'a stale digest', 'm', 0)")
con.execute("INSERT INTO fact_digests (entity_id, source_hash, digest, model, "
            "created_at) VALUES (1, 'h', 'a stale background note', 'm', 0)")

# WHAT HANGS OFF A FACT BLOCKS THE FACT. `dedup_ok` and `derivations` reference
# `facts(id)` with NO ACTION and FKs are ON, so a reset RAISED
# `FOREIGN KEY constraint failed` the moment either held a row — and both were
# cleared at the end of `_wipe_wiki_data` as orphan sweeps, after the delete
# that fails. `dedup_ok` is his "these are not duplicates" rulings, so working
# the queue and then resetting is the ordinary way in. This fixture must keep
# holding rows in both, or the test stops testing anything.
fa, fb = [r["id"] for r in con.execute(
    "SELECT id FROM facts WHERE entity_id=1 ORDER BY id").fetchall()][:2]
con.execute("INSERT INTO dedup_ok (fact_a, fact_b) VALUES (?, ?)", (fa, fb))
con.execute("INSERT INTO derivations (target_kind, target_id, fact_id) "
            "VALUES ('summary', 1, ?)", (fa,))
con.commit()

r = c.post("/world/1/reset", data={"confirm_name": "Monster Girls"})
assert r.status_code in (200, 303)
for table in ("entities", "aliases", "facts", "mentions", "relationships",
              "pages", "notes", "groups", "tombstones", "threads", "events",
              "rejections", "scene_digests", "fact_digests",
              "dedup_ok", "derivations"):
    n = con.execute(f"SELECT COUNT(*) n FROM {table}").fetchone()["n"]
    assert n == 0, f"{table} not emptied: {n}"
ch = con.execute("SELECT last_extracted_hash FROM chapters WHERE ordinal=1").fetchone()
assert ch["last_extracted_hash"] is None, "chapters must be un-stamped for the rerun"
assert con.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 1, \
    "manuscript chapters must survive"
assert list(db.BACKUP_DIR.glob("wikimatica-*.db")), "reset must take a backup"
print("blank-slate reset OK")
print("all rerun-prep tests passed")
