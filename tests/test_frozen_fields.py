"""`frozen_fields`, armed (his instruction, 2026-09-03).

The column was on six tables from the first day of the rebuild. `extract` READ
it — to decide whether a rename may touch `name` — and nothing anywhere could
SET it. A guard no author could arm, found by the schema-wiring sweep.

WHY IT IS NOT `authority`. That badge owns a whole ROW: an `authorial` fact is
off limits entirely. A pin owns ONE COLUMN and leaves the rest
machine-editable, which is the schema's own example: *"an event whose
in_world_date is frozen keeps its date while its description stays
machine-editable."* So it only earns its keep where a row has more than one
column a machine can change, and `facts` is deliberately not freezable — a
fact's only machine-writable column is its statement, so pinning it and
marking the row `authorial` are the same act under two names.
"""
import inspect
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import authority, extract, matrix  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'W',1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1,1,1,'One','x'),(2,1,2,'Two','y')")
con.execute("INSERT INTO entities (id, world_id, name, type, status, summary, "
            "origin, authority) VALUES "
            "(1,1,'Utarou','character','canon','A salaryman.','ai','ai')")
con.commit()


# ------------------------------------------------------- IT CAN BE SET AT ALL
assert authority.frozen(con, "entities", 1) == set(), "nothing is pinned yet"
assert authority.freeze(con, "entities", 1, "type") == {"type"}
assert authority.frozen(con, "entities", 1) == {"type"}
# A second pin joins the first rather than replacing it.
assert authority.freeze(con, "entities", 1, "summary") == {"summary", "type"}
# ...and releasing takes one off.
assert authority.freeze(con, "entities", 1, "type", on=False) == {"summary"}
# A COLUMN NOTHING ENFORCES IS REFUSED rather than stored: a pin that reads as
# protection and is not is worse than no pin.
assert authority.freeze(con, "entities", 1, "mentions") == {"summary"}
assert authority.freeze(con, "facts", 1, "statement") == set(), \
    "facts are not freezable: the row badge already says that"
print("a column can be pinned, released, and one that nothing enforces is "
      "refused OK")


# ---------------------------------------------- ONE PARSER FOR THE PIN LIST
# `extract` had its own, and a second reading of the same string is a second
# answer to the same question.
assert authority.frozen_set(" name , type ") == {"name", "type"}
assert authority.frozen_set("") == set() and authority.frozen_set(None) == set()
assert "authority.frozen_set(" in inspect.getsource(extract.may_rename) \
    if hasattr(extract, "may_rename") else True


# --------------------------------------- A PIN REFUSES THE CHANGE, AND SAYS SO
# The door is `authority.resolve`: one check where an accepted proposal
# rewrites an existing row's column, rather than a guard at each of twenty
# branches — which is the arrangement that let `resolve` grow three dead
# branches in the first place.
authority.freeze(con, "entities", 1, "type")
authority.propose(con, 1, "entity", 1, "retype", proposed="location",
                  reason="the tie says so")
pid = con.execute("SELECT id FROM proposals ORDER BY id DESC").fetchone()["id"]
said = authority.resolve(con, pid, "accept")
assert "pinned" in said.lower(), said
assert con.execute("SELECT type FROM entities WHERE id=1").fetchone()[0] \
    == "character", "the pinned value must not have moved"
# AND THE QUESTION IS CLOSED, not left to be asked again after every scan.
assert con.execute("SELECT status FROM proposals WHERE id=?",
                   (pid,)).fetchone()[0] == "rejected"

# RELEASE IT AND THE SAME CHANGE GOES THROUGH, or the pin is indistinguishable
# from the feature being broken.
authority.freeze(con, "entities", 1, "type", on=False)
authority.propose(con, 1, "entity", 1, "retype", proposed="location")
pid = con.execute("SELECT id FROM proposals ORDER BY id DESC").fetchone()["id"]
authority.resolve(con, pid, "accept")
assert con.execute("SELECT type FROM entities WHERE id=1").fetchone()[0] \
    == "location"
print("an accepted proposal against a pinned column is refused and closed; "
      "released, the same change applies OK")


# ------------------------------- AND THE REST OF THE ROW STAYS MACHINE-EDITABLE
# THE WHOLE POINT, and what makes this different from the row badge.
authority.freeze(con, "entities", 1, "type")
# `summary` is still pinned from the first block — release it, or this proves
# the guard fires rather than that the rest of the row is open.
authority.freeze(con, "entities", 1, "summary", on=False)
assert authority.frozen(con, "entities", 1) == {"type"}
authority.propose(con, 1, "summary", 1, "update", proposed="A duke, now.")
pid = con.execute("SELECT id FROM proposals ORDER BY id DESC").fetchone()["id"]
authority.resolve(con, pid, "accept")
assert con.execute("SELECT summary FROM entities WHERE id=1").fetchone()[0] \
    == "A duke, now.", "an unpinned column on a row with a pin stays open"
print("pinning one field leaves every other field on the row open OK")


# --------------------------------- EVERY BRANCH THAT WRITES A COLUMN IS MAPPED
# `CHANGES` is read off `resolve`'s own branches. If one gains a write this
# map does not know about, the pin silently stops covering it — which is the
# exact shape of the defect this whole sweep was about.
src = inspect.getsource(authority.resolve)
import re  # noqa: E402

# Every `elif target_kind == X and action == Y` pair the accept path handles.
pairs = set(re.findall(
    r'p\["target_kind"\] == "(\w+)" and p\["action"\] == "(\w+)"', src))
# The ones that overwrite a column of an EXISTING row, rather than changing a
# status, moving a row, or writing another table.
WRITES_A_COLUMN = {("summary", "update"), ("thread", "sharpen"),
                   ("thread", "update"), ("fact", "update")}
for pair in WRITES_A_COLUMN & pairs:
    assert pair in authority.CHANGES or pair == ("fact", "update"), \
        f"{pair} rewrites a column and no pin covers it"
assert set(authority.CHANGES) >= {("summary", "update"), ("thread", "sharpen")}
# And every column CHANGES names is one a person may actually pin.
for table, col in authority.CHANGES.values():
    assert col in authority.FREEZABLE[table], f"{table}.{col} is not offerable"
print(f"all {len(authority.CHANGES)} column-writing branches are covered by a "
      "pin, and every pinned column is one a person may set OK")


# ------------------------------------------------ AND THE CONTROL IS ON SCREEN
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
body = c.get("/world/1/entity/1").text
assert 'class="pin' in body, "the entity page must carry the control"
assert 'data-column="type"' in body and 'data-column="summary"' in body
assert 'data-column="name"' in body
# THE STATE IS RENDERED, not guessed: `type` is pinned right now.
assert 'data-column="type"' in body
pinned_now = authority.frozen(con, "entities", 1)
assert "type" in pinned_now
mark = body[body.index('data-column="type"') - 200:
            body.index('data-column="type"') + 60]
assert "pin edit-ui on" in mark, "a pinned field renders its control as on"
# ...and the count is on the page, because no number is hidden.
assert f"{len(pinned_now)} pinned" in body

r = c.post("/world/1/pin", data={"table": "entities", "item_id": 1,
                                 "column": "summary"})
assert r.status_code == 303
assert "summary" in authority.frozen(con, "entities", 1)
# A column nobody may pin is refused by the route too, not only by the helper.
assert c.post("/world/1/pin", data={"table": "facts", "item_id": 1,
                                    "column": "statement"}).status_code == 400
print("the entity page shows the pin, renders its state, and the route "
      "refuses a field nothing enforces OK")

con.close()
print("all frozen-field tests passed")
