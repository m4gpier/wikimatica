"""Manuscript relationships: story-time order, sorted mechanically.

Reading order is the Order box. A relationship places a manuscript in story
time: a prequel read fifth still happens first.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles, mentions       # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402

c = TestClient(app)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Other')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (1, 1, 'Main', 1, '', 'main')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (2, 2, 'Else', 1, '', 'main')")
# Three manuscripts read in the order Book, Sequel, Origins.
for wid, title, sid in ((1, "Book", 1), (2, "Sequel", 1), (3, "Origins", 1),
                        (4, "Foreign", 2)):
    con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (?,?,?,?)",
                (wid, sid, title, wid))
cid = 0
for wid, n in ((1, 3), (2, 2), (3, 2), (4, 1)):
    for k in range(1, n + 1):
        cid += 1
        con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                    "content_hash) VALUES (?,?,?,?,?,?)",
                    (cid, wid, k, f"c{k}", "text", f"h{cid}"))
con.commit()
BOOK, SEQUEL, ORIGINS = [1, 2, 3], [4, 5], [6, 7]

assert mentions.reading_order(con, 1) == BOOK + SEQUEL + ORIGINS
assert mentions.chronological_order(con, 1) == BOOK + SEQUEL + ORIGINS, \
    "with no relationships, story time is the reading order"


def edit(wid, title, **kw):
    r = c.post(f"/works/{wid}/edit", data={"title": title, "order": wid,
                                           "story_id": 1, **kw},
               follow_redirects=False)
    assert r.status_code == 303, r.text


# A prequel read last happens first; reading order does not move.
edit(3, "Origins", relation="prequel", relation_to="1")
con = db.connect()
assert mentions.chronological_order(con, 1) == ORIGINS + BOOK + SEQUEL
assert mentions.reading_order(con, 1) == BOOK + SEQUEL + ORIGINS
print("a prequel sorts first in story time and stays where it is read OK")

# A parallel story starts alongside the named chapter of the other.
edit(3, "Origins", relation="parallel", relation_to="1", relation_at="3")
con = db.connect()
assert mentions.chronological_order(con, 1) == [1, 2] + ORIGINS + [3] + SEQUEL
edit(3, "Origins", relation="parallel", relation_to="1")
con = db.connect()
assert mentions.chronological_order(con, 1) == ORIGINS + BOOK + SEQUEL
# A continuation follows its own, whatever the reading order says.
edit(3, "Origins", relation="continuation", relation_to="1")
con = db.connect()
assert mentions.chronological_order(con, 1) == BOOK + ORIGINS + SEQUEL
print("parallel and continuation place a manuscript by its relationship OK")

# A relationship on a related manuscript resolves in either reading order.
edit(2, "Sequel", relation="continuation", relation_to="3")
con = db.connect()
assert mentions.chronological_order(con, 1) == BOOK + ORIGINS + SEQUEL

# Nothing is ever lost: a circle, a self-reference and another world's
# manuscript all leave every chapter in the order.
con.execute("UPDATE works SET relation='prequel', relation_to=2 WHERE id=3")
con.execute("UPDATE works SET relation='prequel', relation_to=3 WHERE id=2")
con.commit()
assert sorted(mentions.chronological_order(con, 1)) == list(range(1, 8))
edit(2, "Sequel")
edit(3, "Origins", relation="prequel", relation_to="3")
edit(2, "Sequel", relation="prequel", relation_to="4")
con = db.connect()
rows = {r["id"]: dict(r) for r in con.execute(
    "SELECT id, relation, relation_to FROM works WHERE id IN (2, 3)")}
assert rows[3]["relation"] == "" and rows[2]["relation"] == "", rows
assert mentions.chronological_order(con, 1) == BOOK + SEQUEL + ORIGINS
print("a circle, itself or another world's manuscript is no relationship OK")

page = c.get("/world/1/manuscripts").text
assert "Prequel to" in page and 'name="relation_at"' in page
assert c.get("/world/1/timeline").status_code == 200
print("all manuscript-relationship tests passed")
