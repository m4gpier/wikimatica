"""A world saved as a folder of its own: one world's record, its artwork
and its manuscripts, no backend settings, and openable on the next start."""
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db
from wikimatica import db_next as dn

_ROOT = Path(tempfile.mkdtemp())
HOME_DB = _ROOT / "t.db"
db.DB_PATH = HOME_DB
dn.DB_PATH = None
db.init()
dn.init()

from wikimatica import web  # noqa: E402
import wikimatica.routers.library as lib_routes  # noqa: E402
from wikimatica import themes, profiles  # noqa: E402

web.PORTRAITS_DIR = _ROOT / "portraits"
web.EXPORT_DIR = _ROOT / "export"
web.MANUSCRIPTS_DIR = _ROOT / "manuscripts"
lib_routes.MANUSCRIPTS_DIR = web.MANUSCRIPTS_DIR
web.MANUSCRIPTS_DIR.mkdir()
web.PORTRAITS_DIR.mkdir()
themes.USER_DIR = _ROOT / "themes"
profiles.USER_DIR = _ROOT / "profiles"

from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import project  # noqa: E402

assert project.ACTIVE is None, "no pointer, so the Library's own record is open"
c = TestClient(app, follow_redirects=False)
con = db.connect()
now = time.time()
mine = web.MANUSCRIPTS_DIR / "Westmere"
mine.mkdir()
(mine / "book.txt").write_text("Chapter 1\n\nEleanor rode out.", encoding="utf-8")
for wid, name, folder in ((1, "Westmere", str(mine)), (2, "Other", None)):
    con.execute("INSERT INTO worlds (id, name, source_folder) VALUES (?, ?, ?)",
                (wid, name, folder))
    con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (?, ?, 'S', 0)",
                (wid, wid))
    con.execute("INSERT INTO works (id, story_id, title, ord, source_path) "
                "VALUES (?, ?, 'B', 0, ?)",
                (wid, wid, str(mine / "book.txt") if wid == 1 else None))
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?, ?, 1, 'One', 'Eleanor rode out.', ?)",
                (wid, wid, str(wid)))
    con.execute("INSERT INTO entities (id, world_id, type, name, status, "
                "created_at) VALUES (?, ?, 'character', ?, 'canon', ?)",
                (wid, wid, "Eleanor" if wid == 1 else "Stranger", now))
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status) "
                "VALUES (?, ?, 'A fact.', 'canon')", (wid, wid))
db.set_setting(con, "provider_gemini_api", json.dumps({"api_key": "SECRET-KEY"}))
db.set_setting(con, "site:1", json.dumps({"enabled": True, "cutoff_chapter_id": 1,
                                           "pinned": [1], "slugs": {"1": "elle"}}))
db.set_setting(con, "site:2", json.dumps({"enabled": True}))
# A SECTION HE EDITED BY HAND. The table that holds it is made the first time
# anything asks about one, so nearly every real world has it - and importing a
# project that had it called a function that does not exist (found
# 2026-12-25; this fixture had no such table, so the import passed here).
from wikimatica import pages  # noqa: E402

pages._owned_table(con)
con.execute("INSERT INTO pages (entity_id, html, kind) VALUES "
            "(1, '<p>Lead.</p><h2>History</h2><p>Hers.</p>', 'prose')")
con.execute("INSERT INTO section_owned (entity_id, key, heading, html, "
            "edited_at) VALUES (1, 'history', 'History', '<p>Hers.</p>', ?)",
            (now,))
con.commit()
(web.PORTRAITS_DIR / "1.png").write_bytes(b"png")
(web.PORTRAITS_DIR / "1_1.png").write_bytes(b"png2")
(web.PORTRAITS_DIR / "2.png").write_bytes(b"other")

# --- refusals: a relative path, a foreign folder, the manuscripts folder ---
for bad, why in (("relative/path", "full path"),
                 (str(web.MANUSCRIPTS_DIR / "P"), "outside"),):
    r = c.post("/world/1/project/save", data={"dest": bad})
    assert r.status_code == 303 and why in r.headers["location"].replace("%20", " "), \
        r.headers["location"]
