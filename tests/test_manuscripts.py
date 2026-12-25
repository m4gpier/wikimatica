"""Manuscript management on the world admin (2026-09-09, his rulings):
metadata edit, delete + remember, restore.

Pins:

  * rename / reorder / move-to-story via POST /works/{id}/edit — and the
    folder sync does NOT re-register the file beside its renamed work,
    because `ensure_work` matches by PATH before it matches by title
  * POST /works/{id}/delete removes the work, its chapters, their sentences
    and citations; a NOT NULL chapter reference (mentions) loses its rows, a
    nullable one (threads.resolved_chapter) is set NULL, and a fact keeps
    its row with `chapter_id` cleared — the record survives, the manuscript
    leaves
  * the FILE is never touched, its path lands on the world's ignore list,
    the folder sync skips it, and the admin page offers Restore — which
    registers it again
  * a pasted work (no source_path) deletes without an ignore entry
  * both actions refuse while a run is reading the world
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "next.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import anchors, ingest  # noqa: E402
from wikimatica.app import app  # noqa: E402

MS = _tmp / "manuscripts"
MS.mkdir()
BOOK = MS / "01 - Book One.txt"
BOOK.write_text("Chapter 1\nUtarou woke early. Rhiney slept late.\n",
                encoding="utf-8")

c = TestClient(app)
con = dn.connect()
con.execute("INSERT INTO worlds (id, name, source_folder) VALUES (1,'W',?)",
            (str(MS),))
con.commit()

ingest.discover_world(con, 1, MS)
wk = con.execute("SELECT w.*, s.world_id FROM works w "
                 "JOIN stories s ON w.story_id=s.id").fetchone()
assert wk and wk["title"] == "Book One", "the fixture file must register"
WID, SID = wk["id"], wk["story_id"]

# A chapter with the record hanging off it, so the delete has something real
# to prove: a sentence with a citation (two hops), a NOT NULL chapter
# reference (mentions), a nullable one (threads.resolved_chapter), and a
# fact whose legacy chapter_id must clear while the fact SURVIVES.
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (7, ?, 1, 'One', 'Utarou woke early.')", (WID,))
con.execute("INSERT INTO entities (id, world_id, type, name, status) "
            "VALUES (1, 1, 'character', 'Utarou', 'active')")
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement) "
            "VALUES (1, 1, 7, 'Utarou rises early')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
            "VALUES (1, 7, 3)")
con.execute("INSERT INTO threads (id, story_id, description, resolved_chapter) "
            "VALUES (1, ?, 'Will Utarou wake?', 7)", (SID,))
con.commit()
n_sent = anchors.build(con, "chapter", 7)
assert n_sent, "the chapter must number its sentences"
sid = con.execute("SELECT id FROM sentences WHERE source_kind='chapter' "
                  "AND source_id=7").fetchone()["id"]
assert anchors.cite(con, "fact", 1, sid)
con.commit()


# ------------------------------------------------------------ metadata edit
r = c.post(f"/works/{WID}/edit",
           data={"title": "The First Book", "order": "3", "story_id": SID},
           follow_redirects=False)
assert r.status_code == 303, r.status_code
row = con.execute("SELECT title, ord FROM works WHERE id=?", (WID,)).fetchone()
assert (row["title"], row["ord"]) == ("The First Book", 3)
ingest.discover_world(con, 1, MS)
n = con.execute("SELECT COUNT(*) n FROM works").fetchone()["n"]
assert n == 1, f"{n}: the renamed work's file must not re-register beside it"
print("rename + reorder stick, and the sync matches the file by path OK")


# ------------------------------------------------- delete, and what remains
r = c.post(f"/works/{WID}/delete", follow_redirects=False)
assert r.status_code == 303, r.status_code
assert not con.execute("SELECT 1 FROM works WHERE id=?", (WID,)).fetchone()
assert not con.execute("SELECT 1 FROM chapters WHERE id=7").fetchone()
assert not con.execute("SELECT 1 FROM sentences WHERE source_kind='chapter' "
                       "AND source_id=7").fetchone()
assert not con.execute("SELECT 1 FROM citations WHERE sentence_id=?",
                       (sid,)).fetchone(), "the citation two hops down goes too"
assert not con.execute("SELECT 1 FROM mentions WHERE chapter_id=7").fetchone(), \
    "a NOT NULL chapter reference loses its rows"
assert con.execute("SELECT resolved_chapter FROM threads WHERE id=1"
                   ).fetchone()["resolved_chapter"] is None, \
    "a nullable chapter reference is set NULL"
f = con.execute("SELECT chapter_id FROM facts WHERE id=1").fetchone()
assert f and f["chapter_id"] is None, \
    "the fact survives with its chapter reference cleared"
assert BOOK.exists(), "the file on disk is never touched"
assert str(BOOK) in ingest.work_ignores(con, 1)
print("delete: chapters, sentences, citations and references handled; "
      "the record and the file survive OK")

ingest.discover_world(con, 1, MS)
assert not con.execute("SELECT 1 FROM works").fetchone(), \
    "the folder sync must not re-register a deleted manuscript"
r = c.get("/world/1/manuscripts")
assert "Removed manuscripts" in r.text and ">Restore<" in r.text
print("the sync remembers, and the admin page offers the way back OK")


# ------------------------------------------------------------------ restore
r = c.post("/world/1/works/restore", data={"source_path": str(BOOK)},
           follow_redirects=False)
assert r.status_code == 303
assert not ingest.work_ignores(con, 1)
assert con.execute("SELECT 1 FROM works WHERE source_path=?",
                   (str(BOOK),)).fetchone(), "Restore registers it again"
print("restore takes the path off the list and registers the work OK")


# ------------------------------------------- pasted works, and the run guard
con.execute("INSERT INTO works (id, story_id, title, ord) "
            "VALUES (90, ?, 'Pasted Piece', 9)", (SID,))
con.commit()
r = c.post("/works/90/delete", follow_redirects=False)
assert r.status_code == 303
assert not ingest.work_ignores(con, 1), \
    "a pasted work has no path to remember"
print("a pasted manuscript deletes with nothing to ignore OK")

con.execute("INSERT INTO runs (world_id, status, kind, model, created_at) "
            "VALUES (1, 'running', 'scan', 'm', 1)")
con.commit()
wid2 = con.execute("SELECT id FROM works LIMIT 1").fetchone()["id"]
r = c.post(f"/works/{wid2}/delete")
assert r.status_code == 409, "a manuscript must not vanish under a run"
r = c.post(f"/works/{wid2}/edit",
           data={"title": "X", "order": "0", "story_id": SID})
assert r.status_code == 409
print("both actions refuse while a run is reading the world OK")

print("manuscripts: all OK")
