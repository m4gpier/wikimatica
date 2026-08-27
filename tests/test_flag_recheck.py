"""Flags are conditions, not history: every kind raised mechanically is
re-verified mechanically, and one whose condition is gone disappears."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import flagcheck
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
chs = []
for i in range(1, 5):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, ?, ?)",
                (i, f"Ch{i}", "Julia's day. Julia walked. Foobar met Foobaz twice.", f"h{i}"))
    chs.append(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Julia', 'active', ?)", (time.time(),))
julia = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()


def flag(kind, detail, eid=None):
    con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) "
                "VALUES (?, ?, ?, 1)", (kind, detail, eid))
    fid = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    con.commit()   # the routes read on their own connection
    return fid


def alive(fid):
    return bool(con.execute("SELECT 1 FROM flags WHERE id=?", (fid,)).fetchone())


# --- retirement strays: the flag counts, so recount ---
con.execute("UPDATE entities SET retired_after_chapter=? WHERE id=?", (chs[1], julia))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'Julia repainted the gate.', ?)",
            (julia, chs[3], time.time()))
stray = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()
f_stray = flag("continuity",
               'Julia retired after Ch 2 but still holds 1 fact from later '
               'chapters that refine could not place (first: "Julia repainted")',
               julia)
assert flagcheck.recheck(con, 1) == {}, "the condition still holds"
assert alive(f_stray)
# The stray gets moved away — exactly what happened to Nate's Julia.
con.execute("UPDATE facts SET chapter_id=? WHERE id=?", (chs[0], stray))
con.commit()
assert flagcheck.recheck(con, 1) == {"continuity": 1}
assert not alive(f_stray), "a recounted-to-zero flag is gone"
print("retirement-stray flag rechecked OK")

# --- terminology: possessive pairs the scanner no longer raises ---
f_poss = flag("terminology",
              "Possible spelling drift: 'Julia' (301x) vs 'Julia's' (27x)")
f_real = flag("terminology",
              "Possible spelling drift: 'Foobar' (5x) vs 'Foobaz' (3x)")
assert flagcheck.recheck(con, 1) == {"terminology": 1}
assert not alive(f_poss), "possessives are not drift any more"
assert alive(f_real), "a cluster the scanner still finds stays flagged"
print("terminology flags rechecked OK")

# --- style: a lint complaint ends when the page lints clean ---
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (?, 'prose', ?, ?)",
            (julia, "<p>An em-dash — right here.</p>", time.time()))
con.commit()
f_style = flag("style", "page failed lint after retry: em-dash at position 12",
               julia)
assert flagcheck.recheck(con, 1) == {}, "the page still fails lint"
assert alive(f_style)
con.execute("UPDATE pages SET html='<p>All clean now.</p>' WHERE entity_id=?", (julia,))
con.commit()
assert flagcheck.recheck(con, 1) == {"style": 1}
assert not alive(f_style)
print("style flag rechecked OK")

# --- quoted-fact flags end when a quoted fact stops being canon ---
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'Julia keeps a brass lantern by the door.', ?)",
            (julia, chs[0], time.time()))
lit = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()
f_cur = flag("curated-fact",
             'Refinement judged your authorial fact duplicated or superseded: '
             '"Julia keeps a brass lantern by the door."', julia)
assert flagcheck.recheck(con, 1) == {}, "the fact is still canon"
assert alive(f_cur)
con.execute("UPDATE facts SET status='obsolete' WHERE id=?", (lit,))
con.commit()
assert flagcheck.recheck(con, 1) == {"curated-fact": 1}
assert not alive(f_cur)
print("quoted-fact flags rechecked OK")

# --- the author's own dismissals are never resurrected or deleted ---
f_dis = flag("terminology", "Possible spelling drift: 'Gone' (9x) vs 'Goen' (2x)")
con.execute("UPDATE flags SET status='dismissed' WHERE id=?", (f_dis,))
con.commit()
flagcheck.recheck(con, 1)
assert alive(f_dis), "a dismissed flag is the author's memory; leave it alone"
assert con.execute("SELECT status FROM flags WHERE id=?", (f_dis,)).fetchone()[
    "status"] == "dismissed"
print("dismissed flags untouched OK")

# --- and it runs where it matters: viewing Health, and the cleanup ---
f_again = flag("terminology", "Possible spelling drift: 'Julia' (9x) vs 'Julia's' (2x)")
c.get("/world/1/health")
assert not alive(f_again), "Health verifies before it shows"
f_more = flag("terminology", "Possible spelling drift: 'Julia' (9x) vs 'Julia's' (2x)")
r = c.post("/world/1/cleanup", follow_redirects=False)
assert not alive(f_more)
assert "stale%20flag" in r.headers["location"], r.headers["location"]
print("wired into Health and cleanup OK")

print("all flag-recheck tests passed")
