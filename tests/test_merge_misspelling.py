"""Merge-as-misspelling: the absorbed name lands as a red-flagged alias."""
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
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'Avoisan Church', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'Aviotican', 'provisional')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'Aviosian', 'active')")
con.commit()

# Queue merge with misspelling checked.
r = c.post("/world/1/queue/classic/2", data={"action": "merge", "merge_into": "1",
                                     "misspelling": "true"})
assert r.status_code in (200, 303)
row = con.execute("SELECT misspelling FROM aliases WHERE entity_id=1 AND alias='Aviotican'"
                  ).fetchone()
assert row and row["misspelling"] == 1, "queue merge must flag misspelling"

# Entity-page merge without the checkbox stays a normal alias.
r = c.post("/world/1/entity/3/merge", data={"merge_into": "1"})
row = con.execute("SELECT misspelling FROM aliases WHERE entity_id=1 AND alias='Aviosian'"
                  ).fetchone()
assert row and row["misspelling"] == 0, "unchecked merge must not flag"
print("merge-as-misspelling OK")
