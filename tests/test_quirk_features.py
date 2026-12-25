"""Terminology guard, outdated-article detection, chapter pages."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import pages, terminology
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
text1 = ("The Avoisan Church ruled. Avoisan doctrine spread. The Aviosian priests argued. "
         "Aviotican zealots marched. Aviosian bells rang. " )
text2 = ("Pinklia and Bluelia trained. Goblin raids came; Goblins fled. "
         "Avoisan law held. Aviotican mobs formed. ")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 1, 'C1', ?)",
            (text1,))
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 2, 'C2', ?)",
            (text2,))
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'Avoisan Church', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Pinklia', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Bluelia', 'active')")
con.commit()

# --- terminology guard ---
clusters = terminology.find_drift(con, 1)
flat = [t for cl in clusters for t, _ in cl]
assert "Avoisan" in flat and "Aviosian" in flat and "Aviotican" in flat, clusters
assert "Pinklia" not in flat and "Bluelia" not in flat, \
    "curated similar names must stay quiet: " + str(clusters)
assert "Goblin" not in flat and "Goblins" not in flat, "plural pairs must stay quiet"
n = terminology.flag_drift(con, 1)
assert n == 1, n
assert terminology.flag_drift(con, 1) == 0, "dedupe on re-run"
flag = con.execute("SELECT detail FROM flags WHERE kind='terminology'").fetchone()
print("terminology OK:", flag["detail"])
r = c.post("/world/1/terminology", follow_redirects=False)
assert r.status_code == 303

# --- outdated-article detection ---
now = time.time()
con.execute("INSERT INTO pages (entity_id, html, kind, model, generated_at) VALUES "
            "(2, '<p>x</p>', 'prose', 'sonnet', ?)", (now - 100,))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(2, 1, 'Old fact.', ?)", (now - 200,))
for i in range(3):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
                "(2, 2, ?, ?)", (f"New fact {i}.", now - 10 + i))
con.commit()
out = pages.outdated_counts(con, 1)
assert out == {2: 3}, out
r = c.get("/world/1/entity/2")
# BOTH DIRECTIONS, EACH ITS OWN NUMBER (plan 12.2, 2026-09-03). This article
# has no recorded provenance, so the timestamp fallback answers and the page
# says so — an article that predates provenance can only be measured the old
# way, and pretending otherwise turns "I cannot tell" into "nothing changed".
assert ">outdated</span>" in r.text and "3 new" in r.text
assert "additions only" in r.text,     "an article with no provenance must say which answer it gave"
r = c.get("/world/1/wiki")
assert "+3 facts" in r.text  # the index shows the short pill form
print("outdated detection OK")

# --- chapter pages ---
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (2, 2, 4)")
con.execute("INSERT INTO events (story_id, chapter_id, description) VALUES "
            "(1, 2, 'Pinklia trains with Bluelia.')")
con.execute("INSERT INTO threads (story_id, description, planted_chapter, status) VALUES "
            "(1, 'Why do the bells ring?', 2, 'open')")
con.commit()
# /chapters is the shelf of BOOKS; the chapter list lives inside a book.
# ("C2" used to pass here by accident — it matches a theme hex in base.html.)
r = c.get("/world/1/chapters")
assert r.status_code == 200 and '/world/1/book/1' in r.text
assert 'class="bk-title">B<' in r.text, "the work is on the shelf by name"
r = c.get("/world/1/book/1")
assert r.status_code == 200 and ">C2</a>" in r.text
ch2 = con.execute("SELECT id FROM chapters WHERE ordinal=2").fetchone()["id"]
r = c.get(f"/world/1/chapter/{ch2}")
assert r.status_code == 200
for probe in ["Cast present", "Pinklia", "×4", "trains with", "Why do the bells ring?",
              'class="ch-btn" href="/world/1/chapter/1">← Previous']:
    assert probe in r.text, f"missing: {probe}"
assert 'entity/3">Bluelia</a>' in r.text, "event text must be auto-linked"
print("chapter pages OK")
print("all quirk-feature tests passed")
