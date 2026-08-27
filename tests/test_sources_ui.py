"""Source-adding UI: note capture, upload, paste, demo world, scan hardening."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

import wikimatica.web as web
from wikimatica.app import app
from wikimatica.routers import library as library_mod

tmp = Path(tempfile.mkdtemp())
web.MANUSCRIPTS_DIR = tmp / "manuscripts"
library_mod.MANUSCRIPTS_DIR = web.MANUSCRIPTS_DIR
web.MANUSCRIPTS_DIR.mkdir(parents=True)

c = TestClient(app)
con = db.connect()

# World with an explicit folder inside the temp area.
world_dir = tmp / "manuscripts" / "Testland"
r = c.post("/worlds", data={"name": "Testland", "source_folder": str(world_dir)},
           follow_redirects=False)
assert r.status_code == 303
wid = con.execute("SELECT id FROM worlds WHERE name='Testland'").fetchone()["id"]

# --- Note capture: file written, category registered, page shows it.
r = c.post(f"/world/{wid}/notes/capture",
           data={"body": "The moon is hollow.", "category": "Cosmology"},
           follow_redirects=False)
assert r.status_code == 303, r.status_code
note_file = world_dir / "_notes" / "Cosmology.md"
assert note_file.is_file() and "The moon is hollow." in note_file.read_text(encoding="utf-8")
row = con.execute(
    "SELECT s.timeline FROM works w JOIN stories s ON w.story_id=s.id "
    "WHERE w.title='Cosmology' AND s.world_id=?", (wid,)).fetchone()
assert row and row["timeline"] == "supplemental", row and dict(row)
r = c.get(f"/world/{wid}/notes")
assert r.status_code == 200 and "Cosmology" in r.text

# --- Paste into a new story.
r = c.post(f"/world/{wid}/paste", data={
    "title": "The Fall", "text": "Chapter 1\n\nIt began with rain.",
    "story_id": "", "new_story": "Legends"}, follow_redirects=False)
assert r.status_code == 303 and f"/world/{wid}/scan" in r.headers["location"]
pasted = list(world_dir.glob("01 - Legends/*.md"))
assert len(pasted) == 1 and pasted[0].name == "01 - The Fall.md", pasted

# --- Upload a .txt into that existing story.
r = c.post(f"/world/{wid}/upload",
           data={"story_id": str(con.execute(
               "SELECT id FROM stories WHERE name='Legends'").fetchone()["id"]),
               "new_story": ""},
           files={"file": ("Second Tale.txt", b"Chapter 1\n\nSwords and so on.",
                           "text/plain")},
           follow_redirects=False)
assert r.status_code == 303, (r.status_code, r.text[:300])
assert (world_dir / "01 - Legends" / "02 - Second Tale.txt").is_file(), \
    list((world_dir / "01 - Legends").iterdir())

# Unsupported extension is refused politely.
r = c.post(f"/world/{wid}/upload", data={"story_id": "", "new_story": ""},
           files={"file": ("evil.exe", b"MZ", "application/octet-stream")})
assert r.status_code == 400, r.status_code

# --- Scan preview: sees pasted+uploaded chapters, and a broken work only warns.
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (?, 'Broken', 9)", (wid,))
sid = con.execute("SELECT id FROM stories WHERE name='Broken'").fetchone()["id"]
bad = tmp / "corrupt.docx"
bad.write_text("not a docx", encoding="utf-8")
con.execute("INSERT INTO works (story_id, title, source_path, ord) VALUES (?, ?, ?, 0)",
            (sid, "Corrupt Work", str(bad), ))
con.execute("INSERT INTO works (story_id, title, source_path, ord) VALUES (?, ?, ?, 1)",
            (sid, "Ghost Work", str(tmp / "nope.docx")))
con.commit()
r = c.get(f"/world/{wid}/scan")
assert r.status_code == 200, r.status_code
assert "Some sources were skipped" in r.text
assert "Corrupt Work" in r.text and "Ghost Work" in r.text
assert "The Fall" in r.text or "Second Tale" in r.text  # good works still previewed
assert "Cosmology" in r.text  # notes offered to the scan too

# --- Demo world: copies the bundled manuscript, registers, redirects to scan.
demo_src = tmp / "demo"
demo_src.mkdir()
(demo_src / "01 - Tiny Tale.md").write_text(
    "# Chapter 1\n\nA tiny demo tale about one Knight.\n", encoding="utf-8")
library_mod.DEMO_DIR = demo_src
r = c.post("/demo", follow_redirects=False)
assert r.status_code == 303 and "/scan" in r.headers["location"], r.status_code
did = con.execute("SELECT id, source_folder FROM worlds WHERE name=?",
                  (library_mod.DEMO_WORLD_NAME,)).fetchone()
assert did and (Path(did["source_folder"]) / "01 - Tiny Tale.md").is_file()
r2 = c.post("/demo", follow_redirects=False)  # idempotent: reuse, don't duplicate
assert r2.headers["location"] == f"/world/{did['id']}/scan", r2.headers["location"]

print("source-adding UI OK: capture, paste, upload, hardening, demo")
