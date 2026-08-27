"""Folder auto-discovery test: layout -> stories/works, idempotent."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from docx import Document

from wikimatica import ingest

root = Path(tempfile.mkdtemp()) / "Testworld"
(root / "01 - Main Story").mkdir(parents=True)
(root / "1A - Side Tale").mkdir()
(root / "02 - Second Arc").mkdir()
(root / "A - Worldbuilding Extras").mkdir()
(root / "_notes").mkdir()
d = Document()
d.add_heading("Chapter 1", 1)
d.add_paragraph("Kaeli walks.")
d.save(str(root / "01 - Main Story" / "01 - First Book.docx"))
d.save(str(root / "1A - Side Tale" / "01 - Interlude.docx"))
d.save(str(root / "02 - Second Arc" / "01 - Later Book.docx"))
d.save(str(root / "A - Worldbuilding Extras" / "01 - Appendix.docx"))
d.save(str(root / "Loose Draft.docx"))

con = db.connect()
con.execute("INSERT INTO worlds (name, source_folder) VALUES ('Testworld', ?)", (str(root),))
con.commit()

added = ingest.discover_world(con, 1, root)
print("added:", added)
rows = [tuple(r) for r in con.execute(
    "SELECT s.name, s.ord, s.sub, s.timeline, w.title FROM works w "
    "JOIN stories s ON w.story_id=s.id"
).fetchall()]
for r in rows:
    print(r)
assert ("Main Story", 1, "", "main", "First Book") in rows, rows
assert ("Side Tale", 1, "A", "side", "Interlude") in rows, rows
assert ("Second Arc", 2, "", "main", "Later Book") in rows, rows
assert ("Worldbuilding Extras", 0, "A", "supplemental", "Appendix") in rows, rows
assert any(r[4] == "Loose Draft" for r in rows), rows

# Timeline order: mainline 1, then 1A side, then 2. Supplemental excluded.
from wikimatica import mentions
order = mentions.reading_order(con, 1)
titles = [con.execute(
    "SELECT w.title FROM chapters c JOIN works w ON c.work_id=w.id WHERE c.id=?",
    (cid,)).fetchone()["title"] for cid in order]
# Chapters exist only after sync; sync all works first.
for w in con.execute("SELECT id, source_path FROM works").fetchall():
    ingest.sync_work(con, w["id"], Path(w["source_path"]))
order = mentions.reading_order(con, 1)
titles = [con.execute(
    "SELECT w.title FROM chapters c JOIN works w ON c.work_id=w.id WHERE c.id=?",
    (cid,)).fetchone()["title"] for cid in order]
print("timeline order:", titles)
assert "Appendix" not in titles, titles
assert titles.index("First Book") < titles.index("Interlude") < titles.index("Later Book"), titles

added2 = ingest.discover_world(con, 1, root)
assert added2 == [], added2
print("re-discovery is idempotent. OK")

# Helper files never register: README.* and the drop-here markers stay on
# disk (they are documentation) but out of the works list.
(root / "01 - Main Story" / "DROP YOUR .DOCX FILES HERE.txt").write_text(
    "Put manuscripts in this folder.", encoding="utf-8")
(root / "README.md").write_text("# About this world", encoding="utf-8")
added3 = ingest.discover_world(con, 1, root)
assert added3 == [], added3
titles_now = [r["title"] for r in con.execute("SELECT title FROM works")]
assert "DROP YOUR .DOCX FILES HERE" not in titles_now, titles_now
assert "README" not in titles_now, titles_now

# One already registered by the older discovery gets unregistered when it
# was never scanned…
sid = con.execute("SELECT id FROM stories WHERE name='Main Story'").fetchone()["id"]
cur = con.execute(
    "INSERT INTO works (story_id, title, source_path, ord) VALUES (?, ?, ?, 99)",
    (sid, "DROP YOUR .DOCX FILES HERE",
     str(root / "01 - Main Story" / "DROP YOUR .DOCX FILES HERE.txt")))
con.execute("INSERT INTO chapters (work_id, ordinal, text) VALUES (?, 1, 'guide')",
            (cur.lastrowid,))
con.commit()
added4 = ingest.discover_world(con, 1, root)
assert any("unregistered helper" in a for a in added4), added4
titles_now = [r["title"] for r in con.execute("SELECT title FROM works")]
assert "DROP YOUR .DOCX FILES HERE" not in titles_now, titles_now

# …but one the author actually scanned is left alone.
cur = con.execute(
    "INSERT INTO works (story_id, title, source_path, ord) VALUES (?, 'README', ?, 98)",
    (sid, str(root / "README.md")))
con.execute("INSERT INTO chapters (work_id, ordinal, text, last_extracted_hash) "
            "VALUES (?, 1, 'scanned readme', 'somehash')", (cur.lastrowid,))
con.commit()
ingest.discover_world(con, 1, root)
assert con.execute("SELECT 1 FROM works WHERE title='README'").fetchone(), \
    "a scanned helper work must survive"
print("helper files skipped + unregistered. OK")
