"""Relationship editor: add, update, delete, self-link guard, rendering."""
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
for n in ("Julia", "Henrek"):
    con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
                "(1, 'character', ?, 'active')", (n,))
con.commit()

r = c.post("/world/1/entity/1/rel/add",
           data={"other_entity": "2", "type": "family", "note": "siblings"})
assert r.status_code in (200, 303)
row = con.execute("SELECT * FROM relationships").fetchone()
assert (row["entity_a"], row["entity_b"], row["type"], row["note"]) == \
    (1, 2, "family", "siblings"), dict(row)

c.post(f"/world/1/entity/1/rel/{row['id']}/update",
       data={"type": "family sister", "note": "devoted"})
row2 = con.execute("SELECT type, note FROM relationships").fetchone()
assert row2["type"] == "family sister" and row2["note"] == "devoted", dict(row2)

c.post(f"/world/1/entity/1/rel/{row['id']}/delete")
assert con.execute("SELECT COUNT(*) n FROM relationships").fetchone()["n"] == 0

c.post("/world/1/entity/1/rel/add", data={"other_entity": "1", "type": "ally"})
assert con.execute("SELECT COUNT(*) n FROM relationships").fetchone()["n"] == 0, \
    "self-links must be rejected"

page = c.get("/world/1/entity/1")
assert "Add relationship" in page.text and 'data-name="type"' in page.text
print("relationship editor OK: add, update, delete, self-link guard, render")
