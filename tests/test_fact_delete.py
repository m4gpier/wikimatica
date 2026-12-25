"""The Queue's third ruling: delete the fact.

Accept and reject were the only two rulings, so refusing a bad fact update
KEPT THE WRONG ORIGINAL — the author had to leave the Queue and hunt the fact
down on the entity page. Delete throws it away instead.

It is a real row delete, not a status: facts.status is constrained by
CHECK(status IN ('canon','obsolete','flagged')) and SQLite cannot alter a
CHECK without rebuilding the table, so a soft delete would be the HARDER
option. dedup_ok is the only table with a foreign key onto facts(id), and it
has to be cleared first or the delete aborts.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import authority

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1, 1, 'Kaeli', 'character', 'active')")
for fid, text in ((10, "Kaeli is a warden."), (11, "Kaeli guards the gate."),
                  (12, "Kaeli is a wardenn."), (13, "Kaeli sails north.")):
    con.execute("INSERT INTO facts (id, entity_id, statement, status, created_at) "
                "VALUES (?, ?, ?, 'canon', ?)", (fid, 1, text, time.time()))


def propose(pid, target, action="obsolete", kind="fact", proposed=""):
    con.execute(
        "INSERT INTO proposals (id, world_id, target_kind, target_id, action, "
        "proposed, created_at) VALUES (?, 1, ?, ?, ?, ?, ?)",
        (pid, kind, target, action, proposed, time.time()))


# --- delete removes the row, and takes its dedup rulings with it ------------
propose(1, 10)
con.execute("INSERT INTO dedup_ok (fact_a, fact_b) VALUES (10, 11)")
con.execute("INSERT INTO dedup_ok (fact_a, fact_b) VALUES (11, 10)")
con.execute("INSERT INTO dedup_ok (fact_a, fact_b) VALUES (11, 13)")
con.commit()

assert authority.resolve(con, 1, "delete") == "Fact deleted."
assert not con.execute("SELECT 1 FROM facts WHERE id=10").fetchone(), \
    "delete must remove the row, not set a status"
assert con.execute("SELECT status FROM proposals WHERE id=1").fetchone()[0] \
    != "pending", "the proposal must not stay in the Queue"
assert not con.execute(
    "SELECT 1 FROM dedup_ok WHERE fact_a=10 OR fact_b=10").fetchone(), \
    "the FK rows naming the deleted fact must go first"
assert con.execute(
    "SELECT 1 FROM dedup_ok WHERE fact_a=11 AND fact_b=13").fetchone(), \
    "a dedup ruling between two OTHER facts must survive"
print("delete removes the fact and clears only its own dedup rows OK")

# --- a second pending proposal about the same fact cannot be left dangling --
propose(2, 11)
propose(3, 11, action="update", proposed="Kaeli guards the north gate.")
con.commit()
assert authority.resolve(con, 2, "delete") == "Fact deleted."
assert con.execute("SELECT status FROM proposals WHERE id=3").fetchone()[0] \
    != "pending", "a sibling proposal about a deleted fact must be closed too"
print("sibling proposals about the deleted fact are closed OK")

# --- delete is refused where it has no meaning ------------------------------
propose(4, 12, action="dedup", proposed="12,13")
propose(5, 1, kind="entity", action="retype", proposed="place")
con.commit()
assert authority.resolve(con, 4, "delete") == "That proposal cannot be deleted."
assert con.execute("SELECT 1 FROM facts WHERE id=12").fetchone(), \
    "a dedup group is ruled by which member survives, so delete must not fire"
assert con.execute("SELECT status FROM proposals WHERE id=4").fetchone()[0] \
    == "pending", "a refused ruling must leave the proposal rulable"
assert authority.resolve(con, 5, "delete") == "That proposal cannot be deleted."
print("dedup groups and non-fact proposals refuse delete OK")

# --- reject still keeps the fact, which is the whole point of the third one -
propose(6, 13)
con.commit()
assert authority.resolve(con, 6, "reject") == "Proposal rejected."
assert con.execute("SELECT 1 FROM facts WHERE id=13").fetchone(), \
    "reject must keep the original"
print("reject still keeps the original OK")

# --- bulk: skips what it cannot take, and counts honestly -------------------
con.execute("INSERT INTO facts (id, entity_id, statement, status, created_at) "
            "VALUES (20, 1, 'Kaeli owns a dog.', 'canon', ?)", (time.time(),))
con.execute("INSERT INTO facts (id, entity_id, statement, status, created_at) "
            "VALUES (21, 1, 'Kaeli owns a cat.', 'canon', ?)", (time.time(),))
propose(7, 20)
propose(8, 21)
propose(9, 12, action="dedup", proposed="12,13")
con.commit()
msg = authority.resolve_many(con, [7, 8, 9], "delete")
assert msg == "2 facts deleted.", msg
assert con.execute("SELECT 1 FROM facts WHERE id=12").fetchone(), \
    "the dedup group in the selection must be skipped, not deleted"
print("bulk delete skips what it cannot take and counts honestly OK")

# --- a gone proposal is not counted -----------------------------------------
assert authority.resolve(con, 999, "delete") == "That proposal is gone."

# --- the button is actually on the card, and only where it means something --
# Jinja only fails at render time, so the markup is exercised rather than
# assumed. Probe the attribute, not the word: a bare "delete" matches shared
# JS on the page.
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

propose(30, 21, action="update", proposed="Kaeli owns two cats.")
con.commit()
page = TestClient(app).get("/world/1/queue/classic").text
assert 'value="delete"' in page, "the fact card must offer the third ruling"
assert "cannot be undone" in page, "and must say it is irreversible"

con.execute("UPDATE proposals SET status='rejected' WHERE id=30")
propose(31, 12, action="dedup", proposed="12,13")
con.commit()
page = TestClient(app).get("/world/1/queue/classic").text
assert page.count('value="delete"') == 1, (
    "only the bulk button: a dedup group is ruled by which member survives, "
    "so its card must not offer delete")
print("the Delete button renders on fact cards and not on dedup groups OK")

print("test_fact_delete OK")
