"""Split-off entity flow: manual create -> instant mentions -> claim facts."""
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
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1, 41, 'C41', 'Pinklia squealed and smashed the goblin. Julia watched.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(1, 1, 'Pinklia smashed the goblin''s head in.')")
con.execute("INSERT INTO facts (entity_id, chapter_id, statement) VALUES "
            "(1, 1, 'Julia caught an arrow mid-flight.')")
con.commit()

# Create Pinklia manually.
r = c.post("/world/1/entities/new", data={
    "name": "Pinklia", "etype": "character", "aliases": "Pink Slime",
    "summary": "Julia's pink slime split."}, follow_redirects=False)
assert r.status_code == 303 and "/claim" in r.headers["location"], r.headers
pid = int(r.headers["location"].split("/entity/")[1].split("/")[0])

# Mentions indexed instantly, stub exists.
m = con.execute("SELECT COALESCE(SUM(count),0) n FROM mentions WHERE entity_id=?",
                (pid,)).fetchone()["n"]
assert m == 1, m
assert con.execute("SELECT 1 FROM pages WHERE entity_id=?", (pid,)).fetchone()

# Claim page lists only the Pinklia fact.
r = c.get(f"/world/1/entity/{pid}/claim")
assert "smashed the goblin" in r.text
assert "caught an arrow" not in r.text

# Move it.
fid = con.execute("SELECT id FROM facts WHERE statement LIKE '%smashed%'").fetchone()["id"]
r = c.post(f"/world/1/entity/{pid}/claim", data={"fact_ids": str(fid)})
assert r.status_code in (200, 303)
assert con.execute("SELECT entity_id FROM facts WHERE id=?", (fid,)).fetchone()[
    "entity_id"] == pid
assert con.execute("SELECT COUNT(*) n FROM facts WHERE entity_id=1").fetchone()["n"] == 1
print("split-entity flow OK: create -> mentions -> claim")
