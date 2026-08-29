"""There is a way back in (item 7).

THE CASE THIS EXISTS FOR: a consolidation pass retired 77 of a 124-fact
protagonist. Recovery took a developer, sqlite, a snapshot and a
canon-then/obsolete-now diff. A writer alone would have lost the record and
never known which 77 were gone.

Three of his rules are asserted here rather than described: restore is
PER-WORLD, it says what it will replace BEFORE it does it, and it takes a
snapshot of its own first — because the operation nobody expects to need
undoing is the one reached for while already panicking.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

from wikimatica import snapshots

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Monster Girls')")
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Untouched')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'Ch1', 'text', 'h1')")
con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
            "VALUES (1, 1, 'Utarou', 'character', 'active', ?)", (time.time(),))
con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
            "VALUES (2, 2, 'Someone Else', 'character', 'active', ?)", (time.time(),))
for i in range(124):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, "
                "created_at) VALUES (1, 1, ?, 'canon', ?)",
                (f"fact number {i}", time.time()))
con.execute("INSERT INTO facts (entity_id, statement, status, created_at) "
            "VALUES (2, 'the other world keeps this', 'canon', ?)", (time.time(),))
con.commit()


def canon():
    return con.execute(
        "SELECT COUNT(*) c FROM facts WHERE entity_id = 1 AND status = 'canon'"
    ).fetchone()["c"]


assert canon() == 124
snap = db.backup()
assert snap and snap.is_file(), "a snapshot must exist to restore from"
print(f"snapshot taken with {canon()} canon facts OK")

# --- THE DISASTER: consolidation retires 77 of them -----------------------
con.execute("UPDATE facts SET status = 'obsolete' WHERE entity_id = 1 "
            "AND id IN (SELECT id FROM facts WHERE entity_id = 1 LIMIT 77)")
con.commit()
assert canon() == 47, canon()
print(f"after the bad pass: {canon()} canon facts left OK")

# --- IT SAYS WHAT IT WILL DO, FIRST --------------------------------------
plan = snapshots.preview(con, snap, 1)
assert plan["world"]["name"] == "Monster Girls"
assert not plan["blockers"], plan["blockers"]
facts_row = [r for r in plan["rows"] if r["table"] == "facts"][0]
# 124, not 125: the other world's fact is correctly outside this scope,
# which is the per-world rule showing up in the preview.
assert facts_row["now"] == 124 and facts_row["then"] == 124, facts_row
ent_row = [r for r in plan["rows"] if r["table"] == "entities"][0]
assert (ent_row["now"], ent_row["then"]) == (1, 1)
# Every table a restore touches is named in the preview: no silent writes.
assert {r["table"] for r in plan["rows"]} == {t for t, _w in snapshots.SCOPED}
print("the preview names every table and both counts OK")

# --- THE RESTORE ----------------------------------------------------------
before_snaps = len(snapshots.listing())
result = snapshots.restore_world(con, snap, 1)
assert result["ok"], result
assert canon() == 124, f"the record must come back: {canon()}"
print(f"restored: {canon()} canon facts back OK")

# ...and it took its own snapshot first, so the restore is itself undoable.
assert result["safety"], "a restore must snapshot before it overwrites"
assert len(snapshots.listing()) > before_snaps
print(f"a safety snapshot was taken first ({result['safety']}) OK")

# --- PER-WORLD: the other world is untouched ------------------------------
assert con.execute(
    "SELECT COUNT(*) c FROM entities WHERE world_id = 2").fetchone()["c"] == 1
assert con.execute(
    "SELECT statement FROM facts WHERE entity_id = 2").fetchone()[0] \
    == "the other world keeps this"
print("the world that was fine is untouched OK")

# --- a snapshot without that world is refused, not half-applied ----------
plan = snapshots.preview(con, snap, 999)
assert plan["blockers"] and "not in this snapshot" in plan["blockers"][0]
assert snapshots.restore_world(con, snap, 999)["ok"] is False
print("restoring a world the snapshot never had is refused OK")

# --- ID COLLISION: refuse rather than overwrite another world ------------
# Rowids are reused after a delete, so an id this world held may since have
# been handed to another. Copying over it would move someone else's data.
con.execute("UPDATE entities SET world_id = 2 WHERE id = 1")
con.commit()
plan = snapshots.preview(con, snap, 1)
assert plan["blockers"], "an id now owned by another world must block"
assert "different world" in plan["blockers"][0]
assert snapshots.restore_world(con, snap, 1)["ok"] is False, \
    "and the restore must refuse, not overwrite"
con.execute("UPDATE entities SET world_id = 1 WHERE id = 1")
con.commit()
print("an id collision blocks the restore instead of overwriting OK")

# --- the listing is useful enough to choose between snapshots ------------
rows = snapshots.listing()
assert rows, "there must be snapshots to list"
top = rows[0]
assert top["name"].startswith("wikimatica-") and top["size_mb"] >= 0
assert any(w["name"] == "Monster Girls" for w in top["worlds"]), \
    "the list must say which worlds a snapshot holds"
assert all("entities" in w and "facts" in w for w in top["worlds"]), \
    "...and how much of each, so you can tell them apart"
print("the snapshot list says what each one holds OK")

# --- an unreadable snapshot must not break the recovery list -------------
broken = snapshots.folder() / "wikimatica-20200101-000000.db"
broken.write_bytes(b"this is not a database")
rows = snapshots.listing()
bad = [r for r in rows if r["name"] == broken.name]
assert bad and bad[0]["readable"] is False, \
    "a corrupt snapshot must be listed as unreadable, not crash the list"
assert len(rows) > 1, "and the good ones must still be listed"
print("a corrupt snapshot is listed as unreadable, not fatal OK")

# --- restore must cover everything a wipe deletes ------------------------
# If a table is added to _wipe_wiki_data and not to SCOPED, a restore
# silently drops it: wiped on the way in, never copied back.
import re  # noqa: E402

wipe_src = (Path(__file__).resolve().parent.parent / "wikimatica" / "routers"
            / "library.py").read_text(encoding="utf-8")
body = wipe_src[wipe_src.index("def _wipe_wiki_data"):]
body = body[:body.index("\n@router")]
wiped = set(re.findall(r"DELETE FROM (\w+)", body))
covered = {t for t, _w in snapshots.SCOPED}
# stories/events/threads/reader_model are manuscript-side and deliberately
# out of scope: a restore must not roll back the writing.
manuscript = {"threads", "events", "reader_model", "spinoff_proposals"}
missing = wiped - covered - manuscript
assert not missing, (
    f"_wipe_wiki_data deletes {missing} but restore never copies it back — "
    f"a restore would silently drop it")
print("restore covers every table a wipe deletes OK")


# --- THE BUG THAT ATE THE SNAPSHOT ---------------------------------------
# Backup names are second-resolution. restore_world() takes a safety snapshot
# of the DAMAGED database, and if that lands in the same second as the good
# snapshot it is restoring FROM, it overwrote it — and the restore then
# faithfully copied the damage back. Silent, and it destroyed the only copy.
a = db.backup()
b = db.backup()
c2 = db.backup("before-restore")
assert a != b, "two backups in the same second must not be the same file"
assert a.is_file() and b.is_file(), "neither may overwrite the other"
assert "before-restore" in c2.name, "a labelled backup says why it exists"
assert len({a, b, c2}) == 3
print("same-second backups never overwrite each other OK")

# And the listing still parses a labelled name rather than skipping it.
rows = {r["name"]: r for r in snapshots.listing()}
assert c2.name in rows, "a labelled snapshot must still be listed"
# startswith, not ==: if the restore above already took that exact name this
# second, the collision guard appends a counter and the label reads
# "before-restore-1". Asserting equality made this test depend on whether two
# operations landed in the same second, which is how it passed alone and
# failed in the suite.
assert rows[c2.name]["label"].startswith("before-restore"), \
    "...and the reason it exists must be readable in the list"
print("labelled snapshots are listed with their reason OK")

print("test_restore OK")
