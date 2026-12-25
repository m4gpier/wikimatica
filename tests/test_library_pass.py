"""Library pass (plan item (r)): the front door is a shelf of worlds carrying
what each one needs from you, and per-world sources moved to that world's own
admin page instead of being folded into the app's landing for every world."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app
from wikimatica.routers import library as lib_routes
from wikimatica.routers.library import _world_state

# The landing route registers a world per folder in the manuscripts dir. Point
# it at an empty temp dir, or this test would see the developer's own worlds
# (and their demo world, which is exactly what test (6) is about).
lib_routes.MANUSCRIPTS_DIR = Path(tempfile.mkdtemp())

c = TestClient(app)
con = db.connect()
root = Path(tempfile.mkdtemp())
con.execute("INSERT INTO worlds (name, source_folder) VALUES ('Written', ?)", (str(root),))
con.execute("INSERT INTO worlds (name, source_folder) VALUES ('Empty', ?)",
            (str(Path(tempfile.mkdtemp())),))
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'Main', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'The Book', 0)")
for i in (1, 2, 3, 4):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'Rell walked.', ?)", (i, f"Ch{i}", f"h{i}"))
# Two of four scanned, so the bar has something to say.
con.execute("UPDATE chapters SET last_extracted_hash=content_hash WHERE ordinal<=2")
for n in ("Rell", "Sabin"):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, 'character', ?, 'active', ?)", (n, time.time()))
con.commit()

# --- (1) the state a card shows is computed in ONE place ---
st = _world_state(con, 1)
assert st == {"chapters": 4, "scanned": 2, "stubs": 2, "outdated": 0}, st
assert _world_state(con, 2)["chapters"] == 0

# --- (2) the shelf ---
page = c.get("/").text
assert page.count('class="wl-card"') == 2, "exactly the two worlds this test made"
assert ">Written<" in page and ">Empty<" in page
assert "2 to scan" in page, "the card says what needs running"
assert "2 stubs" in page
assert 'class="wl-bar"' in page and "50.0%" in page, "scanned progress"
# Every number is a link to the page that clears it.
assert '/world/1/scan" class="pill warn"' in page
assert '/world/1/todo" class="pill"' in page
# A world with no writing gets the way in, right on its card.
assert "Add the first manuscript" in page and "/world/2/manuscripts" in page
# And the front door no longer carries every world's manuscripts.
assert "Sources &amp; structure" not in page
assert "/world/1/upload" not in page and "/worlds/1/tone" not in page
print("world shelf OK")

# --- (3) sources live on the world they describe ---
# MANUSCRIPTS IS ITS OWN DESTINATION (2026-12-19): it was a section of World
# settings, which now only links to it.
admin = c.get("/world/1/manuscripts").text
assert "<h1>Manuscripts</h1>" in admin
assert 'href="/world/1/manuscripts"' in c.get("/world/1/admin").text
for probe in ("/world/1/upload", "/world/1/paste", "/worlds/1/tone",
              "/worlds/1/stories", "The Book"):
    assert probe in admin, probe
print("sources on the Manuscripts page OK")

# --- (4) editing sources comes back to the world, not to the library ---
r = c.post("/worlds/1/tone", data={"tone": "wry"}, follow_redirects=False)
assert r.headers["location"] == "/world/1/manuscripts", r.headers["location"]
r = c.post("/worlds/1/stories", data={"name": "Side", "ord": "1"},
           follow_redirects=False)
assert r.headers["location"] == "/world/1/manuscripts"
sid = con.execute("SELECT id FROM stories WHERE name='Side'").fetchone()["id"]
r = c.post(f"/stories/{sid}/works",
           data={"title": "A Work", "source_path": "x.md", "ord": "0"},
           follow_redirects=False)
assert r.headers["location"] == "/world/1/manuscripts", r.headers["location"]
# Creating a WORLD is a library action and still lands on the library.
r = c.post("/worlds", data={"name": "Third", "source_folder": str(root / "third")},
           follow_redirects=False)
assert r.headers["location"] == "/"
print("source edits return to the world OK")


# --- (5) system settings vs world settings are named as a pair ---
# ONE SETTINGS WITH SECTIONS (his ruling, 2026-09-03). They used to be two
# pages named as a pair, each with a paragraph pointing at the other; they are
# tabs now, and the tabs say it without a sentence.
sysp = c.get("/settings").text
assert "<h1" in sysp and ">Settings<" in sysp
assert "System settings" not in sysp, "one name, not two"
adm = c.get("/world/1/admin").text
assert "Settings · Written" in adm
assert 'href="/settings"' in adm and "sect-tab" in adm
print("settings is one destination with sections OK")

# --- (6) the demo offer disappears once the demo world exists ---
assert "Alice in Wonderland" in c.get("/").text
con.execute("INSERT INTO worlds (name) VALUES ('Wonderland (demo)')")
con.commit()
assert "Alice in Wonderland" not in c.get("/").text, "no offer to rebuild what is there"
con.execute("DELETE FROM worlds WHERE name='Wonderland (demo)'")
con.commit()
# ...and dismissable for good: the X sets a DB setting, not a cookie, and the
# Setup wizard keeps its own offer regardless.
assert 'action="/demo/dismiss"' in c.get("/").text
r = c.post("/demo/dismiss", follow_redirects=False)
assert r.status_code == 303
assert "Want a demo world?" not in c.get("/").text
assert "demo" in c.get("/setup?step=5").text.lower(), "setup still offers it"
import wikimatica.db as db_mod
with_con = db.connect()
db_mod.set_setting(with_con, "demo_dismissed", "0")
with_con.commit(); with_con.close()
print("demo offer is conditional + dismissable OK")

# --- (7) deleting a world takes everything Wikimatica built, and no writing ---
src = Path(tempfile.mkdtemp())
(src / "keep.md").write_text("Chapter 1\n\nRell walked.", encoding="utf-8")
con.execute("INSERT INTO worlds (name, source_folder) VALUES ('Doomed', ?)", (str(src),))
wid = con.execute("SELECT id FROM worlds WHERE name='Doomed'").fetchone()["id"]
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (?, 'S', 0)", (wid,))
sid = con.execute("SELECT id FROM stories WHERE world_id=?", (wid,)).fetchone()["id"]
con.execute("INSERT INTO works (story_id, title, ord) VALUES (?, 'W', 0)", (sid,))
kid = con.execute("SELECT id FROM works WHERE story_id=?", (sid,)).fetchone()["id"]
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (?, 1, 'C', 'text', 'h')", (kid,))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (?, 'character', 'Doomed Rell', 'active', ?)", (wid, time.time()))
eid = con.execute("SELECT id FROM entities WHERE world_id=?", (wid,)).fetchone()["id"]
con.execute("INSERT INTO entity_types (world_id, key, label, color) "
            "VALUES (?, 'skill', 'Skill', '#888888')", (wid,))
con.execute("INSERT INTO facts (entity_id, statement, status) VALUES (?, 'x', 'canon')",
            (eid,))
# A run with a token_log row and a run_event: the FK web the first delete
# tripped on (token_log references runs, and was deleted after them).
con.execute("INSERT INTO runs (world_id, kind, model, status, created_at) "
            "VALUES (?, 'scan', 'm', 'done', 0)", (wid,))
rid = con.execute("SELECT id FROM runs WHERE world_id=?", (wid,)).fetchone()["id"]
con.execute("INSERT INTO token_log (run_id, task, model, world_id, input_tokens, "
            "output_tokens, created_at) VALUES (?, 'scan', 'm', ?, 1, 1, 0)", (rid, wid))
con.execute("INSERT INTO run_events (run_id, label, status, created_at) "
            "VALUES (?, 'x', 'ok', 0)", (rid,))
con.commit()

# The one action with no way back sits behind a drawer, not open on the page.
adm = c.get(f"/world/{wid}/admin").text
dz = adm.split('class="dz-drawer"')[1].split("</details>")[0]
assert "<summary" in dz and f"/world/{wid}/delete" in dz, "delete lives inside it"
assert "<details class=\"dz-drawer\"" in adm and "dz-drawer\" open" not in adm,     "and it starts closed"
# Reset keeps its place: it is the one you can come back from.
assert f'/world/{wid}/reset' in adm.split('class="dz-drawer"')[0]

# The wrong name aborts.
r = c.post(f"/world/{wid}/delete", data={"confirm_name": "nope"}, follow_redirects=False)
assert r.status_code == 400 and con.execute(
    "SELECT COUNT(*) n FROM worlds WHERE id=?", (wid,)).fetchone()["n"] == 1

r = c.post(f"/world/{wid}/delete", data={"confirm_name": "Doomed"},
           follow_redirects=False)
assert r.status_code == 303 and r.headers["location"].startswith("/?msg=")
for table, where in (("worlds", "id=?"), ("stories", "world_id=?"),
                     ("entities", "world_id=?"), ("entity_types", "world_id=?")):
    n = con.execute(f"SELECT COUNT(*) n FROM {table} WHERE {where}", (wid,)).fetchone()["n"]
    assert n == 0, table
assert con.execute("SELECT COUNT(*) n FROM works WHERE story_id=?",
                   (sid,)).fetchone()["n"] == 0
assert con.execute("SELECT COUNT(*) n FROM chapters WHERE work_id=?",
                   (kid,)).fetchone()["n"] == 0
assert con.execute("SELECT COUNT(*) n FROM facts WHERE entity_id=?",
                   (eid,)).fetchone()["n"] == 0
for table in ("runs", "token_log"):
    assert con.execute(f"SELECT COUNT(*) n FROM {table} WHERE world_id=?",
                       (wid,)).fetchone()["n"] == 0, table
assert con.execute("SELECT COUNT(*) n FROM run_events WHERE run_id=?",
                   (rid,)).fetchone()["n"] == 0
# The author's writing is still on disk. That is the whole point.
assert (src / "keep.md").is_file(), "deleting a world must never delete a manuscript"
print("delete world OK")

print("all library-pass tests passed (delete + scopes)")
