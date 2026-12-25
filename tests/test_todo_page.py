"""The "to run" page behind the dashboard's tally, and the dashboard showing
the ruling side (queue + proposals + aliases) the way it always showed runs."""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import authority, review, web
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
# One scanned chapter, one never scanned.
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash, "
            "last_extracted_hash) VALUES (1, 1, 'Ch1', 'Rell walks.', 'h1', 'h1')")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 2, 'Ch2', 'Rell runs.', 'h2')")
ch1 = con.execute("SELECT id FROM chapters WHERE ordinal=1").fetchone()["id"]


def entity(name, status="active"):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, 'character', ?, ?, ?)", (name, status, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


busy, quietish = entity("Rell"), entity("Sabin")     # stubs
written = entity("Tolvar")                            # has prose, outdated
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, ?, 30)",
            (busy, ch1))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?, ?, 4)",
            (quietish, ch1))
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (?, 'prose', '<p>x</p>', ?)", (written, 1000))
for i in range(4):                                    # facts newer than the page
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
                "VALUES (?, ?, ?, ?)", (written, ch1, f"Tolvar fact {i}.", 2000 + i))
# Ruling-side work: a queued entity, a proposal, a pending alias.
pend = entity("Newcomer", status="provisional")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'Rell guards the gate.', ?)", (busy, ch1, time.time()))
fid = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
authority.propose(con, 1, "fact", fid, "obsolete", reason="stale")
con.execute("INSERT INTO aliases (entity_id, alias, approved, status) VALUES (?, 'Rellik', 0, 'provisional')",
            (busy,))
con.commit()
assert "3 stubs" in c.get("/world/1/wiki").text
assert "3 stubs" in c.get("/").text
retired = entity("Retired", "obsolete")
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (?, 'stub', '', 1000)", (retired,))
con.commit()
assert "3 stubs" in c.get("/").text and "3 stubs" in c.get("/world/1/wiki").text

# --- the page lists every kind of run-work, with launchers ---
page = c.get("/world/1/todo").text
assert "Chapters to scan" in page and "/world/1/scan" in page
assert "Stubs" in page and "Rell" in page and "Sabin" in page
assert "Out of date" in page and "Tolvar" in page and "+4 facts" in page
# Both sections post to the shared selected-generation endpoint via the modal.
assert page.count("/world/1/generate_selected") == 2
assert 'data-run-modal' in page and 'id="stub-form"' in page and 'id="old-form"' in page
# Forms are empty and controls join them by form= — never nested.
assert 'id="stub-form"' in page and 'data-run-done-label="See what was written"></form>' in page
assert page.count('form="stub-form"') >= 3      # model, override, checkboxes
# A written, current article appears nowhere as work.
assert "Rell</a>" in page
print("to-run page lists the work OK")

# --- selection actually drives a run through the JSON contract ---
captured = {}


def fake_start(world_id, entity_ids, model, override, **kw):
    captured.update(ids=list(entity_ids), model=model)
    return 91


with patch("wikimatica.runner.start_generate", side_effect=fake_start):
    r = c.post("/world/1/generate_selected",
               data={"entity_ids": [busy, written], "model": "m"},
               headers={"Accept": "application/json"})
assert r.status_code == 200 and r.json()["run_id"] == 91, r.text
assert captured["ids"] == [busy, written]
print("selected generation launches OK")

# --- the dashboard tile points at the page, and both sides show detail ---
dash = c.get("/world/1").text
assert '/world/1/todo"' in dash and ">to run<" in dash
assert "Needs your ruling" in dash and "Needs a run" in dash
assert "New entities" in dash and "Newcomer" in dash          # queue preview
assert "Proposed updates" in dash and "mark obsolete" in dash  # proposal preview
assert "New aliases" in dash and "Rellik" in dash              # alias preview
# ONE NAME PER DESTINATION (his rule 1): the link to the queue reads
# "Queue" wherever it is written, not "Rule on these" here and
# "Rule on what is waiting" on the run page.
assert "See everything to run" in dash
assert ">Queue" in dash
# THE CLASSIC QUEUE LEFT THE NAV, which is where the dashboard got this
# link (rule 1: one name per destination, and it was a fourth queue
# name). The route stays and the Queue page links to it until P8.
assert "/world/1/queue" in dash
print("dashboard shows queue + proposals OK")

# The previous approval flag and the current Queue ruling can disagree.
con.executemany("INSERT INTO aliases (entity_id, alias, approved, status) "
                "VALUES (?, ?, 1, 'provisional')",
                [(busy, f"Old spelling {i}") for i in range(20)])
