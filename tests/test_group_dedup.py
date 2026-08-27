"""Automatic groups get the dedup treatment: identity by MEMBERSHIP rather
than label, so one cluster is one group however it was surfaced, dismissals
stick, and duplicates/single-member leftovers fold away mechanically."""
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

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'Ch1', 'Julia and her copies.', 'h1')")
ch1 = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def entity(name):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, 'character', ?, 'active', ?)", (name, time.time()))
    eid = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, ?, 5)",
                (eid, ch1))
    return eid


julia, pink, blue = entity("Julia"), entity("Pinklia"), entity("Bluelia")
# The narrative quirk that caused the mess: every split-off answers to the
# original's name, AND each other's, so many aliases describe one cluster.
for eid, aliases in ((pink, ["Julia", "Pink Julia", "Pinky"]),
                     (blue, ["Julia", "Blue Julia"])):
    for a in aliases:
        con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, ?, 1)",
                    (eid, a))
con.commit()

# --- one cluster, one group — no matter how many aliases surface it ---
grouping.sync_groups(con, 1)
variants = con.execute("SELECT id, name FROM groups WHERE world_id=1 AND "
                       "kind='variant'").fetchall()
assert len(variants) == 1, [dict(r) for r in variants]
gid = variants[0]["id"]
assert grouping.group_members(con, gid) == {julia, pink, blue}
# The key is the membership, not whichever alias won the label race.
key = con.execute("SELECT auto_key FROM groups WHERE id=?", (gid,)).fetchone()["auto_key"]
assert key == "variant:" + ",".join(str(i) for i in sorted([julia, pink, blue])), key
# Re-syncing is stable: no second row, no churn.
grouping.sync_groups(con, 1)
assert con.execute("SELECT COUNT(*) n FROM groups WHERE world_id=1 AND "
                   "kind='variant'").fetchone()["n"] == 1
print("one cluster stays one group OK")

# --- a dismissal sticks even when the cluster resurfaces re-labelled ---
r = c.post("/world/1/group/%d/dismiss" % gid, follow_redirects=False)
assert r.status_code == 303
assert con.execute("SELECT status FROM groups WHERE id=?", (gid,)).fetchone()[
    "status"] == "dismissed"
# A new alias appears — the old code minted a fresh group under its name.
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'Twolia', 1)",
            (blue,))
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'Twolia', 1)",
            (pink,))
con.commit()
grouping.sync_groups(con, 1)
rows = con.execute("SELECT id, status FROM groups WHERE world_id=1 AND "
                   "kind='variant'").fetchall()
assert len(rows) == 1 and rows[0]["status"] == "dismissed", [dict(r) for r in rows]
print("dismissal survives a re-labelled cluster OK")

# --- consolidation folds the mess an older build left behind ---
con.execute("UPDATE groups SET status='active' WHERE id=?", (gid,))
# Legacy rows: a same-name duplicate, a subset, and a one-member leftover.
def legacy(name, key, members, status="active"):
    con.execute("INSERT INTO groups (world_id, name, kind, auto_key, status) "
                "VALUES (1, ?, 'variant', ?, ?)", (name, key, status))
    g = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    for m in members:
        con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (?, ?)",
                    (g, m))
    return g


dup = legacy("Julia variants", "variant:julia variants", [pink, blue])
sub = legacy("Pinky variants", "variant:pinky variants", [julia, pink])
lonely = legacy("Adam variants", "variant:adam variants", [julia])
# A singleton overlapping nothing has nowhere to fold: it is simply dropped.
stranger = entity("Stranger")
orphan = legacy("Stranger variants", "variant:stranger variants", [stranger])
con.commit()
assert con.execute("SELECT COUNT(*) n FROM groups WHERE world_id=1 AND "
                   "kind='variant'").fetchone()["n"] == 5
stats = grouping.consolidate_groups(con, 1)
# The three overlapping rows fold into the keeper (the lone [julia] row is a
# subset, so it is absorbed rather than discarded); the stranger is dropped.
assert stats == {"merged": 3, "dropped": 1}, stats
assert not con.execute("SELECT 1 FROM groups WHERE id=?", (orphan,)).fetchone()
left = con.execute("SELECT id FROM groups WHERE world_id=1 AND kind='variant'").fetchall()
assert len(left) == 1 and left[0]["id"] == gid, [dict(r) for r in left]
assert grouping.group_members(con, gid) == {julia, pink, blue}
for dead in (dup, sub, lonely):
    assert not con.execute("SELECT 1 FROM group_members WHERE group_id=?",
                           (dead,)).fetchone(), "members go with the row"
print("consolidation folds duplicates and drops singletons OK")

# --- a dismissal on EITHER side wins the fold ---
other = legacy("Julia variants (again)", "variant:again", [julia, pink, blue],
               status="dismissed")
con.commit()
grouping.consolidate_groups(con, 1)
rows = con.execute("SELECT status FROM groups WHERE world_id=1 AND "
                   "kind='variant'").fetchall()
assert len(rows) == 1 and rows[0]["status"] == "dismissed", [dict(r) for r in rows]
print("a refusal carries through the fold OK")

# --- stale auto groups are pruned, but never the author's own ---
con.execute("UPDATE groups SET status='active' WHERE kind='variant'")
ghost = legacy("Ghost variants", "variant:ghost", [julia, pink])
curated = legacy("Hand-edited", "variant:curated", [julia, blue])
con.execute("UPDATE groups SET manual_members=1 WHERE id=?", (curated,))
written = legacy("Has an article", "variant:written", [pink, blue])
con.execute("UPDATE groups SET page_kind='prose' WHERE id=?", (written,))
refused = legacy("Refused", "variant:refused", [julia, stranger], status="dismissed")
con.commit()
grouping.sync_groups(con, 1)
assert not con.execute("SELECT 1 FROM groups WHERE id=?", (ghost,)).fetchone(), \
    "a stale auto group is dropped"
assert not con.execute("SELECT 1 FROM group_members WHERE group_id=?",
                       (ghost,)).fetchone()
for kept, why in ((curated, "hand-edited membership"), (written, "written article"),
                  (refused, "a dismissal is the memory")):
    assert con.execute("SELECT 1 FROM groups WHERE id=?", (kept,)).fetchone(), why
print("stale auto groups pruned, author's kept OK")

# --- manual groups are never touched ---
con.execute("INSERT INTO groups (world_id, name, kind, status) "
            "VALUES (1, 'My hand-made group', 'manual', 'active')")
mg = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
for m in (julia, pink, blue):
    con.execute("INSERT INTO group_members (group_id, entity_id) VALUES (?, ?)", (mg, m))
con.commit()
grouping.consolidate_groups(con, 1)
assert con.execute("SELECT 1 FROM groups WHERE id=?", (mg,)).fetchone(), \
    "a manual group has no auto_key and must survive untouched"
assert grouping.group_members(con, mg) == {julia, pink, blue}
print("manual groups untouched OK")

# --- and the world cleanup reports it ---
con.execute("UPDATE groups SET status='active' WHERE kind='variant'")
legacy("Stray", "variant:stray", [julia, pink])
con.commit()
r = c.post("/world/1/cleanup", follow_redirects=False)
assert "group" in r.headers["location"], r.headers["location"]
print("cleanup reports group folding OK")

print("all group-dedup tests passed")
