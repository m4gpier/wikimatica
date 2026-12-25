"""Species is optional: off for a world made now, kept for one that has it.

Five kinds fit any book. A world made from the Library starts with those
five; a world that existed before the choice did keeps all six; and a world
that already holds a species entity can never lose the kind.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles                 # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402
from wikimatica import extract                               # noqa: E402

c = TestClient(app)
c.get("/")
con = db.connect()

# A world that predates the choice: no stored answer, all six kinds.
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Old')")
con.commit()
assert "species" in extract.allowed_types(con, 1)
assert "species" in web.type_order(1)

# A world made from the Library: the five.
r = c.post("/worlds", data={"name": "New", "source_folder": str(TMP / "new")},
           follow_redirects=False)
assert r.status_code == 303
new = con.execute("SELECT id FROM worlds WHERE name='New'").fetchone()["id"]
assert extract.allowed_types(con, new) == [
    "character", "location", "faction", "concept", "item"], \
    extract.allowed_types(con, new)
assert "species" not in web.type_order(new)
assert "species" not in [k["id"] for k in web.kind_options(new)]
print("an existing world keeps six kinds; a new one starts with five OK")

# Switched on from the world admin, and off again.
page = c.get(f"/world/{new}/admin").text
assert "Species · Off" in page and "Add Skills" in page and "Add Vehicles" in page
c.post(f"/world/{new}/kinds/species", data={"on": "1"})
con = db.connect()
assert "species" in extract.allowed_types(con, new)
assert "Species · On" in c.get(f"/world/{new}/admin").text

# A world holding a species entity cannot lose the kind.
con.execute("INSERT INTO entities (world_id, type, name, status, entity_state) "
            "VALUES (?, 'species', 'Wyvern', 'canon', 'active')", (new,))
con.commit()
c.post(f"/world/{new}/kinds/species", data={"on": "0"})
con = db.connect()
assert "species" in extract.allowed_types(con, new), \
    "a kind with entities under it was switched off"
con.execute("DELETE FROM entities WHERE name='Wyvern'")
con.commit()
assert "species" not in extract.allowed_types(con, new)
print("species switches on and off, and stays while an entity needs it OK")

# Only the optional kinds can be switched.
k = db.connect()
db.set_kind(k, new, "character", False)
k.commit()
assert "character" in extract.allowed_types(k, new)

# One press adds Skills.
c.post(f"/world/{new}/types", data={"label": "Skills", "color": "#888888"})
assert "skills" in extract.allowed_types(db.connect(), new)
assert "Add Skills" not in c.get(f"/world/{new}/admin").text
print("only an optional kind can be switched, and Skills is one press OK")
print("all optional-kind tests passed")