con.execute("INSERT INTO aliases (entity_id, alias, approved, status) "
            "VALUES (?, 'Resolved', 0, 'canon')", (busy,))
con.commit()
assert len(review.pending(con, 1, kind="alias")) == 21
assert authority.queue_load(con, 1)["aliases"] == 21

# --- the decisions tally equals what the Queue actually holds ---
# A dedup proposal whose keeper was already retired can never be ruled on:
# pending() hides it, so the tally must not count it either.
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, created_at) "
            "VALUES (?, ?, 'Rell keeps the gate.', 'obsolete', ?)",
            (busy, ch1, time.time()))
gone = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (?, ?, 'Rell keeps watch at the gate.', ?)",
            (busy, ch1, time.time()))
alive = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
authority.propose(con, 1, "fact", alive, "dedup", proposed=str(gone), reason="x")
con.commit()
assert len(authority.pending(con, 1)) == 1, "the moot pair must not render"
queue_items = (len(authority.pending(con, 1))
               + con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=1 "
                             "AND status='provisional'").fetchone()["n"]
               + len(review.pending(con, 1, kind="alias")))
dash = c.get("/world/1").text
tile = dash.split('title="Everything on the Queue page:')[1][:300]
assert '<span class="n">%d</span>' % queue_items in tile, (queue_items, tile)
# Flags live on Health and have their own tiles; they never inflate this one.
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', 'x', 1)")
con.commit()
dash = c.get("/world/1").text
tile = dash.split('title="Everything on the Queue page:')[1][:300]
assert '<span class="n">%d</span>' % queue_items in tile, "a flag must not change it"
# EVERY number the dashboard shows about the Queue is the same number: the
# stats row is inventory only, and the workbench button uses the tally.
assert "in the queue" not in dash, "the inventory row must not re-count the queue"
assert f"{queue_items} decisions waiting" in dash
assert 'href="/queue"' not in dash
import re as _re
for n in _re.findall(r'href="/world/1/queue/classic"[^>]*>\s*(\d+)', dash):
    assert int(n) == queue_items, (n, queue_items)

# ONE source of truth: authority.queue_load. The library card reads the same
# total as the dashboard, so no surface can drift again.
load = authority.queue_load(con, 1)
assert load["total"] == queue_items, load
assert load["total"] == load["entities"] + load["proposals"] + load["aliases"]
assert len(load["proposal_rows"]) == load["proposals"]
lib = c.get("/").text
assert "%d in queue" % queue_items in lib, \
    "the library card must show the same total"
# Flags never enter it, wherever they are counted.
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('continuity', 'y', 1)")
con.commit()
assert authority.queue_load(con, 1)["total"] == queue_items
assert "%d in queue" % queue_items in c.get("/").text
print("one shared queue total across library + dashboard OK")

# Cleanup clears the dead row so it stops lingering. (It also FILES fresh
# dedup pairs, so assert on this proposal, not on a global count.)
moot = con.execute("SELECT id FROM proposals WHERE target_id=? AND action='dedup'",
                   (alive,)).fetchone()["id"]
r = c.post("/world/1/cleanup", follow_redirects=False)
assert "stale%20proposal" in r.headers["location"], r.headers["location"]
assert con.execute("SELECT status FROM proposals WHERE id=?", (moot,)).fetchone()[
    "status"] == "rejected"
print("decisions tally matches the Queue; moot proposals pruned OK")

# --- an all-clear world offers no phantom work ---
con.execute("UPDATE chapters SET last_extracted_hash=content_hash")
con.execute("DELETE FROM entities WHERE status='provisional'")
con.execute("DELETE FROM proposals")
con.execute("UPDATE aliases SET approved=1, status='canon'")
# Written AFTER every fact, or the articles are legitimately out of date —
# the facts above carry real wall-clock timestamps.
future = time.time() + 3600
con.execute("UPDATE pages SET generated_at=? WHERE entity_id=?", (future, written))
for eid in (busy, quietish):
    # OR REPLACE: the cleanup above refreshed stubs, so pages already exist.
    con.execute("INSERT OR REPLACE INTO pages (entity_id, kind, html, generated_at) "
                "VALUES (?, 'prose', '<p>y</p>', ?)", (eid, future))
con.commit()
page = c.get("/world/1/todo").text
assert "Every chapter is scanned" in page
assert "Every active entity has a written article" in page
assert "Every article is current" in page
assert "Needs a run" not in c.get("/world/1").text
print("all-clear state OK")

# --- the page is in the nav registry, so it is reachable without the tile ---
assert "/todo" in [i["path"] for g in web.NAV_GROUPS for i in g["items"]]
print("nav registration OK")

print("all to-run page tests passed")
