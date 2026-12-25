"""Health-page polish: possessives never read as spelling drift, flag rulings
gain make-aliases / merge / ignore-forever behind the ✎ modal, and threads
quick-close at the latest chapter of their OWN story."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import mentions, terminology
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S2', 1)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (2, 'B2', 0)")
# Story S: three chapters where Utarou appears plain AND possessive.
for i in range(1, 4):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, ?, ?)",
                (i, f"Ch{i}", "Utarou walks. Utarou's blade shines.", f"h{i}"))
# Story S2 comes LATER in the world reading order — its chapters are the
# world's newest, which quick-close must NOT use for an S thread.
for i in range(1, 3):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (2, ?, ?, 'quiet days pass.', ?)", (i, f"C{i}", f"g{i}"))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Utarou', 'active', ?)", (time.time(),))
con.commit()

# --- possessives are stripped at tokenization, so they aren't drift ---
counts = terminology.term_counts(con, 1)
assert counts.get("Utarou", 0) >= 6, counts   # plain + possessive merged
assert not any("'" in t or "’" in t for t in counts), counts
assert terminology.find_drift(con, 1) == []
print("possessive guard OK")

# --- ignore-forever: the cluster stops flagging until a NEW spelling ---
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 4, 'Ch4', 'Foobar and Foobaz met. Foobar and Foobaz left.', 'h4')")
con.commit()
assert len(terminology.find_drift(con, 1)) == 1
assert terminology.flag_drift(con, 1) == 1
fid = con.execute("SELECT id FROM flags WHERE kind='terminology' "
                  "AND detail LIKE '%Foobar%'").fetchone()["id"]
r = c.post("/world/1/flags/%d" % fid,
           data={"action": "ignore", "variants": ["Foobar", "Foobaz"]},
           headers={"Accept": "application/json"})
assert r.json()["ok"], r.text
ignored = {row["term"] for row in
           con.execute("SELECT term FROM term_ignores WHERE world_id=1").fetchall()}
assert ignored == {"foobar", "foobaz"}, ignored
assert terminology.find_drift(con, 1) == []
assert terminology.flag_drift(con, 1) == 0
assert con.execute("SELECT status FROM flags WHERE id=?", (fid,)).fetchone()["status"] \
    == "dismissed"
print("ignore-forever ruling OK")

# --- make-aliases: deliberate variants, approved, NO red misspelling mark ---
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', ?, 1)",
            ("Possible spelling drift: 'Utarou' (12x) vs 'Utaoru' (2x)",))
con.commit()
fid = con.execute("SELECT id FROM flags ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/flags/%d" % fid,
           data={"action": "make_aliases", "variants": ["Utarou", "Utaoru"]},
           headers={"Accept": "application/json"})
assert r.json()["ok"], r.text
assert con.execute("SELECT name FROM entities WHERE id=1").fetchone()["name"] == "Utarou"
alias = con.execute("SELECT approved, misspelling FROM aliases "
                    "WHERE entity_id=1 AND alias='Utaoru'").fetchone()
assert (alias["approved"], alias["misspelling"]) == (1, 0), dict(alias)
assert con.execute("SELECT status FROM flags WHERE id=?", (fid,)).fetchone()["status"] \
    == "dismissed"
# No entity carries the spellings → the ruling reports failure, flag stays.
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', ?, 1)",
            ("Possible spelling drift: 'Zzyzx' (5x) vs 'Zzyzy' (2x)",))
con.commit()
fid = con.execute("SELECT id FROM flags ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/flags/%d" % fid,
           data={"action": "make_aliases", "variants": ["Zzyzx", "Zzyzy"]},
           headers={"Accept": "application/json"})
assert not r.json()["ok"], r.text
print("make-aliases ruling OK")

# --- merge: both spellings became entities; fold one into the other ---
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'location', 'Porton', 'active', ?)", (time.time(),))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'location', 'Portan', 'active', ?)", (time.time(),))
portan = con.execute("SELECT id FROM entities WHERE name='Portan'").fetchone()["id"]
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', ?, 1)",
            ("Possible spelling drift: 'Porton' (9x) vs 'Portan' (2x)",))
con.commit()
fid = con.execute("SELECT id FROM flags ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/flags/%d" % fid,
           data={"action": "merge", "canonical": "Porton",
                 "variants": ["Porton", "Portan"]},
           headers={"Accept": "application/json"})
assert r.json()["ok"], r.text
assert not con.execute("SELECT 1 FROM entities WHERE id=?", (portan,)).fetchone()
porton = con.execute("SELECT id FROM entities WHERE name='Porton'").fetchone()["id"]
alias = con.execute("SELECT approved, misspelling FROM aliases "
                    "WHERE entity_id=? AND alias='Portan'", (porton,)).fetchone()
assert (alias["approved"], alias["misspelling"]) == (1, 0), dict(alias)
print("merge ruling OK")

# --- thread quick-close: paid off at the latest chapter of ITS OWN story ---
ch1 = con.execute("SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
                  "WHERE w.story_id=1 AND c.ordinal=1").fetchone()["id"]
s1_last = con.execute("SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
                      "WHERE w.story_id=1 ORDER BY w.ord DESC, c.ordinal DESC "
                      "LIMIT 1").fetchone()["id"]
world_last = con.execute("SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
                         "JOIN stories s ON w.story_id=s.id WHERE s.world_id=1 "
                         "ORDER BY s.ord DESC, w.ord DESC, c.ordinal DESC "
                         "LIMIT 1").fetchone()["id"]
assert s1_last != world_last          # the distinction the endpoint must honour
con.execute("INSERT INTO threads (story_id, description, planted_chapter) "
            "VALUES (1, 'find the blade', ?)", (ch1,))
con.commit()
tid = con.execute("SELECT id FROM threads ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/threads/%d/close" % tid, headers={"Accept": "application/json"})
assert r.status_code == 200 and r.json()["ok"], r.text
row = con.execute("SELECT thread_state, status, resolved_chapter FROM threads "
                  "WHERE id=?", (tid,)).fetchone()
# Quick-close pays the thread off on the NARRATIVE axis and leaves the
# lifecycle alone -- closing a thread is not a ruling on whether it is real.
assert (row["thread_state"], row["resolved_chapter"]) == ("paid_off", s1_last), dict(row)
print("thread quick-close OK")

# --- the page: right-rail layout, ✎ menus, quick-close buttons ---
con.execute("INSERT INTO threads (story_id, description, planted_chapter) "
            "VALUES (1, 'who sent the letter', ?)", (ch1,))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Grendel', 'active', ?)", (time.time(),))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Grendal', 'active', ?)", (time.time(),))
# Real drift in the corpus, so the mechanical flag recheck keeps this flag.
# Added to story 2, which leaves story 1's latest chapter (Ch 4) alone — the
# thread-close confirm asserted below names it.
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (2, 3, 'C3', 'Grendel roared. Grendel fought. "
            "Grendal roared. Grendal fought.', 'g3')")
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', ?, 1)",
            ("Possible spelling drift: 'Grendel' (8x) vs 'Grendal' (2x)",))
con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) "
            "VALUES ('continuity', 'eye color changed', 1, 1)")
con.commit()
health = c.get("/world/1/health").text
assert "health-grid" in health and 'id="flag-dlg"' in health
assert "flag-pen" in health and "th-close" in health
assert 'data-act="canonical"' in health and 'data-act="make_aliases"' in health
assert 'data-act="ignore"' in health and 'data-act="dismiss"' in health
# Both Grendel spellings are entities, so the menu offers the merge ruling.
assert 'data-act="merge"' in health and "Keep Grendel" in health
# The close confirm names the story's own latest chapter (S grew a Ch4 above).
assert "at Ch 4 (latest of S)" in health
# Maximize is still wired, through the shared grow-in-place toggle.
assert 'id="st-max"' in health and "boxMax" in health
# Staleness column labels (tooltips explain them); the right-rail "2 of N"
# counts carry the class that hides them once a box is maximized.
assert "stale-cols" in health and 'class="who colh"' in health
assert "cap-count" in health
# Chapters-ago and the appearance count are their own columns, so each sits
# under its own heading instead of sharing one shifting cell.
assert 'class="ago colh"' in health and 'class="hits colh"' in health
assert ">Mentions<" in health and '<span class="hits">' in health
# The heads sit INSIDE the scroller, or they keep the scrollbar width the
# rows lose and every column drifts left of its own heading. The filter JS
# has to skip that row for exactly the same reason it aligns.
assert health.index('id="stale-list"') < health.index('class="stale-row stale-cols"')
assert ".stale-row:not(.stale-cols)" in health
# The filter defaults come from mentions.*; if the route ever stops passing
# them, Jinja renders "const GRACE = ;" and the page's script dies outright.
assert "const GRACE = %d;" % mentions.GRACE_CHAPTERS in health
assert 'id="st-pct" value="%d"' % mentions.ONE_OFF_PCT in health
print("staleness column split OK")

# --- the dashboard tally counts only what Health actually shows ---
# Utarou is long offstage AND well past the one-off cutoff; Wisp is equally
# offstage but far too thin to survive the default filter.
con.execute("UPDATE entities SET entity_state='dormant' WHERE name IN ('Grendel', 'Grendal')")
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Wisp', 'active', ?)", (time.time(),))
wisp = con.execute("SELECT id FROM entities WHERE name='Wisp'").fetchone()["id"]
utarou = con.execute("SELECT id FROM entities WHERE name='Utarou'").fetchone()["id"]
early = con.execute("SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
                    "WHERE w.story_id=1 ORDER BY c.ordinal LIMIT 1").fetchone()["id"]
# OR REPLACE: the merge above reindexed the world, so Utarou already has a
# row for this chapter built from the manuscript text.
con.execute("INSERT OR REPLACE INTO mentions (entity_id, chapter_id, count) "
            "VALUES (?, ?, 200)", (utarou, early))
con.execute("INSERT OR REPLACE INTO mentions (entity_id, chapter_id, count) "
            "VALUES (?, ?, 1)", (wisp, early))
# Pad the reading order so both entities fall well outside the quiet window.
for i in range(5, 20):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'nothing happens.', ?)", (i, f"Ch{i}", f"p{i}"))
con.commit()

rows = mentions.staleness(con, 1)
peak = max(s["total_mentions"] for s in rows)
n_ch = len(mentions.reading_order(con, 1))
by_name = {s["name"]: s for s in rows}
assert mentions.shown_by_default(by_name["Utarou"], peak, n_ch)
assert not mentions.shown_by_default(by_name["Wisp"], peak, n_ch), \
    "a 1-mention entity is a one-off the page hides"
# A thin entity that debuted inside the grace window is shown regardless.
assert mentions.shown_by_default(
    {"total_mentions": 1, "first_pos": n_ch - 1}, peak, n_ch)

# The tile is the staleness list's own "N shown", one for one: every row the
# default filter keeps, and nothing it hides.
shown = [s for s in rows if mentions.shown_by_default(s, peak, n_ch)]
assert 0 < len(shown) < len(rows), "the filter has to keep some and drop some"
dash = c.get("/world/1").text
tile = dash.split('href="/world/1/health#staleness"')[1][:300]
assert '<span class="n">%d</span>' % len(shown) in tile, tile
assert ">stale<" in tile, tile
print("dashboard stale tally matches the list's shown count OK")
print("all health-polish tests passed")
