"""The dashboard becomes an authoring surface: triage moves to Health,
configuration to World admin, and flags gain a canonical-spelling ruling."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import mentions, web
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
for i in range(1, 15):
    # Both spellings really occur: the flag below describes drift the scanner
    # can still find, so the mechanical recheck won't (rightly) clear it.
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
                "VALUES (1, ?, ?, 'Utarou walks. Saviour waits. Savior waits too.', ?)",
                (i, f"Ch{i}", f"h{i}"))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Utarou', 'active', ?)", (time.time(),))
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'location', 'Porton', 'active', ?)", (time.time(),))
con.execute("INSERT INTO facts (entity_id, statement, created_at) "
            "VALUES (1, 'Walks a lot.', ?)", (time.time(),))
# Utarou is everywhere; Porton appears once, long ago (a classic one-off).
for ch in range(1, 15):
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, ?, 20)",
                (ch,))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (2, 1, 1)")
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('terminology', ?, 1)",
            ("Possible spelling drift: 'Saviour' (40x) vs 'Savior' (3x)",))
con.commit()

# --- the sections landed on their new pages, and left the dashboard ---
dash = c.get("/world/1").text
health = c.get("/world/1/health").text
admin = c.get("/world/1/admin").text
features = c.get("/world/1/features").text
assert 'id="staleness"' in health and 'id="staleness"' not in dash
assert 'id="flags"' in health and 'id="flags"' not in dash
assert 'id="danger"' in admin and 'id="danger"' not in dash
assert 'id="maintenance"' in admin and 'id="types"' in admin
assert "Browse" in features and "Scan" in features
# The dashboard keeps a collapsed strip that links to the full directory.
assert "/world/1/features" in dash and "All features" in dash
print("sections moved off the dashboard OK")

# --- dashboard is the authoring surface ---
assert 'id="wb-jump"' in dash and "/world/1/entities/new" in dash
assert "Todo" in dash and "Outstanding work" in dash
assert "Stubs" in dash and "Utarou" in dash, "a busy stub belongs in Todo"
# The decisions tally counts what the QUEUE holds; flags are Health's and get
# their own tile per kind, so this world needs a real queue item to show one.
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Waiting', 'pending_approval', ?)", (time.time(),))
con.commit()
dash = c.get("/world/1").text
# Tallies split the two kinds of work, with the Health breakdown alongside.
assert ">decisions<" in dash and ">to run<" in dash
assert ">terminology<" in dash, "flag kinds should show as their own cards"
con.execute("DELETE FROM entities WHERE name='Waiting'")
con.commit()
print("workbench + todo tallies OK")

# Empty sections vanish rather than announcing their own emptiness.
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (1, 'prose', '<p>x</p>', ?)", (time.time(),))
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (2, 'prose', '<p>y</p>', ?)", (time.time(),))
con.commit()
dash2 = c.get("/world/1").text
assert "Stubs" not in dash2 and "Every active entity has an article" not in dash2
assert "Out of date articles" not in dash2
print("empty todo sections disappear OK")

# --- staleness data carries a debut position for the grace period ---
rows = mentions.staleness(con, 1)
by_name = {r["name"]: r for r in rows}
assert by_name["Porton"]["first_pos"] == 0, by_name["Porton"]
assert by_name["Utarou"]["total_mentions"] > by_name["Porton"]["total_mentions"]
# The filter's inputs are all in the page for the browser to apply.
assert 'id="st-oneoff"' in health and 'id="st-cats"' in health
assert 'data-first="0"' in health and 'id="st-max"' in health
print("staleness filters + grace data OK")

# --- flags: rule on a spelling cluster instead of only dismissing ---
assert web.drift_spellings("Possible spelling drift: 'Saviour' (40x) vs 'Savior' (3x)") \
    == ["Saviour", "Savior"]
assert web.drift_spellings("some other flag") == []
con.execute("UPDATE entities SET name='Savior' WHERE id=1")
con.commit()
fid = con.execute("SELECT id FROM flags").fetchone()["id"]
r = c.post("/world/1/flags/%d" % fid,
           data={"action": "canonical", "canonical": "Saviour",
                 "variants": ["Saviour", "Savior"]},
           headers={"Accept": "application/json"})
assert r.json()["ok"], r.text
assert con.execute("SELECT name FROM entities WHERE id=1").fetchone()["name"] == "Saviour"
alias = con.execute("SELECT alias, misspelling FROM aliases WHERE entity_id=1").fetchone()
assert (alias["alias"], alias["misspelling"]) == ("Savior", 1), dict(alias)
assert con.execute("SELECT status FROM flags WHERE id=?", (fid,)).fetchone()["status"] \
    == "dismissed"
print("canonical spelling ruling OK")

# The ruling answers JSON so the page never reloads out from under you.
con.execute("INSERT INTO flags (kind, detail, world_id) VALUES ('continuity', 'x', 1)")
con.commit()
fid2 = con.execute("SELECT id FROM flags ORDER BY id DESC LIMIT 1").fetchone()["id"]
r = c.post("/world/1/flags/%d" % fid2, data={"action": "dismiss"},
           headers={"Accept": "application/json"})
assert r.status_code == 200 and r.json()["ok"], r.text

# --- nav: Author group sits above Read ---
labels = [g["label"] for g in web.NAV_GROUPS]
assert labels.index("Author") < labels.index("Read"), labels
assert "/health" in [i["path"] for g in web.NAV_GROUPS for i in g["items"]]
print("all dashboard-split tests passed")