occupied = _ROOT / "occupied"
occupied.mkdir()
(occupied / "novel.txt").write_text("mine", encoding="utf-8")
try:
    project.save(con, 1, occupied)
    raise AssertionError("a folder holding other things must be refused")
except project.ProjectError:
    pass
assert (occupied / "novel.txt").read_text(encoding="utf-8") == "mine"
print("an unsafe destination is refused and nothing is touched OK")

# --- save: one world, its artwork, its manuscripts, no keys ---
dest = _ROOT / "projects" / "Westmere project"
r = c.post("/world/1/project/save", data={"dest": str(dest)})
assert r.status_code == 303 and "Saved" in r.headers["location"], r.headers["location"]
m = project.read(dest)
assert m["world"] == "Westmere" and m["format"] == project.FORMAT
assert m["counts"]["chapters"] == 1 and m["counts"]["entities"] == 1
assert m["counts"]["portraits"] == 2 and m["manuscripts"] == "copied"
pc = sqlite3.connect(dest / project.RECORD)
assert [r[0] for r in pc.execute("SELECT name FROM worlds")] == ["Westmere"]
assert [r[0] for r in pc.execute("SELECT name FROM entities")] == ["Eleanor"]
assert pc.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 1
assert pc.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 1
keys = {r[0] for r in pc.execute("SELECT key FROM settings")}
assert "site:1" in keys and "site:2" not in keys
assert not any(k.startswith("provider_") for k in keys), "no backend settings"
blob = (dest / project.RECORD).read_bytes()
assert b"SECRET-KEY" not in blob, "no key leaves with the folder"
src = pc.execute("SELECT source_folder FROM worlds").fetchone()[0]
assert Path(src) == dest / "manuscripts" / "Westmere"
wp = pc.execute("SELECT source_path FROM works").fetchone()[0]
assert Path(wp) == dest / "manuscripts" / "Westmere" / "book.txt" and Path(wp).is_file()
pc.close()
assert sorted(p.name for p in (dest / "portraits").iterdir()) == ["1.png", "1_1.png"]
# The live record is as it was.
assert con.execute("SELECT COUNT(*) n FROM worlds").fetchone()["n"] == 2
assert con.execute("SELECT COUNT(*) n FROM entities").fetchone()["n"] == 2
assert db.get_setting(con, "provider_gemini_api")
assert (mine / "book.txt").is_file()
print("a saved project holds one world and no keys; the Library is untouched OK")

# --- saving again replaces it; another world may not take the folder ---
con.execute("INSERT INTO entities (id, world_id, type, name, status, created_at) "
            "VALUES (3, 1, 'location', 'Westmere Hall', 'canon', ?)", (now,))
con.commit()
assert project.save(con, 1, dest)["counts"]["entities"] == 2
try:
    project.save(con, 2, dest)
    raise AssertionError("another world's project folder must be refused")
except project.ProjectError:
    pass

# --- the register and the pointer ---
page = c.get("/").text
assert 'id="projects"' in page and "Westmere project" in page
r = c.post("/projects/open", data={"path": str(_ROOT / "nowhere")})
assert "not a Wikimatica project" in r.headers["location"].replace("%20", " ")
assert project.pointed() == ""
c.post("/projects/open", data={"path": str(dest)})
assert project.pointed() == str(dest) and project.pending() == str(dest)
assert "Restart to open the project" in c.get("/").text
c.post("/projects/close")
assert project.pointed() == "" and project.pending() == ""
print("the Library lists projects and a restart opens one OK")

