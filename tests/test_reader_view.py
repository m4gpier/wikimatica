"""Reader-mode toggle, grid categories, and articles/stubs filter markup."""
import re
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
con.execute("INSERT INTO entities (world_id, type, name, status, summary) VALUES "
            "(1, 'character', 'Mira', 'active', 'A wanderer.')")
con.commit()

# Toggle sets cookie and redirects back.
r = c.get("/toggle_reader?back=/world/1/wiki", follow_redirects=False)
assert r.status_code == 303 and r.headers["location"] == "/world/1/wiki"
assert "reader_mode=1" in r.headers.get("set-cookie", "")

# Reader mode: body class set, authoring/scanning nav gone, edit-ui present but css-hidden.
c.cookies.set("reader_mode", "1")
r = c.get("/world/1/wiki")
assert 'class="reader-mode mode-reader"' in r.text
assert "Scan</a>" not in r.text and "Queue</a>" not in r.text
assert "exit reader view" in r.text
r2 = c.get("/world/1/entity/1")
assert 'class="reader-mode mode-reader"' in r2.text

# Normal mode: nav back, toggle offered.
c.cookies.set("reader_mode", "0")
r = c.get("/world/1/wiki")
assert "Queue</a>" in r.text and "reader view" in r.text
assert 'class="reader-mode mode-reader"' not in r.text

# Grid + collapsible categories + kind filter markup.
assert 'class="entry-grid"' in r.text
assert re.search(r'<details open class="wiki-cat" id="character"', r.text)
assert 'data-kind="stub"' in r.text
for probe in ('data-kind="all"', 'data-kind="article"', "setKind(", "applyFilters("):
    assert probe in r.text, f"missing {probe}"
print("reader view + grid + filter OK")
