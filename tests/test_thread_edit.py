"""Thread chapter editing: set payoff -> paid_off, clear payoff -> reopened.

The payoff moves `thread_state`, the NARRATIVE axis. `status` is the lifecycle
(provisional/canon/...) and editing a chapter must not touch it -- pinned below,
because the two columns were one column until the rebuild and the timeline
crashed when this test's vocabulary was written to the wrong one.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
for i in (1, 2, 3):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, ?, ?, 'x')",
                (i, f"C{i}"))
con.execute("INSERT INTO threads (story_id, description, planted_chapter, thread_state, "
            "status) VALUES (1, 'Who sent the letter?', 1, 'open', 'canon')")
con.commit()
tid = con.execute("SELECT id FROM threads").fetchone()["id"]

# Set payoff chapter -> paid_off.
r = c.post(f"/world/1/threads/{tid}/edit",
           data={"planted_chapter": "1", "resolved_chapter": "3"})
assert r.status_code in (200, 303)
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["thread_state"] == "paid_off" and t["resolved_chapter"] == 3, dict(t)

# Move payoff earlier.
c.post(f"/world/1/threads/{tid}/edit", data={"planted_chapter": "1", "resolved_chapter": "2"})
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["resolved_chapter"] == 2 and t["thread_state"] == "paid_off"

# Clear payoff -> reopened.
c.post(f"/world/1/threads/{tid}/edit", data={"planted_chapter": "1", "resolved_chapter": ""})
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["thread_state"] == "open" and t["resolved_chapter"] is None, dict(t)

# Abandoned stays abandoned when only planted changes.
con.execute("UPDATE threads SET thread_state='abandoned' WHERE id=?", (tid,))
con.commit()
c.post(f"/world/1/threads/{tid}/edit", data={"planted_chapter": "2", "resolved_chapter": ""})
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["thread_state"] == "abandoned" and t["planted_chapter"] == 2
# The lifecycle axis is untouched by every edit above.
assert t["status"] == "canon", dict(t)

# Page renders the modal and edit buttons.
r = c.get("/world/1/threads")
assert "thread-modal" in r.text and "openThreadModal(" in r.text
# ------------------------------- RETIRED IS PAST, AND OUT OF THE WAY
# HIS REPORT, 2026-09-04: *"the retired ones should be greyed out and have a
# toggle to see them, hidden by default"*, then *"Threads are still showing
# open tags as yellow as opposed to showing retired as greyed out"* - the
# chart at the top of this page drew a bar per thread whatever its status and
# coloured it from `thread_state` alone, so 167 of his 215 bars were the live
# yellow of questions already ruled never to have been questions.
con.execute("INSERT INTO threads (story_id, description, planted_chapter, "
            "thread_state, status, origin) VALUES "
            "(1,'Who left the letter?',1,'open','obsolete','ai')")
con.commit()
gone = con.execute("SELECT id FROM threads WHERE status='obsolete'"
                   ).fetchone()["id"]
page = c.get("/world/1/threads").text

# THE TABLE: its own section, folded shut, and the rows muted.
assert '<details class="t-fold" id="threads-retired">' in page
assert "<summary>Retired" in page
assert ' open>' not in page.split('id="threads-retired"')[1][:40], \
    "hidden by default was the ask"
assert 'class="t-retired"' in page and "tr.t-retired td { color:var(--muted); }" in page
# ...and it is NOT in Open, which is the count he was reading.
open_block = page.split('id="threads-open"')[1].split("</table>")[0]
assert f'value="{gone}"' not in open_block, "a retired thread is not open"

# THE CHART: live bars first, retired greyed behind the same fold, and the
# legend says the third colour exists.
chart = page.split("Timeline · planted")[1].split("</details>")[0] \
    if "Timeline · planted" in page else page
assert "opacity:0.55;" in page, "the retired bar must read as past"
assert page.count("<summary>Retired") == 2, (
    "the chart folds its retired bars the same way the table does - one "
    "fold each, one wording")
assert "> retired</span>" in page or "retired</span>" in page
print("retired threads are folded away and greyed, in the table and in the "
      "chart, and are not counted as open OK")

# SELECT ALL MUST NOT REACH WHAT HE CANNOT SEE. A closed <details> keeps its
# inputs, so one press then Delete would have removed every retired row.
assert "function tSelectIn(root, on)" in page
assert "c.offsetParent !== null" in page, \
    "the guard is what stops a fold becoming a mass delete"
assert "onchange=\"tSelectAll(this)\"" in page

# AND REOPEN BRINGS ONE BACK. It set `thread_state` and left
# `status='obsolete'`, so pressing it on a retired thread changed nothing he
# could see - and Retired is now a category he will act on.
c.post("/world/1/threads", data={"action": "reopen", "thread_ids": [str(gone)]})
back = con.execute("SELECT status, thread_state FROM threads WHERE id=?",
                   (gone,)).fetchone()
assert back["status"] != "obsolete" and back["thread_state"] == "open", dict(back)
print("Reopen is the way back from a retirement the model got wrong OK")

# ...AND THE WAY BACK IS NOT LOSSY (2026-09-06). Un-retiring also ran the
# blanket `resolved_chapter=NULL`, so putting a thread back wiped its payoff on
# the way in - and 23 of the 33 the Cydonia run retired had PAID OFF, several
# with the payoff sentence recorded against them. A recovery that destroys what
# it recovers is not one.
con.execute("INSERT INTO threads (story_id, description, planted_chapter, "
            "resolved_chapter, thread_state, status) VALUES "
            "(1,'Did the letter ever arrive?',1,2,'paid_off','obsolete')")
kept = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()
c.post("/world/1/threads", data={"action": "reopen", "thread_ids": [str(kept)]})
row = con.execute("SELECT status, thread_state, resolved_chapter FROM threads "
                  "WHERE id=?", (kept,)).fetchone()
assert row["status"] != "obsolete", dict(row)
assert row["thread_state"] == "paid_off" and row["resolved_chapter"] == 2, \
    f"un-retiring restores the row as it was; it does not unanswer it: {dict(row)}"

# The destructive reading is still one press away, on a thread that is live.
c.post("/world/1/threads", data={"action": "reopen", "thread_ids": [str(kept)]})
row = con.execute("SELECT thread_state, resolved_chapter FROM threads "
                  "WHERE id=?", (kept,)).fetchone()
assert row["thread_state"] == "open" and row["resolved_chapter"] is None, \
    f"Reopen on a LIVE thread still clears the payoff, as it always did: {dict(row)}"
print("un-retiring restores the payoff; reopening a live thread clears it OK")

print("thread edit OK: payoff set/move/clear on thread_state, lifecycle untouched, "
      "abandoned preserved, modal rendered")
