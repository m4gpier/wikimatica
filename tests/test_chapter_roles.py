"""Manuscript classifications, and a chapter's own number.

Three classifications: MANUSCRIPT is read and is part of the story's order;
REFERENCE MATERIAL is read and is not; EXCLUDED is not read or counted. And a
chapter keeps the number its heading gives it ("7.5"), apart from its
position.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles                 # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402
from wikimatica import census, ingest, mentions, scan        # noqa: E402

c = TestClient(app)
c.get("/")

# ------------------------------------------------ the number a heading gives
assert ingest.chapter_heading_label("Chapter 7.5: Interlude") == "7.5"
assert ingest.chapter_heading_label("Chapter 12") == "12"
assert ingest.chapter_heading_label("Chapter IV - Dusk") == ""
assert ingest.chapter_heading_label("Part 2") == "", "a part is not a chapter"
assert ingest.chapter_heading_label("Chapter 3 had been kind to her, and the "
                                    "rest were not") == "", "prose, not a heading"
src = TMP / "book.md"
src.write_text("# Chapter 7: Dusk\n\nMira walked.\n\n# Chapter 7.5: Interlude\n\n"
               "Bram waited.\n\n# Chapter 8: Dawn\n\nMira returned.\n",
               encoding="utf-8")
parsed = ingest.parse_manuscript(src)
assert [(p.ordinal, p.label) for p in parsed] == [(1, "7"), (2, "7.5"), (3, "8")], \
    [(p.ordinal, p.label) for p in parsed]
print("a heading's own number is kept: 7, 7.5, 8 at positions 1, 2, 3 OK")

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Ashfall')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO works (id, story_id, title, source_path) "
            "VALUES (1, 1, 'Book', ?)", (str(src),))
con.commit()
ingest.sync_work(con, 1, src)
con.commit()
rows = con.execute("SELECT id, ordinal, label, role FROM chapters ORDER BY ordinal"
                   ).fetchall()
assert [r["label"] for r in rows] == ["7", "7.5", "8"]
assert {r["role"] for r in rows} == {"manuscript"}, "every chapter starts as manuscript"
assert db.chapter_no(rows[1]) == "7.5"
assert db.chapter_no({"label": "", "ordinal": 4}) == "4"
ids = [r["id"] for r in rows]
r = c.get(f"/world/1/chapter/{ids[1]}")
assert r.status_code == 200 and "Ch 7.5" in r.text
assert "Ch 7.5" in c.get("/world/1/pick/chapter.json").text
print("the label is stored on sync, and the chapter page and picker show it OK")

# ------------------------------------------------ the three classifications
assert [k for k, _ in db.CHAPTER_ROLES] == ["manuscript", "reference", "excluded"]
con.execute("INSERT INTO entities (id, world_id, type, name, status, "
            "entity_state) VALUES (1, 1, 'character', 'Bram', 'canon', 'active')")
con.commit()
mentions.reindex_world(con, 1)
con.commit()
assert con.execute("SELECT COUNT(*) n FROM mentions WHERE chapter_id=?",
                   (ids[1],)).fetchone()["n"] == 1

# REFERENCE: still read and counted, no longer part of the story's order.
r = c.post(f"/world/1/chapter/{ids[1]}/role", data={"role": "reference"},
           follow_redirects=False)
assert r.status_code == 303
con = db.connect()
assert mentions.reading_order(con, 1) == [ids[0], ids[2]]
assert ids[1] in [d["chapter_id"] for d in scan.deltas(con, 1)]
assert con.execute("SELECT COUNT(*) n FROM mentions WHERE chapter_id=?",
                   (ids[1],)).fetchone()["n"] == 1
print("reference material is read and counted, and is not in the story's order OK")

# EXCLUDED: not scanned, not counted, not in the census.
c.post(f"/world/1/chapter/{ids[1]}/role", data={"role": "excluded"})
con = db.connect()
assert ids[1] not in [d["chapter_id"] for d in scan.deltas(con, 1)]
assert ids[1] not in [ch["id"] for ch in scan.chapters_of(con, 1)]
assert ids[1] not in [ch["id"] for ch in census._chapters(con, 1)]
assert con.execute("SELECT COUNT(*) n FROM mentions WHERE chapter_id=?",
                   (ids[1],)).fetchone()["n"] == 0, "an excluded chapter still counts"
assert mentions.reading_order(con, 1) == [ids[0], ids[2]]
print("an excluded chapter is not scanned, counted or in the census OK")

r = c.post(f"/world/1/chapter/{ids[1]}/role", data={"role": "nonsense"},
           follow_redirects=False)
assert con.execute("SELECT role FROM chapters WHERE id=?",
                   (ids[1],)).fetchone()["role"] == "excluded"

# A re-sync keeps the classification: it is the author's, not the file's.
ingest.sync_work(con, 1, src)
con.commit()
assert con.execute("SELECT role FROM chapters WHERE id=?",
                   (ids[1],)).fetchone()["role"] == "excluded"

# THE WHOLE MANUSCRIPT at once, from the admin page.
page = c.get("/world/1/manuscripts").text
assert "Mixed" in page, "a manuscript whose chapters differ reads Mixed"
r = c.post("/works/1/edit", data={"title": "Book", "order": "0",
                                  "story_id": "1", "role": "reference"},
           follow_redirects=False)
assert r.status_code == 303
con = db.connect()
assert {r["role"] for r in con.execute("SELECT role FROM chapters")} == {"reference"}
assert mentions.reading_order(con, 1) == []
# Blank leaves every chapter as it is.
c.post("/works/1/edit", data={"title": "Book", "order": "0", "story_id": "1",
                              "role": ""})
con = db.connect()
assert {r["role"] for r in con.execute("SELECT role FROM chapters")} == {"reference"}
assert "Reference material" in c.get("/world/1/manuscripts").text
print("a manuscript is classified whole from the admin page, and a re-sync "
      "keeps it OK")
print("all chapter-role tests passed")
