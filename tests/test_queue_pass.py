"""Queue polish pass: bulk rulings on pending entities (with the duplicate /
spin-off carve-out), the shared picker's single-select mode, and the page's
volume controls."""
import sys
import tempfile
import time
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
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'Ch1', 'Rell met Sabin near Tolvar and Dace.', 'h1')")
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Rell', 'active', ?)", (time.time(),))


def queued(name, etype="character", dup=None):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at, "
                "dup_hint_entity_id) VALUES (1, ?, ?, 'provisional', ?, ?)",
                (etype, name, time.time(), dup))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


plain_a, plain_b = queued("Sabin"), queued("Tolvar", "location")
dupe = queued("Rel", dup=1)                       # scan thinks this is Rell
spin = queued("Dace")
con.execute("INSERT INTO spinoff_proposals (entity_id, source_entity_id, reason, "
            "fact_ids) VALUES (?, 1, 'own character', '[]')", (spin,))
con.commit()

# --- bulk approve promotes the plain ones and REFUSES the risky ones ---
r = c.post("/world/1/queue/classic/bulk",
           data={"action": "approve",
                 "entity_ids": [plain_a, plain_b, dupe, spin]},
           follow_redirects=False)
assert r.status_code == 303, r.status_code


def status(eid):
    row = con.execute("SELECT status FROM entities WHERE id=?", (eid,)).fetchone()
    return row["status"] if row else None


# Approval is canon (ruled on) plus onstage; `status` carries the verdict.
assert status(plain_a) == "canon" and status(plain_b) == "canon"
assert status(dupe) == "provisional", "a duplicate hint must survive bulk approve"
assert status(spin) == "provisional", "a spin-off must survive bulk approve"
# The flash says what was held back, so the skip is never silent.
msg = r.headers["location"].split("msg=")[1]
assert "2" in msg and "left%20for%20you" in msg, r.headers["location"]
# Approval is a real promotion: aliases approved and a stub page written.
assert con.execute("SELECT COUNT(*) n FROM pages WHERE entity_id=?",
                   (plain_a,)).fetchone()["n"] == 1
print("bulk approve + dup/spin-off carve-out OK")

# --- the carve-out is only on approve; bulk reject clears anything ---
r = c.post("/world/1/queue/classic/bulk", data={"action": "reject", "entity_ids": [spin]},
           follow_redirects=False)
assert status(spin) is None, "bulk reject removes the entity"
assert con.execute("SELECT COUNT(*) n FROM tombstones WHERE world_id=1 "
                   "AND value='Dace'").fetchone()["n"] == 1, "rejection is remembered"
assert not con.execute("SELECT 1 FROM spinoff_proposals WHERE entity_id=?",
                       (spin,)).fetchone(), "its spin-off proposal goes too"
print("bulk reject OK")

# --- bulk never touches another world's rows, or already-active ones ---
con.execute("INSERT INTO worlds (name) VALUES ('Other')")
other = con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                    "VALUES (2, 'character', 'Elsewhere', 'provisional', ?)",
                    (time.time(),))
other_id = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()
c.post("/world/1/queue/classic/bulk", data={"action": "approve", "entity_ids": [other_id]},
       follow_redirects=False)
assert status(other_id) == "provisional", "cross-world bulk must be a no-op"
print("bulk is world-scoped OK")

# --- the single-card path still works and shares the same helpers ---
r = c.post("/world/1/queue/classic/%d" % dupe,
           data={"action": "merge", "merge_into": 1, "misspelling": "true"},
           follow_redirects=False)
assert status(dupe) is None, "merged queue entry disappears"
alias = con.execute("SELECT approved, misspelling FROM aliases "
                    "WHERE entity_id=1 AND alias='Rel'").fetchone()
assert (alias["approved"], alias["misspelling"]) == (1, 1), dict(alias)
print("per-card merge OK")

# --- the page: volume controls, one shared picker, single-select radios ---
last = queued("Kestrel")
con.execute("INSERT INTO entities (world_id, type, name, status, created_at, "
            "dup_hint_entity_id) VALUES (1, 'location', 'Tolvarr', "
            "'provisional', ?, 1)", (time.time(),))
con.commit()
page = c.get("/world/1/queue/classic").text
assert 'id="pend-bulk"' in page and 'name="entity_ids"' in page
assert 'value="approve"' in page and 'value="reject"' in page
# Filters for working down a long queue — the shared bar (w1) plus the
# queue's own dup-only switch layered on it.
assert 'data-target="#pend-list"' in page and 'id="pend-dup"' in page
assert 'class="pill fbar-cat"' in page, "type pills with counts"
# The merge picker is the shared component in single mode: radios, one copy.
assert 'id="merge-dlg"' in page and "epick-one" in page
assert 'type="radio"' in page and 'name="merge_into"' in page
assert 'type="checkbox"\n                   name="merge_into"' not in page
assert page.count('name="merge_into"') == con.execute(
    # The merge dialog offers the SETTLED cast; the other queue cards are
    # unruled themselves and are not somewhere to file anything.
    "SELECT COUNT(*) n FROM entities WHERE world_id=1 AND status='canon'"
).fetchone()["n"], "exactly one picker for the page, not one per card"
# Forms must not nest: the bulk form is empty and controls join it by form=.
assert 'id="pend-bulk"></form>' in page
assert 'form="pend-bulk"' in page
print("queue page markup OK")

# --- empty queue explains itself instead of just saying "empty" ---
for eid in (plain_a, plain_b, last):
    con.execute("DELETE FROM pages WHERE entity_id=?", (eid,))
con.execute("DELETE FROM entities WHERE world_id=1 AND status='provisional'")
con.commit()
empty = c.get("/world/1/queue/classic").text
assert "Queue is empty" in empty and "/world/1/scan" in empty
print("empty state OK")

print("all queue-pass tests passed")
