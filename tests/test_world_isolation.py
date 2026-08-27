"""World isolation: nothing from one world may surface in another — display
queries are world-scoped and cross-world writes are refused."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import mentions, terminology
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
now = time.time()
for wid, wname, ename in ((1, "Monster Girls", "Utarou"), (2, "Slacker Lord", "Rex")):
    con.execute("INSERT INTO worlds (name) VALUES (?)", (wname,))
    con.execute("INSERT INTO stories (world_id, name, ord) VALUES (?, 'S', 0)", (wid,))
    con.execute("INSERT INTO works (story_id, title, ord) VALUES (?, 'B', 0)", (wid,))
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (?, 1, 'C1', ?)",
                (wid, f"{ename} walks around. {ename} rests."))
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (?, 'character', ?, 'active', ?)", (wid, ename, now))
con.commit()
mentions.reindex_world(con, 1)
mentions.reindex_world(con, 2)

# --- flags stay in their world ---
con.execute("INSERT INTO flags (kind, detail, world_id) "
            "VALUES ('terminology', 'drift in world one', 1)")
con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) "
            "VALUES ('continuity', 'w1 contradiction', 1, 1)")
con.commit()
r = c.get("/world/2/health")
assert "drift in world one" not in r.text and "w1 contradiction" not in r.text, \
    "world 1 flags leaked onto the Slacker Lord health page"
r = c.get("/world/1/health")
assert "drift in world one" in r.text
print("flags isolated OK")

# --- untargeted notes stay in their world ---
c.post("/world/1/notes", data={"type": "inbox", "body": "w1 secret inbox note"})
r = c.get("/world/2/notes")
assert "w1 secret inbox note" not in r.text, "world 1 inbox note leaked into world 2"
r = c.get("/world/1/notes")
assert "w1 secret inbox note" in r.text
print("notes isolated OK")

# --- note targeted at another world's entity: target refused, world kept ---
c.post("/world/2/notes", data={"type": "intent", "body": "cross-target attempt",
                               "target_entity": "1"})  # entity 1 is Utarou (world 1)
row = con.execute("SELECT world_id, target_id FROM notes WHERE body='cross-target attempt'"
                  ).fetchone()
assert row["world_id"] == 2 and row["target_id"] is None, dict(row)
print("cross-world note target refused OK")

# --- cross-world merge is refused ---
mentions.merge_entities(con, 1, 1, 2)  # Utarou (w1) into Rex (w2)
assert con.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 2, \
    "cross-world merge must be a no-op"
print("cross-world merge refused OK")

# --- cross-world relationship is refused ---
c.post("/world/1/entity/1/rel/add", data={"other_entity": "2", "type": "ally"})
assert con.execute("SELECT COUNT(*) FROM relationships").fetchone()[0] == 0
print("cross-world relationship refused OK")

# --- cross-world fact move is refused ---
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) "
            "VALUES (1, 1, 'Utarou walks.', ?)", (now,))
con.commit()
fid = con.execute("SELECT id FROM facts").fetchone()["id"]
c.post(f"/world/1/fact/{fid}/move", data={"target_entity": "2"})
assert con.execute("SELECT entity_id FROM facts WHERE id=?", (fid,)).fetchone()[0] == 1
print("cross-world fact move refused OK")

# --- cross-world group member is refused ---
c.post("/world/1/groups/new", data={"name": "W1 Group"})
gid = con.execute("SELECT id FROM groups WHERE name='W1 Group'").fetchone()["id"]
c.post(f"/world/1/group/{gid}/members/add", data={"entity_id": "2"})
assert con.execute("SELECT COUNT(*) FROM group_members WHERE group_id=?",
                   (gid,)).fetchone()[0] == 0
print("cross-world group member refused OK")

# --- resetting one world leaves the other's untargeted notes and flags alone ---
c.post("/world/2/reset", data={"confirm_name": "Slacker Lord"})
assert con.execute("SELECT COUNT(*) FROM notes WHERE body='w1 secret inbox note'"
                   ).fetchone()[0] == 1, "world 2 reset deleted world 1's inbox note"
assert con.execute("SELECT COUNT(*) FROM flags WHERE detail='drift in world one'"
                   ).fetchone()[0] == 1, "world 2 reset deleted world 1's flag"
assert con.execute("SELECT COUNT(*) FROM notes WHERE body='cross-target attempt'"
                   ).fetchone()[0] == 0, "world 2 reset must delete world 2's own notes"
print("world reset scoped OK")

# --- terminology dedupe is per world ---
con.execute("UPDATE chapters SET text='Avoisan law. Aviosian law. Avoisan rule. "
            "Aviosian rule. Aviotican mob.' WHERE work_id=1")
con.commit()
n1 = terminology.flag_drift(con, 1)
assert n1 >= 1
n1b = terminology.flag_drift(con, 1)
assert n1b == 0, "same-world dedupe still applies"
print("terminology per-world dedupe OK")

con.close()
print("all world-isolation tests passed")
