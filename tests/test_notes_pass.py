"""Notes pass: the page is two fenced halves — worldbuilding notes that BECOME
the wiki and author notes that only steer it — the notes themselves lead with
capture in the margin, and a filed worldbuilding note can finally be read,
edited and deleted in place instead of being write-only."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import ingest
from wikimatica.app import app

c = TestClient(app)
root = Path(tempfile.mkdtemp())
con = db.connect()
con.execute("INSERT INTO worlds (name, source_folder) VALUES ('W', ?)", (str(root),))
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'Main', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'The Book', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'One', 'Rell walked.', 'h1')")
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Rell', 'active', ?)", (time.time(),))
con.commit()

# --- (1) file two worldbuilding notes; they become a category file ---
for body in ("The northern clans brand their cattle with luck-runes.",
             "Pinklia hates the smell of lavender."):
    r = c.post("/world/1/notes/capture", data={"body": body, "category": "General"},
               follow_redirects=False)
    assert r.status_code == 303, r.status_code
assert ingest.read_notes(root, "General") == [
    "The northern clans brand their cattle with luck-runes.",
    "Pinklia hates the smell of lavender."]

page = c.get("/world/1/notes").text
# The two halves are fenced and coloured apart.
assert 'class="nb nb-canon"' in page and 'class="nb nb-steer"' in page
assert "scanned into the wiki" in page and "never scanned as text" in page
# The notes are READ BACK, not just counted.
assert "luck-runes" in page and "lavender" in page
assert 'class="src-note"' in page
print("worldbuilding notes are visible OK")

# --- (2) edit one in place; the file is rewritten ---
r = c.post("/world/1/notes/source/General",
           data={"index": "0", "original": "The northern clans brand their cattle "
                 "with luck-runes.", "body": "The northern clans brand cattle with "
                 "luck-runes, and it works."},
           follow_redirects=False)
assert r.status_code == 303
notes = ingest.read_notes(root, "General")
assert notes[0].endswith("and it works."), notes
assert notes[1] == "Pinklia hates the smell of lavender.", "its neighbour is untouched"

# --- (3) a stale edit is refused rather than landing on the wrong note ---
r = c.post("/world/1/notes/source/General",
           data={"index": "0", "original": "something else entirely",
                 "body": "clobber"}, follow_redirects=False)
assert r.status_code == 303 and "changed%20on%20disk" in r.headers["location"]
assert ingest.read_notes(root, "General")[0].endswith("and it works."), "nothing written"
print("in-place edit + stale guard OK")

# --- (4) delete one ---
r = c.post("/world/1/notes/source/General",
           data={"index": "1", "original": "Pinklia hates the smell of lavender.",
                 "action": "delete"}, follow_redirects=False)
assert r.status_code == 303
assert len(ingest.read_notes(root, "General")) == 1
# The file survives an empty category: a work row pointing at a deleted source
# is worse than an empty file.
c.post("/world/1/notes/source/General",
       data={"index": "0", "original": ingest.read_notes(root, "General")[0],
             "action": "delete"})
assert ingest.note_path(root, "General").is_file()
assert ingest.read_notes(root, "General") == []
print("delete + empty-category handling OK")

# --- (5) author notes: body editable, target picked from the shared picker ---
c.post("/world/1/notes", data={"type": "intent", "body": "Rell lies about the map."})
nid = con.execute("SELECT id FROM notes ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post(f"/world/1/notes/{nid}/file",
           data={"type": "intent", "body": "Rell lies about the map, twice."},
           follow_redirects=False)
assert r.status_code == 303
row = con.execute("SELECT body, type FROM notes WHERE id=?", (nid,)).fetchone()
assert row["body"].endswith("twice."), dict(row)

page = c.get("/world/1/notes").text
assert 'class="epick' in page, "the flat entity <select> is now the shared picker"
assert 'id="note-refile"' in page, "one refile dialog, not one picker per card"
assert page.count('class="epick-list"') == 2, "new-note margin + refile dialog only"
print("author notes editable + picker migration OK")

# --- (6) note categories sit BELOW the books on the shelf, but a plain
#         supplemental STORY is a book and stays with them ---
con.execute("INSERT INTO stories (world_id, name, ord, timeline) "
            "VALUES (1, 'Random Stories', 0, 'supplemental')")
con.execute("INSERT INTO works (story_id, title, ord) SELECT id, 'A One-Shot', 0 "
            "FROM stories WHERE name='Random Stories'")
con.commit()
# --- (6) note categories sit BELOW the books on the shelf ---
c.post("/world/1/notes/capture", data={"body": "back again", "category": "Magic"})
shelf = c.get("/world/1/chapters").text
assert 'class="bk-supp"' in shelf and "supplemental" in shelf
assert shelf.index("The Book") < shelf.index('class="bk-supp"'), "books come first"
assert "Magic" in shelf
# "Random Stories" is supplemental too, but it is a STORY of one-shots, not
# notes — it belongs with the books.
assert shelf.index("A One-Shot") < shelf.index('class="bk-supp"')
print("supplemental sources below the books OK")

print("all notes-pass tests passed")
