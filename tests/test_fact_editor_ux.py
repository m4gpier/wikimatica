"""Fact editor UX: multiline textareas, AJAX save returns JSON, markup wired."""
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
            "(1, 'character', 'Mira', 'active')")
con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'Mira sails.')")
con.commit()
fid = con.execute("SELECT id FROM facts").fetchone()["id"]

# AJAX save: JSON response, no redirect, multiline statement preserved.
multi = "Mira sails.\nShe hates it every time."
r = c.post(f"/world/1/fact/{fid}/edit", data={"statement": multi},
           headers={"Accept": "application/json"})
assert r.status_code == 200 and r.json()["ok"] is True, r.text
saved = con.execute("SELECT statement, curated FROM facts WHERE id=?", (fid,)).fetchone()
assert saved["statement"] == multi and saved["curated"] == 1

# Plain form fallback still redirects.
r = c.post(f"/world/1/fact/{fid}/edit", data={"statement": "Mira sails."},
           follow_redirects=False)
assert r.status_code == 303

# Markup: textareas, dirty handler, ajax wiring, details re-fit.
page = c.get("/world/1/entity/1").text
for probe in ("fact-edit-form", "factDirty(this)", "fitTextarea", "Accept': 'application/json",
              "fact-save"):
    assert probe in page, f"missing {probe}"
assert "<textarea name=\"statement\"" in page
print("fact editor UX OK: multiline, ajax save, dirty wiring")
