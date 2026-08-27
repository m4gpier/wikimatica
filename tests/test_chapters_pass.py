"""Chapters pass: Read > Chapters is a shelf of books, a book keeps the
sortable chapter table, and a chapter page IS the writing — prose in the main
column with every known name marked in place, and the whole wiki apparatus
moved into the margin beside it."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import pages
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
# Two stories, three books — the shape that made a flat chapter list wrong.
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'Main Story', 0)")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'Side Stories', 1)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'The Long Book', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (2, 'A Short Diary', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (2, 'Nothing Here Yet', 1)")
TEXT = ("Rell walked into the hall. Sabin was already waiting there.\n\n"
        "Rell said nothing. The Thornwood was two days behind them, and Sabin "
        "knew it.")
for i in (1, 2, 3):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, ?, ?)", (i, f"Chapter {i}", TEXT, f"h{i}"))
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (2, 1, 'Entry One', ?, 'd1')", (TEXT,))
# One scanned chapter, one clocked chapter, so the shelf has something to say.
con.execute("UPDATE chapters SET last_extracted_hash=content_hash WHERE ordinal=1 AND work_id=1")
con.execute("UPDATE chapters SET story_day=0 WHERE ordinal=1 AND work_id=1")
for name, typ in (("Rell", "character"), ("Sabin", "character"),
                  ("Thornwood", "location")):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, ?, ?, 'active', ?)", (typ, name, time.time()))
con.commit()
rell = con.execute("SELECT id FROM entities WHERE name='Rell'").fetchone()["id"]
ch1 = con.execute("SELECT id FROM chapters WHERE work_id=1 AND ordinal=1").fetchone()["id"]

# --- (1) the shelf ---
page = c.get("/world/1/chapters").text
assert "Main Story" in page and "Side Stories" in page, "books group under their story"
for title in ("The Long Book", "A Short Diary", "Nothing Here Yet"):
    assert title in page, title
assert '/world/1/book/1' in page and '/world/1/book/3' in page
# A book with no chapters still gets a card — that is the one you go looking for.
assert "Nothing ingested into this" in page   # the copy wraps in the template
# State is on the card, not a column to compare: scanned and clocked.
assert "2 unscanned" in page and "1/3 clocked" in page
assert 'class="bk-bar"' in page
print("book shelf OK")

# --- (2) a book keeps the sortable table, scoped to itself ---
page = c.get("/world/1/book/1").text
assert "Chapter 1" in page and "Chapter 3" in page
assert "Entry One" not in page, "another book's chapters must not leak in"
assert "chSort(" in page and 'class="fbar"' in page, "sortable table + shared filter bar"
assert "read from the start" in page
assert c.get("/world/1/book/999").status_code == 404
print("book view OK")

# --- (3) the chapter page is the prose, marked in place ---
page = c.get(f"/world/1/chapter/{ch1}").text
assert 'class="ch-read"' in page and 'class="ch-margin"' in page
# Every occurrence, not just the first: Rell and Sabin are each named twice.
assert page.count('class="cmark ct-character"') == 4, page.count('class="cmark ct-character"')
assert 'class="cmark ct-location"' in page
assert f'href="/world/1/entity/{rell}"' in page
# The margin carries the apparatus, and the switches are built from what the
# chapter actually contains.
assert 'class="mk-row ct-character"' in page and 'class="mk-row ct-location"' in page
for panel in ('id="story-time"', 'id="cast"'):
    assert panel in page, panel
# The prose is no longer folded away behind a summary.
assert "<summary" not in page.split('class="ch-read"')[1].split("</article>")[0]
# Breadcrumb leads back through the book it belongs to.
assert '/world/1/book/1' in page
print("chapter reading view OK")

# --- (4) the marker only marks what the link map knows ---
lmap = pages.link_map(con, 1)
assert lmap["types"][rell] == "character", "link_map carries types for tinting"
seen = []
out = pages.linkify_text(lmap, "Rell met Rell.", once=False,
                         attrs=lambda eid: seen.append(eid) or ' data-x="1"')
assert out.count("<a") == 2 and len(seen) == 2, out
assert pages.linkify_text(lmap, "Rell met Rell.").count("<a") == 1, "once=True unchanged"
print("linkify attrs + every-occurrence mode OK")

print("all chapters-pass tests passed")
