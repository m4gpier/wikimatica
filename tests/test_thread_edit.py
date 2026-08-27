"""Thread chapter editing: set payoff -> paid_off, clear payoff -> reopened."""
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
con.execute("INSERT INTO threads (story_id, description, planted_chapter, status) VALUES "
            "(1, 'Who sent the letter?', 1, 'open')")
con.commit()
tid = con.execute("SELECT id FROM threads").fetchone()["id"]

# Set payoff chapter -> paid_off.
r = c.post(f"/world/1/threads/{tid}/edit",
           data={"planted_chapter": "1", "resolved_chapter": "3"})
assert r.status_code in (200, 303)
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["status"] == "paid_off" and t["resolved_chapter"] == 3, dict(t)

# Move payoff earlier.
c.post(f"/world/1/threads/{tid}/edit", data={"planted_chapter": "1", "resolved_chapter": "2"})
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["resolved_chapter"] == 2 and t["status"] == "paid_off"

# Clear payoff -> reopened.
c.post(f"/world/1/threads/{tid}/edit", data={"planted_chapter": "1", "resolved_chapter": ""})
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["status"] == "open" and t["resolved_chapter"] is None, dict(t)

# Abandoned stays abandoned when only planted changes.
con.execute("UPDATE threads SET status='abandoned' WHERE id=?", (tid,))
con.commit()
c.post(f"/world/1/threads/{tid}/edit", data={"planted_chapter": "2", "resolved_chapter": ""})
t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
assert t["status"] == "abandoned" and t["planted_chapter"] == 2

# Page renders the modal and edit buttons.
r = c.get("/world/1/threads")
assert "thread-modal" in r.text and "openThreadModal(" in r.text
print("thread edit OK: payoff set/move/clear, abandoned preserved, modal rendered")
