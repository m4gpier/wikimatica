"""Identity: a shared name can be ruled to mean one entity (everywhere or in
one chapter), identity relationships are the author's only and never pool
two articles, and a split deals out names and chapter ranges."""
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
from wikimatica import mentions, ties, extract  # noqa: E402

c = TestClient(app, follow_redirects=False)
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'One', 'The Duchess rose. The Duchess spoke. Eleanor smiled.', 'a')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (2, 1, 2, 'Two', 'The Duchess wept. Alice frowned.', 'b')")
now = time.time()
for eid, name in ((1, "Eleanor"), (2, "Alice"), (3, "Julia")):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, created_at) "
                "VALUES (?, 1, 'character', ?, 'canon', ?)", (eid, name, now))
for eid in (1, 2):
    con.execute("INSERT INTO aliases (entity_id, alias, approved, scope) "
                "VALUES (?, 'the Duchess', 1, 'always')", (eid,))
con.commit()


def count(eid, chapter=None):
    q = "SELECT COALESCE(SUM(count), 0) n FROM mentions WHERE entity_id=?"
    args = [eid]
    if chapter:
        q += " AND chapter_id=?"
        args.append(chapter)
    return con.execute(q, args).fetchone()["n"]


# --- a shared name counts for nobody until it is ruled ---
mentions.reindex_world(con, 1)
assert count(1) == 1 and count(2) == 1, (count(1), count(2))
un = mentions.unresolved(con, 1)
assert un and un[0]["surface"] == "the duchess" and un[0]["count"] == 3

# Everywhere: the Duchess is Eleanor.
r = c.post("/world/1/names/rule", data={"surface": "The Duchess", "entity_id": "1"})
assert r.status_code == 303
assert count(1) == 4 and count(2) == 1, (count(1), count(2))
assert not mentions.unresolved(con, 1)

# One chapter beats everywhere: by chapter 2 the title is Alice's.
c.post("/world/1/names/rule",
       data={"surface": "the duchess", "entity_id": "2", "chapter_id": "2"})
assert count(1) == 3 and count(2) == 2, (count(1), count(2))
assert count(2, 2) == 2 and count(1, 2) == 0

# The scan's own recount of one chapter obeys the same rulings.
mentions.reindex_chapter(con, 1, 2)
assert count(2, 2) == 2
page = c.get("/world/1/duplicates").text
assert "Ruled names" in page and "Every chapter" in page and "Ch 2" in page

# A ruling naming somebody who does not claim the name is not used.
mentions.rule_name(con, 1, "the duchess", 3, 1)
assert count(3) == 0 and count(1, 1) == 1, "chapter 1 falls back to unresolved"
c.post("/world/1/names/rule", data={"surface": "the duchess", "chapter_id": "1"})
assert count(1, 1) == 3, "taking it back restores the world-wide ruling"

# Another world's entity cannot be named.
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Other')")
con.execute("INSERT INTO entities (id, world_id, type, name, status) "
            "VALUES (90, 2, 'character', 'Stranger', 'canon')")
con.commit()
c.post("/world/1/names/rule", data={"surface": "the duchess", "entity_id": "90"})
assert mentions.name_rulings(con, 1)[0]["the duchess"] == 1
print("a shared name is ruled, per chapter over everywhere, and recounted OK")

# --- identity relationships: the author's, never the model's ---
assert set(ties.IDENTITY_TYPES) >= {"alter_ego", "incarnation", "counterpart",
                                    "predecessor", "fragment"}
for t in ties.IDENTITY_TYPES:
    assert t not in ties.TYPES, "no decoder may answer with an identity tie"
    assert t not in ties.for_prompt(), "and no prompt offers one"
    assert ties.place(t, "character", "location")[0] == t, "any two kinds"
assert ties.reads("fragment") == "is a part split from"
assert ties.reads("fragment", True) == "split into"
assert ties.TABLE[-1].name == "other" and ties.AUTHOR_TABLE[-1].name == "other"

# Two entities with the same name are offered as duplicates...
con.execute("INSERT INTO entities (id, world_id, type, name, status) "
            "VALUES (4, 1, 'character', 'julia', 'canon')")
con.commit()
assert any({p["a"]["id"], p["b"]["id"]} == {3, 4}
           for p in mentions.find_duplicates(con, 1))
# ...until they are tied as two identities of one individual.
r = c.post("/world/1/entity/3/rel/add",
           data={"other_entity": "4", "type": "alter_ego"})
assert r.status_code == 303
assert not any({p["a"]["id"], p["b"]["id"]} == {3, 4}
               for p in mentions.find_duplicates(con, 1))
assert "is another identity of" in c.get("/world/1/entity/3").text
print("identity ties are hand-only and keep two articles apart OK")

# --- split: names, chapter facts and a tie back, by the form's own row ---
con.execute("INSERT INTO aliases (id, entity_id, alias, approved, scope) "
            "VALUES (500, 3, 'Pinkie', 1, 'situational')")
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status) "
            "VALUES (700, 3, 2, 'Julia has pink hair.', 'canon')")
con.execute("INSERT INTO facts (id, entity_id, chapter_id, statement, status) "
            "VALUES (701, 3, 1, 'Julia is one person.', 'canon')")
con.commit()
page = c.get("/world/1/entity/3/split").text
assert 'name="alias_assign_500"' in page and 'name="new_tie_0"' in page
assert "splitRange()" in page and 'data-ch="2"' in page
# Row 0 is left blank on purpose: the assignments name row 1.
r = c.post("/world/1/entity/3/split", data={
    "new_name_1": "Pinklia", "new_type_1": "character", "new_tie_1": "fragment",
    "alias_assign_500": "1", "fact_assign_700": "1"})
assert r.status_code == 303, r.text
new = con.execute("SELECT id FROM entities WHERE name='Pinklia'").fetchone()["id"]
assert con.execute("SELECT entity_id FROM facts WHERE id=700").fetchone()[0] == new
assert con.execute("SELECT entity_id FROM facts WHERE id=701").fetchone()[0] == 3
al = con.execute("SELECT entity_id, scope FROM aliases WHERE id=500").fetchone()
assert al["entity_id"] == new and al["scope"] == "situational", "the scope travels"
tie = con.execute("SELECT type, directed_from FROM relationships WHERE "
                  "entity_a=? AND entity_b=?", (min(3, new), max(3, new))).fetchone()
assert tie["type"] == "fragment" and tie["directed_from"] == new
# A model cannot propose one: the door files an unknown type as it always did.
assert "fragment" not in extract.ties.TYPES
print("a split deals out names and facts and says how the new entry relates OK")

# --- a merge carries a ruling to the survivor ---
mentions.merge_entities(con, 1, 1, 2)
assert mentions.name_rulings(con, 1)[0]["the duchess"] == 2
print("all identity tests passed")
