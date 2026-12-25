"""Merging: an alias keeps its scope, a written page is never dropped, a
merge can be undone, and a pair ruled separate is not offered again."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db
from wikimatica import db_next as dn

_ROOT = Path(tempfile.mkdtemp())
db.DB_PATH = _ROOT / "t.db"
dn.DB_PATH = db.DB_PATH
db.init()
dn.init()

from wikimatica import web  # noqa: E402
import wikimatica.routers.library as lib_routes  # noqa: E402
from wikimatica import themes, profiles  # noqa: E402

web.PORTRAITS_DIR = _ROOT / "portraits"
web.EXPORT_DIR = _ROOT / "export"
lib_routes.MANUSCRIPTS_DIR = _ROOT / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = _ROOT / "themes"
profiles.USER_DIR = _ROOT / "profiles"

from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402
from wikimatica import mentions, review  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'C', 'Annabel sang. Ann sang. Mother sighed. "
            "The Wyverns flew; a wyvern fell. Dryholm slept. Lady Annabel bowed.', 'h')")
now = time.time()
for eid, name, kind in ((1, "Annabel", "character"), (2, "Ann", "character"),
                        (3, "Wyvern", "species"), (4, "Wyverns", "species"),
                        (5, "Dryholm", "location"), (6, "Lady Annabel", "character"),
                        (7, "Dryholme", "location")):
    con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
                "VALUES (?, 1, ?, ?, 'canon', ?)", (eid, name, kind, now))
con.execute("INSERT INTO aliases (entity_id, alias, scope, approved) "
            "VALUES (2, 'Mother', 'situational', 1)")
con.execute("INSERT INTO aliases (entity_id, alias, misspelling, approved) "
            "VALUES (2, 'Anne', 1, 1)")
con.execute("INSERT INTO facts (id, entity_id, statement, status, created_at) "
            "VALUES (10, 2, 'Ann sings.', 'canon', ?)", (now,))
con.execute("INSERT INTO facts (id, entity_id, statement, status, created_at) "
            "VALUES (11, 1, 'Annabel sings.', 'canon', ?)", (now,))
con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, note, created_at) "
            "VALUES (20, 2, 5, 'is_from', '', ?)", (now,))
con.execute("INSERT INTO pages (entity_id, html, kind) VALUES "
            "(2, '<p>HANDWRITTEN about Ann.</p>', 'manual')")
con.execute("INSERT INTO pages (entity_id, html, kind) VALUES "
            "(1, '<p>stub</p>', 'stub')")
con.commit()
mentions.reindex_world(con, 1)

# ---- duplicates are found mechanically
pairs = {(p["b"]["name"], p["a"]["name"]): p["why"]
         for p in mentions.find_duplicates(con, 1)}
flat = {frozenset(k): v for k, v in pairs.items()}
assert flat[frozenset(("Wyvern", "Wyverns"))] == "Singular and plural", pairs
assert flat[frozenset(("Annabel", "Lady Annabel"))] == "Same name", pairs
assert flat[frozenset(("Dryholm", "Dryholme"))] == "One letter apart", pairs
assert frozenset(("Annabel", "Ann")) not in flat, "a short name is not a duplicate by itself"
print("same name, plural and near spelling are offered; a short form is not OK")

mentions.keep_separate(con, 1, 5, 7)
assert not any({p["a"]["id"], p["b"]["id"]} == {5, 7}
               for p in mentions.find_duplicates(con, 1))
print("a pair kept separate is not offered again OK")

# ---- the merge keeps scope and the written page
mid = mentions.merge_entities(con, 1, 2, 1)
assert mid
got = {r["alias"]: (r["scope"], r["misspelling"]) for r in con.execute(
    "SELECT alias, scope, misspelling FROM aliases WHERE entity_id=1")}
assert got["Mother"] == ("situational", 0), got
assert got["Anne"] == ("always", 1), got
assert got["Ann"] == ("always", 0), got
page = con.execute("SELECT html, kind FROM pages WHERE entity_id=1").fetchone()
assert page["kind"] == "manual" and "HANDWRITTEN" in page["html"], dict(page)
assert con.execute("SELECT entity_id FROM facts WHERE id=10").fetchone()[0] == 1
assert con.execute("SELECT 1 FROM entities WHERE id=2").fetchone() is None
n = con.execute("SELECT SUM(count) n FROM mentions WHERE entity_id=1").fetchone()["n"]
assert n == 2, n       # 'Annabel' and 'Ann'; 'Mother' is situational
print("a situational alias stays situational and a written page moves over OK")

# ---- and it can be put back
ok, said = mentions.unmerge(con, 1, mid)
assert ok, said
assert con.execute("SELECT name FROM entities WHERE id=2").fetchone()["name"] == "Ann"
assert {r["alias"] for r in con.execute(
    "SELECT alias FROM aliases WHERE entity_id=1")} == set()
assert {r["alias"]: r["scope"] for r in con.execute(
    "SELECT alias, scope FROM aliases WHERE entity_id=2")} == {
        "Mother": "situational", "Anne": "always"}
assert con.execute("SELECT entity_id FROM facts WHERE id=10").fetchone()[0] == 2
assert con.execute("SELECT entity_id FROM facts WHERE id=11").fetchone()[0] == 1
rel = con.execute("SELECT entity_a, entity_b FROM relationships WHERE id=20").fetchone()
assert (rel["entity_a"], rel["entity_b"]) == (2, 5)
assert con.execute("SELECT COUNT(*) FROM relationships").fetchone()[0] == 1
assert con.execute("SELECT kind FROM pages WHERE entity_id=1").fetchone()["kind"] == "stub"
assert "HANDWRITTEN" in con.execute(
    "SELECT html FROM pages WHERE entity_id=2").fetchone()["html"]
ok, said = mentions.unmerge(con, 1, mid)
assert not ok
print("unmerge restores the entity, aliases, facts, tie and both pages, once OK")

# ---- two written pages: the hand-written one is appended, not dropped
con.execute("UPDATE pages SET html='<p>MINE about Annabel.</p>', kind='manual' "
            "WHERE entity_id=1")
con.commit()
mentions.merge_entities(con, 1, 2, 1)
html = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "MINE" in html and "HANDWRITTEN" in html and "Merged from Ann" in html
print("two hand-written pages both survive a merge OK")

# ---- the queue's undo puts a merge back
out = review.merge(con, "entity", 4, world_id=1, into=3)
assert out.get("merged") == 1, out
assert con.execute("SELECT 1 FROM entities WHERE id=4").fetchone() is None
un = review.undo(con, 1)
assert un["undone"] == "merge", un
assert con.execute("SELECT name FROM entities WHERE id=4").fetchone()["name"] == "Wyverns"
print("the queue's undo restores a merge OK")

# ---- the screens
page = c.get("/world/1/duplicates")
assert page.status_code == 200, page.text[:300]
assert "Wyverns" in page.text and "Recent merges" in page.text and "Undo" in page.text
r = c.post("/world/1/duplicates/merge", data={"pair": ["4:3", "6:1"]})
assert r.status_code == 303 and "2%20merged" in r.headers["location"], r.headers
r = c.post("/world/1/duplicates/merge", data={})
assert "sev=warning" in r.headers["location"]
mid = mentions.merges(con, 1)[0]["id"]
r = c.post(f"/world/1/merges/{mid}/undo")
assert r.status_code == 303 and "separate%20again" in r.headers["location"], r.headers
r = c.post("/world/1/entity/5/absorb", data={"merge_from": ["7"]})
assert r.status_code == 303 and "Merged%20in" in r.headers["location"], r.headers
assert con.execute("SELECT 1 FROM entities WHERE id=7").fetchone() is None
assert c.get("/world/1/entity/5").status_code == 200
print("Duplicates merges several pairs, undoes one, and an entity absorbs others OK")

con.close()
print("all merge tests passed")
