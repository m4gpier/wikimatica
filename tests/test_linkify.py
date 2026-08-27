"""Internal auto-linking: first occurrence links, anchors untouched."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import pages

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'character', 'Julia', 'active')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1, 'faction', 'The Church', 'active')")
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (2, 'holy order')")
con.commit()

body = ('<p>Julia joined the church. Julia left. The Holy Order followed. '
        '<a href="x">Julia inside anchor</a></p>')
out = pages.linkify(con, 1, body, exclude_id=99)
print(out)
assert out.count('<a href="/world/1/entity/1">') == 1, "Julia linked exactly once"
assert 'entity/2' in out, "church/holy order linked case-insensitively"
assert "Julia inside anchor</a>" in out and 'entity/1">Julia inside anchor' not in out, \
    "text inside existing anchors untouched"
print("linkify OK")

# Export-style URL template via the reusable pass.
lmap = pages.link_map(con, 1)
out2 = pages.linkify_text(lmap, "Julia fights.", url_template="entity-{eid}.html")
assert 'href="entity-1.html"' in out2, out2
print("export url template OK")
