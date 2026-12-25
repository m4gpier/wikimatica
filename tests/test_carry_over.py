"""The 0.3 -> 0.4 carry-over: an updated install is offered its old library.

What these tests pin:

  * an empty new-format record beside a populated legacy file hands the
    Library off to /carry - BEFORE the folder auto-register can mint ids
  * the screen shows what the old file holds, and what stays behind
  * Carry across moves worlds/stories/works/chapters with ids preserved,
    carries the settings the new file has not answered, and never touches
    the legacy file
  * Start fresh records the choice and the Library stops handing off
  * the carry is refused - screen and POST alike - once the live record
    holds worlds of its own, because the preserved ids would collide
  * `carry_manuscripts` reads the LEGACY file, not the live one (it used to
    call `db.connect()`, which the cutover had silently repointed at the
    live file - the carry copied a world onto itself)

Added 2026-12-25, after a real 0.3.0 install was updated to 1.0.0:

  * the author's NOTES cross, unfiled, and one filed under an entity keeps
    the name of what it was about
  * the earlier record's PORTRAITS are moved aside on either answer. A
    portrait is a file named for its entity's number, and the new record
    starts numbering at 1 - left in place, an old face lands on a new entity
  * the carry screen's sidebar does not link worlds that are not there yet
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())

# Build the LEGACY file first, with the OLD schema, exactly as a 0.3 install
# left it: a world, a story, a work, two chapters, and a record that stays.
db.DB_PATH = _tmp / "old.db"
db.init()
oc = db.connect()
oc.execute("INSERT INTO worlds (id, name, created_at) VALUES (1, 'Monster Girls', 0)")
oc.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'Main', 0)")
oc.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'Book One', 0)")
oc.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
           "VALUES (7, 1, 1, 'One', 'Utarou woke early.')")
oc.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
           "VALUES (8, 1, 2, 'Two', 'Rhiney slept late.')")
oc.execute("INSERT INTO entities (id, world_id, type, name, status) "
           "VALUES (1, 1, 'character', 'Utarou', 'active')")
oc.execute("INSERT INTO facts (entity_id, statement) "
           "VALUES (1, 'Utarou has perfect immortality')")
oc.execute("INSERT INTO entity_types (world_id, key, label, color) "
           "VALUES (1, 'skill', 'Skill', '#aabbcc')")
# Three notes he typed: one filed under an entity without naming it, one
# filed under it that does name it, and one never filed.
oc.execute("INSERT INTO notes (id, world_id, type, body, target_kind, "
           "target_id, created_at) VALUES "
           "(5, 1, 'intent', 'Left-handed. Hates fish.', 'entity', 1, 100)")
oc.execute("INSERT INTO notes (id, world_id, type, body, target_kind, "
           "target_id, created_at) VALUES "
           "(6, 1, 'planned', 'Utarou leaves in book two.', 'entity', 1, 101)")
oc.execute("INSERT INTO notes (id, world_id, type, body, created_at) VALUES "
           "(9, 1, 'inbox', 'The bell rings by itself.', 102)")
oc.commit()
db.set_setting(oc, "setup_done", "1")
oc.close()

# Now the LIVE file, empty, which is what an updated install opens on.
db.DB_PATH = _tmp / "next.db"
db.LEGACY_DB_PATH = _tmp / "old.db"
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402

import wikimatica.routers.library as lib_routes  # noqa: E402
from wikimatica import profiles, scan  # noqa: E402
from wikimatica.app import app  # noqa: E402

import wikimatica.web as web  # noqa: E402

lib_routes.MANUSCRIPTS_DIR = _tmp / "manuscripts"
profiles.USER_DIR = _tmp / "profiles"
# THE CARRY MOVES FILES IN THIS FOLDER, so it is the test's own. (It also
# refuses to move anything unless the folder sits beside the live database,
# which is the guarantee for a test that forgets this line.)
PORTRAITS = _tmp / "portraits"
PORTRAITS.mkdir()
web.PORTRAITS_DIR = PORTRAITS
(PORTRAITS / "1.png").write_bytes(b"the old protagonist")

c = TestClient(app)
con = dn.connect()


# ----------------------------------------------- the Library hands off first
assert scan.carry_pending(con), "an empty record beside a full legacy file " \
    "must offer the carry"
r = c.get("/", follow_redirects=False)
assert r.status_code == 303 and r.headers["location"] == "/carry", \
    (r.status_code, r.headers.get("location"))
assert not con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"], \
    "the handoff must run before the folder auto-register mints ids"
print("an updated install is handed to /carry before anything else runs OK")

r = c.get("/carry")
assert r.status_code == 200
for needle in ("Monster Girls", ">Carry across<", ">Start fresh<"):
    assert needle in r.text, needle
# The sidebar lists what was passed as `worlds`, and the earlier file's worlds
# were passed under that name: links to /world/1 on a record with no world 1.
assert 'href="/world/1"' not in r.text, \
    "the earlier file's worlds are not pages yet, so nothing links to them"
assert ">Notes<" in r.text and "Notes arrive unfiled" in r.text
assert "Portraits &mdash; 1" in r.text and "portraits/earlier" in r.text, \
    "the screen says where the portraits go before the choice is made"
print("the screen names the old library and offers the two choices OK")


# --------------------------------------------------------------- start fresh
r = c.post("/carry", data={"choice": "fresh"}, follow_redirects=False)
assert r.status_code == 303
assert db.get_setting(con, "carry_choice") == "fresh"
assert "portrait" in r.headers["location"], \
    "the answer says the portraits moved"
r = c.get("/", follow_redirects=False)
assert r.status_code == 200 and 'id="lib-fresh"' in r.text, \
    "fresh means a fresh install: the Library, not the carry screen again"
# A FRESH START REUSES THE NUMBERS TOO, so the old portrait steps aside here
# as well - kept, under its own name, one folder down.
assert not (PORTRAITS / "1.png").exists()
assert (PORTRAITS / "earlier" / "1.png").read_bytes() == b"the old protagonist"
assert c.get("/portraits/1").status_code == 404, \
    "entity 1 in the new record must not wear the old entity 1's face"
print("Start fresh records the choice and the Library stops handing off OK")


# -------------------------------------------------------------- carry across
db.set_setting(con, "carry_choice", "")  # un-choose, same install again
# Two more portraits, one of them under a name already set aside.
(PORTRAITS / "1.png").write_bytes(b"a second file with the same name")
(PORTRAITS / "4.jpg").write_bytes(b"somebody else")
r = c.post("/carry", data={"choice": "across"}, follow_redirects=False)
assert r.status_code == 303, r.status_code
assert db.get_setting(con, "carry_choice") == "carried"
assert sorted(p.name for p in (PORTRAITS / "earlier").iterdir()) == \
    ["1-1.png", "1.png", "4.jpg"], "moved, never overwritten, nothing lost"
assert (PORTRAITS / "earlier" / "1.png").read_bytes() == b"the old protagonist"
assert [p.name for p in PORTRAITS.iterdir() if p.is_file()] == []
print("the earlier record's portraits are set aside, not left to land on "
      "new entities OK")

# HIS NOTES CROSS, UNFILED. The target is a number in a record that is not
# carried; kept, it would file the note under whichever new entity landed on
# that number. The name it was about is kept in front where the note itself
# does not say it.
notes = {r_["id"]: dict(r_) for r_ in con.execute("SELECT * FROM notes")}
assert sorted(notes) == [5, 6, 9], notes
assert all(n["target_kind"] is None and n["target_id"] is None
           for n in notes.values()), "no note points at a number any more"
assert notes[5]["body"] == "Utarou: Left-handed. Hates fish.", notes[5]
assert notes[6]["body"] == "Utarou leaves in book two.", \
    "a note that already names its subject is carried word for word"
assert notes[9]["body"] == "The bell rings by itself."
assert [notes[i]["type"] for i in (5, 6, 9)] == ["intent", "planned", "inbox"]
assert "2+notes" not in r.headers["location"] and \
    "3 notes" in r.headers["location"].replace("%20", " ").replace("+", " ")
# Carried twice, a note he has since edited is not put back.
con.execute("UPDATE notes SET body='edited since' WHERE id=9")
con.commit()
assert scan.carry_manuscripts(1)["notes"] == 0
assert con.execute("SELECT body FROM notes WHERE id=9").fetchone()[0] == \
    "edited since"
print("notes cross unfiled, keep what they were about, and are never "
      "overwritten OK")

w = con.execute("SELECT id, name FROM worlds").fetchall()
assert [(r_["id"], r_["name"]) for r_ in w] == [(1, "Monster Girls")]
ch = con.execute("SELECT id, text FROM chapters ORDER BY id").fetchall()
assert [(r_["id"], r_["text"]) for r_ in ch] == \
    [(7, "Utarou woke early."), (8, "Rhiney slept late.")], \
    "ids and text carry exactly"
kinds = con.execute("SELECT key FROM entity_types WHERE world_id=1").fetchall()
assert [k["key"] for k in kinds] == ["skill"], \
    "the world's own vocabulary crosses with the text"
assert not con.execute("SELECT COUNT(*) n FROM entities").fetchone()["n"], \
    "model output stays behind - the scan rebuilds it"
assert db.get_setting(con, "setup_done") == "1", \
    "settings the new file has not answered cross, so the wizard is not redone"
r = c.get("/", follow_redirects=False)
assert r.status_code == 200, "with the library carried, the Library renders"
print("Carry across: manuscripts and settings cross, ids kept, record clean OK")


# ------------------------------------------- the legacy file is never touched
old = scan._legacy_connect()
assert old.execute("SELECT COUNT(*) n FROM chapters").fetchone()["n"] == 2
assert old.execute("SELECT COUNT(*) n FROM facts").fetchone()["n"] == 1
old.close()
try:
    bad = scan._legacy_connect()
    bad.execute("DELETE FROM facts")
    raise AssertionError("the legacy connection must be read-only")
except Exception as e:  # sqlite3.OperationalError: readonly database
    assert "readonly" in str(e).lower() or "read-only" in str(e).lower(), e
finally:
    bad.close()
print("the legacy file is opened read-only and left exactly as it was OK")


# ----------------------------- a record with worlds of its own refuses carry
r = c.get("/carry")
assert r.status_code == 200 and "only offered into an empty record" in r.text
db.set_setting(con, "carry_choice", "")
r = c.post("/carry", data={"choice": "across"})
assert r.status_code == 409, \
    "carry into a record that has minted ids must refuse, not overwrite"
db.set_setting(con, "carry_choice", "carried")
assert not scan.carry_pending(con)
print("a live record refuses the carry instead of colliding ids OK")

# ------------------- a portraits folder that is not this install's is left
# The guard that protects a real folder from a test, or from anything else
# that points the database somewhere new without moving the portraits.
elsewhere = Path(tempfile.mkdtemp()) / "portraits"
elsewhere.mkdir()
(elsewhere / "7.png").write_bytes(b"not ours to move")
web.PORTRAITS_DIR = elsewhere
assert scan.earlier_portraits(con) == [] and scan.set_aside_portraits(con) == 0
assert (elsewhere / "7.png").exists() and not (elsewhere / "earlier").exists()
web.PORTRAITS_DIR = PORTRAITS
print("portraits that do not sit beside the live database are not touched OK")

# ------------------------ and a portrait that may belong to somebody stays
# A stale tab, or the back button, answers the question a second time after
# the first scan. By then a file in that folder is a live entity's portrait.
con.execute("INSERT INTO entities (id, world_id, type, name, status, "
            "created_at) VALUES (1, 1, 'character', 'Utarou', 'canon', 0)")
con.commit()
(PORTRAITS / "1.png").write_bytes(b"the new protagonist")
r = c.post("/carry", data={"choice": "fresh"}, follow_redirects=False)
assert r.status_code == 303 and "portrait" not in r.headers["location"]
assert (PORTRAITS / "1.png").read_bytes() == b"the new protagonist", \
    "a second answer must never move a portrait a live entity may be wearing"
assert scan.set_aside_portraits(con) == 0
print("once the record holds an entity, no portrait is moved OK")

print("carry-over: all OK")