# --- opening: this run's record and folders are the project's ---
moved = _ROOT / "elsewhere" / "Westmere moved"
moved.parent.mkdir()
dest.rename(moved)                      # the folder travelled since it was saved
project.forget(dest)
project.set_active(moved)
assert project.activate() == moved and project.ACTIVE == moved
assert db.DB_PATH == moved / project.RECORD
assert web.PORTRAITS_DIR == moved / "portraits"
assert web.MANUSCRIPTS_DIR == moved / "manuscripts"
assert project.home_dir() == _ROOT, "the register stays with the Library"
pcon = db.connect()
assert [r["name"] for r in pcon.execute("SELECT name FROM worlds")] == ["Westmere"]
# This computer's backend settings came with it...
assert "SECRET-KEY" in db.get_setting(pcon, "provider_gemini_api")
# ...and the manuscripts are found where the folder is now.
assert Path(pcon.execute("SELECT source_path FROM works").fetchone()[0]) == \
    moved / "manuscripts" / "Westmere" / "book.txt"
assert project.read(moved)["path"] == str(moved)
assert web.portrait_file(1) == moved / "portraits" / "1.png"
pcon.close()
assert project.pending() == "" and project.registered()[0]["open"]
project.set_active(None)
assert project.pending() == "library"

# --- stripping keys from a closed project ---
# Refuses while open on that project...
try:
    project.strip_keys(moved)
    assert False, "strip_keys must refuse while open"
except project.ProjectError:
    pass

# --- a pointer at a folder that has gone leaves the Library open ---
project.ACTIVE = None
project._HOME_DIR = None
db.DB_PATH = HOME_DB
web.PORTRAITS_DIR = _ROOT / "portraits"
(_ROOT / project.POINTER).write_text(str(_ROOT / "gone"), encoding="utf-8")
assert project.activate() is None and db.DB_PATH == HOME_DB
assert project.MISSING == str(_ROOT / "gone")

# ...and succeeds once closed, removing SECRET-KEY from the project DB.
removed = project.strip_keys(moved)
assert removed >= 1, removed
scon = sqlite3.connect(moved / project.RECORD)
assert scon.execute(
    "SELECT COUNT(*) FROM settings WHERE key='provider_gemini_api'"
).fetchone()[0] == 0
scon.close()
print("strip_keys cleans backend settings from a closed project OK")

# --- importing a project back into the Library ---
r = c.post("/projects/import", data={"path": str(moved)},
           follow_redirects=False)
assert r.status_code == 303 and "/world/" in r.headers["location"], r.headers
with db.connect() as con:
    names = [row["name"] for row in con.execute("SELECT name FROM worlds")]
    assert "Westmere (imported)" in names, names
    imp_id = con.execute(
        "SELECT id FROM worlds WHERE name='Westmere (imported)'"
    ).fetchone()[0]
    ents = {r["name"]: r["id"] for r in con.execute(
        "SELECT id, name FROM entities WHERE world_id=?", (imp_id,)
    ).fetchall()}
    assert "Eleanor" in ents and "Westmere Hall" in ents, ents
    from wikimatica import publish, mentions
    cfg = publish.settings(con, imp_id)
    assert cfg["cutoff_chapter_id"] == mentions.reading_order(con, imp_id)[0] != 1
    assert cfg["pinned"] == [ents["Eleanor"]]
    assert cfg["slugs"] == {str(ents["Eleanor"]): "elle"}
    assert (web.PORTRAITS_DIR / f"{ents['Eleanor']}_1.png").is_file()
    assert (web.PORTRAITS_DIR / f"{ents['Eleanor']}.png").is_file(), \
        "portrait copied and remapped to the new entity id"
    assert con.execute(
        "SELECT COUNT(*) FROM facts WHERE entity_id=?", (ents["Eleanor"],)
    ).fetchone()[0] >= 1
    owned = pages.owned_sections(con, ents["Eleanor"])
    assert [(o["key"], o["html"]) for o in owned] == \
        [("history", "<p>Hers.</p>")], \
        f"a hand-edited section comes in under the new entity id: {owned}"
print("a project folder imports back into the Library under fresh IDs OK")
print("all project-folder tests passed")
