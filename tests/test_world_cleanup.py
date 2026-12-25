"""Health's one-button world cleanup: every mechanical hygiene pass at once —
no LLM calls, judgments to the Queue, bookkeeping applied directly."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import authority
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
chs = []
for i in range(1, 4):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'Foobar and Foobaz met. Foobar and Foobaz left.', ?)",
                (i, f"Ch{i}", f"h{i}"))
    chs.append(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])


def entity(name, retired=None):
    con.execute("INSERT INTO entities (world_id, type, name, status, "
                "retired_after_chapter, created_at) VALUES "
                "(1, 'character', ?, 'active', ?, ?)", (name, retired, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


old = entity("Old Rust", retired=chs[0])       # retires after Ch 1
new = entity("New Rust")                        # the successor
con.execute("INSERT INTO aliases (entity_id, alias, approved) "
            "VALUES (?, 'Old Rust', 1)", (new,))          # shared name
con.execute("INSERT INTO aliases (entity_id, alias, approved) "
            "VALUES (?, 'The Old Rust', 0)", (old,))      # safe pending variant
con.execute("INSERT INTO aliases (entity_id, alias, approved) "
            "VALUES (?, 'Ferro', 0)", (old,))             # genuinely new: stays
# A duplicate fact pair on one entity (same chapter, reworded).
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'Old Rust guards the northern gate at night.', ?)",
            (old, chs[0], time.time()))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'At night Old Rust guards the northern gate.', ?)",
            (old, chs[0], time.time()))
# A stray past retirement — the successor shares the name, so it gets a guess.
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'Old Rust repainted the gate crimson.', ?)",
            (old, chs[2], time.time()))
stray = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
# Relationship multiplication: two rows for one pair, one tie. REWORDINGS,
# not two different ties - since 2026-08-31 consolidation groups by pair AND
# canonical type, so `ally` and `rival` on one pair are now both kept on
# purpose (the rebuilt schema's uniqueness is on the type as well).
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (?, ?, 'ally')",
            (min(old, new), max(old, new)))
con.execute("INSERT INTO relationships (entity_a, entity_b, type) "
            "VALUES (?, ?, 'uneasy ally')", (min(old, new), max(old, new)))
con.commit()

r = c.post("/world/1/cleanup", follow_redirects=False)
assert r.status_code == 303 and "/world/1/health" in r.headers["location"]
loc = r.headers["location"]
for piece in ("duplicate%20fact%20pair", "stray%20fact", "relationship%20row",
              "safe%20alias", "spelling-drift"):
    assert piece in loc, (piece, loc)

# Duplicate pair → a Queue dedup proposal, nothing retired yet.
assert con.execute("SELECT COUNT(*) n FROM proposals WHERE world_id=1 AND "
                   "action='dedup' AND status='pending'").fetchone()["n"] == 1
# The stray → a move proposal guessing the shared-name successor.
mv = next(p for p in authority.pending(con, 1)
          if p["action"] == "move" and p["target_id"] == stray)
assert "potentially New Rust" in mv["reason"], mv["reason"]
# Relationships collapsed to one row per pair.
assert con.execute("SELECT COUNT(*) n FROM relationships WHERE entity_a=? AND "
                   "entity_b=?", (min(old, new), max(old, new))).fetchone()["n"] == 1
# Safe alias approved; the judgment call stays pending for the Queue.
assert con.execute("SELECT approved FROM aliases WHERE alias='The Old Rust'").fetchone()[
    "approved"] == 1
assert con.execute("SELECT approved FROM aliases WHERE alias='Ferro'").fetchone()[
    "approved"] == 0
# Terminology drift flagged.
assert con.execute("SELECT COUNT(*) n FROM flags WHERE world_id=1 AND "
                   "kind='terminology'").fetchone()["n"] == 1
print("world cleanup pass OK")

# Idempotent: a second run finds nothing new to do.
r = c.post("/world/1/cleanup", follow_redirects=False)
assert "nothing%20needed%20cleaning" in r.headers["location"], r.headers["location"]
print("cleanup idempotent OK")

# The button lives on Health.
health = c.get("/world/1/health").text
assert "/world/1/cleanup" in health and "Run cleanup" in health
print("health button OK")

print("all world-cleanup tests passed")
