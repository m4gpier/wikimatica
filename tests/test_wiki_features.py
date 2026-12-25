"""New wiki presentation features: search, timeline, changes, random, hover
previews, appearances, ego graph, as-of (spoiler-safe) mode, styled export."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

tmp = Path(tempfile.mkdtemp())
db.DB_PATH = tmp / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import mentions, pages
from wikimatica.app import app
import wikimatica.web as web

web.EXPORT_DIR = tmp / "export"
import wikimatica.routers.misc as misc_router

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
now = time.time()
texts = [
    "Kaeli entered the Thornwood. Kaeli feared nothing yet.",
    "Maren met Kaeli at the gate. The sealed letter waited.",
    "Kaeli read the letter. Maren wept. The Thornwood burned.",
]
for i, t in enumerate(texts, 1):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, ?, ?, ?)",
                (i, f"C{i}", t))
con.execute("INSERT INTO entities (world_id, type, name, status, summary, created_at) "
            "VALUES (1, 'character', 'Kaeli', 'active', 'A dreamer.', ?)", (now,))
con.execute("INSERT INTO entities (world_id, type, name, status, summary, created_at) "
            "VALUES (1, 'character', 'Maren', 'active', 'Keeps secrets.', ?)", (now,))
con.execute("INSERT INTO entities (world_id, type, name, status, summary, created_at) "
            "VALUES (1, 'location', 'Thornwood', 'active', 'A forest.', ?)", (now,))
# Maren first appears in chapter 2; a fact lands in chapter 3.
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (2, 3, 'Maren wept over the letter.', ?)", (now,))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (1, 1, 'Kaeli fears nothing.', ?)", (now,))
con.execute("INSERT INTO relationships (entity_a, entity_b, type, first_seen_chapter) "
            "VALUES (1, 2, 'ally', 2)")
con.execute("INSERT INTO events (story_id, chapter_id, description) "
            "VALUES (1, 3, 'The Thornwood burns down.')")
con.execute("INSERT INTO threads (story_id, description, planted_chapter, "
            "resolved_chapter, status) VALUES (1, 'What is in the letter?', 2, 3, 'paid_off')")
con.commit()
mentions.reindex_world(con, 1)
pages.refresh_stubs(con, 1)

# --- search ---
r = c.get("/world/1/search?q=letter")
assert r.status_code == 200
assert "sealed" in r.text or "letter" in r.text
assert "C2" in r.text or "Ch 2" in r.text, "chapter hit expected"
r = c.get("/world/1/search?q=wept")
assert "Maren" in r.text, "fact hit should name its entity"
print("search OK")

# --- timeline ---
r = c.get("/world/1/timeline")
assert r.status_code == 200
assert "burns down" in r.text  # 'Thornwood' itself is linkified
assert "thread planted" in r.text and "thread paid off" in r.text
print("timeline OK")

# --- recent changes ---
r = c.get("/world/1/changes")
assert r.status_code == 200
assert "Kaeli" in r.text and "+1 fact" in r.text
print("changes OK")

# --- random ---
r = c.get("/world/1/random", follow_redirects=False)
assert r.status_code == 303 and "/entity/" in r.headers["location"]
print("random OK")

# --- hover preview ---
r = c.get("/world/1/entity/2/preview.json")
d = r.json()
assert d["name"] == "Maren" and d["summary"] == "Keeps secrets." and d["mentions"] >= 2
print("preview OK")

# --- dormant is a badge on the card, not a section of its own ---
con.execute("UPDATE entities SET entity_state='dormant' WHERE id=1")
con.commit()
w = c.get("/world/1/wiki").text
assert 'id="dormant"' not in w, "no room of its own"
assert ">Dormant<" not in w, "and no portal tile for it"
assert 'data-status="dormant"' in w and 'class="pill dormant"' in w
# It sits with its own kind: the card is inside the character section.
chars = w.split('id="character"')[1].split("</details>")[0]
assert 'data-status="dormant"' in chars, "a dormant character is still a character"
# Offstage is the point, so it can never be the featured article.
feat = w.split('class="featured"')[1][:400] if 'class="featured"' in w else ""
assert 'data-status="dormant"' not in feat
con.execute("UPDATE entities SET entity_state='active' WHERE id=1")
con.commit()
print("dormant badge OK")

# --- appearances + clickable sparkline ---
r = c.get("/world/1/entity/1")
assert "Appearances" in r.text and "/world/1/chapter/" in r.text
print("appearances OK")

# --- grouped connections (infobox + full section + stub) ---
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Sella', 'active', ?)", (now,))
sella = con.execute("SELECT id FROM entities WHERE name='Sella'").fetchone()["id"]
con.execute("INSERT INTO relationships (entity_a, entity_b, type, first_seen_chapter) "
            "VALUES (1, ?, 'family sister', 1)", (sella,))
con.execute("INSERT INTO relationships (entity_a, entity_b, type, note, first_seen_chapter) "
            "VALUES (1, 3, 'enemy', 'burned it', 1)")
con.commit()
mentions.reindex_world(con, 1)
pages.refresh_stubs(con, 1)
r = c.get("/world/1/entity/1")
assert "Family" in r.text and "Sella" in r.text, "family group in infobox"
assert "Rivals &amp; enemies" in r.text, "enemy rel grouped"
assert "Allies &amp; friends" in r.text, "ally rel grouped"
assert ">Connections" in r.text
from wikimatica.pages import rel_groups as _rg
rows = con.execute(
    "SELECT r.*, ea.name a_name, eb.name b_name FROM relationships r "
    "JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
    "WHERE r.entity_a=1 OR r.entity_b=1").fetchall()
gs = {g["category"]: [x["other_name"] for x in g["rels"]] for g in _rg(rows, 1)}
assert gs["Family"] == ["Sella"] and gs["Rivals & enemies"] == ["Thornwood"] \
    and gs["Allies & friends"] == ["Maren"], gs
# stub body groups too
stub = pages.render_stub(con, 1)
assert "<h3>Family</h3>" in stub and "<h3>Rivals &amp; enemies</h3>" in stub
print("grouped connections OK")

# --- ego graph ---
d = c.get("/world/1/entity/1/graph.json").json()
labels = {n["data"]["label"] for n in d["nodes"]}
assert labels == {"Kaeli", "Maren", "Thornwood", "Sella"} and len(d["edges"]) == 3, \
    (labels, d["edges"])
print("ego graph OK")

# --- world graph carries scrubber data ---
d = c.get("/world/1/graph.json").json()
assert d["total_chapters"] == 3
assert all("first_pos" in n["data"] for n in d["nodes"])
print("graph scrubber data OK")

# --- as-of (spoiler-safe) mode: cap at chapter 1 ---
ch1 = con.execute("SELECT id FROM chapters WHERE ordinal=1").fetchone()["id"]
r = c.post("/world/1/asof", data={"chapter_id": str(ch1), "back": "/world/1/wiki"},
           follow_redirects=False)
assert r.status_code == 303 and "asof_1" in r.headers.get("set-cookie", "")

r = c.get("/world/1/wiki")
assert "SPOILER-SAFE" in r.text
assert "Maren" not in r.text, "Maren first appears in Ch 2; must be hidden at Ch 1"
assert "Kaeli" in r.text

r = c.get("/world/1/entity/2/preview.json")
assert r.status_code == 404, "hover preview must not leak unintroduced entities"

r = c.get("/world/1/entity/1")
assert "Kaeli fears nothing" in r.text
assert "dreamer" not in r.text, "summaries are written from the full corpus; hidden in as-of"

ch3 = con.execute("SELECT id FROM chapters WHERE ordinal=3").fetchone()["id"]
r = c.get(f"/world/1/chapter/{ch3}")
assert r.status_code == 403, "chapters past the cap must be blocked"

# At cap Ch 1 the thread (planted Ch 2) is hidden entirely.
r = c.get("/world/1/threads")
assert "0 open" in r.text and "0 paid off" in r.text
# At cap Ch 2 it is planted but its Ch-3 payoff is unspoiled: shows open.
ch2 = con.execute("SELECT id FROM chapters WHERE ordinal=2").fetchone()["id"]
c.post("/world/1/asof", data={"chapter_id": str(ch2), "back": "/"})
r = c.get("/world/1/threads")
assert "1 open" in r.text and "0 paid off" in r.text, \
    "a payoff past the cap must display as open"
c.post("/world/1/asof", data={"chapter_id": str(ch1), "back": "/"})

r = c.get("/world/1/timeline")
assert "burns" not in r.text, "chapter-3 events hidden at cap 1"

# facts from later chapters hidden on the entity page
r = c.get("/world/1/entity/2")
assert "wept" not in r.text

# clear the cap
r = c.post("/world/1/asof", data={"chapter_id": "", "back": "/world/1/wiki"},
           follow_redirects=False)
r = c.get("/world/1/wiki")
assert "SPOILER-SAFE" not in r.text and "Maren" in r.text
print("as-of mode OK")

# --- portraits ---
png = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c626001000000ffff03000006000557"
    "bfabd40000000049454e44ae426082")
web.PORTRAITS_DIR = tmp / "portraits"
import wikimatica.routers.entities as ent_router
r = c.post("/world/1/entity/1/portrait", files={"portrait": ("kaeli.png", png, "image/png")},
           follow_redirects=False)
assert r.status_code == 303, r.text
assert (tmp / "portraits" / "1.png").is_file()
r = c.get("/portraits/1")
assert r.status_code == 200
r = c.get("/world/1/entity/1")
assert "/portraits/1" in r.text
d = c.get("/world/1/entity/1/preview.json").json()
assert d["portrait"] == "/portraits/1"
r = c.post("/world/1/entity/1/portrait/delete", follow_redirects=False)
assert not (tmp / "portraits" / "1.png").is_file()
print("portraits OK")

# --- the website build ---
from wikimatica import publish
publish.save(con, 1, {"enabled": True})
r = c.post("/world/1/export", follow_redirects=False)
assert r.status_code == 303
out = web.EXPORT_DIR / "W"
index = (out / "index.html").read_text(encoding="utf-8")
assert "Characters" in index and "a/maren.html" in index
page = (out / "a" / "maren.html").read_text(encoding="utf-8")
assert 'class="box"' in page, "website pages carry the infobox"
assert 'href="/world/' not in page, "the website must not link back into the app"
print("website build OK")

# --- a publication cutoff leaves out what comes after it ---
publish.save(con, 1, {"cutoff_chapter_id": ch1})
c.post("/world/1/export")
index = (out / "index.html").read_text(encoding="utf-8")
assert "Maren" not in index and not (out / "a" / "maren.html").exists()
print("cutoff build OK")

con.close()
print("all wiki-feature tests passed")
