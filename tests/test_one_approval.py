"""Approving an entity means the same thing on every screen.

Found 2026-09-01 while inventorying the legacy entity queue for retirement -
his ruling that day: *"Legacy retires, every feature it has needs to be moved
into the new unified queue properly."* The inventory turned up something worse
than a missing feature: **the two queues already disagreed about what approving
an entity DOES**, and the newer one was the thin half.

    routers/entities._approve_pending   canon + entity_state='active'
                                        + aliases approved
                                        + a spin-off's facts moved
                                        + the stub page written
    review.approve                      canon + protection

So every entity ruled from `/review` or `/queue` came out half-approved: in the
wiki, with no article, its aliases still waiting, and if it was a spin-off its
facts still filed under the entity they were being taken OFF. Nothing errors
and each half looks right on its own screen, which is why it went unnoticed.

And rejection was worse, because it made a promise it could not keep. The
entity queue tells him a rejected name *"will not be offered again"*, and:

  - `review.py` contained the word `tombstone` ZERO times, so rejecting from
    the new views remembered nothing at all; and
  - `extract.py` and `intake.py` contained it zero times too, so even the
    LEGACY screen's tombstone did nothing against a rebuilt scan. Only
    `extraction._tombstoned` ever read the table, and that is the old
    pipeline. He rejected a name, the next scan proposed it again, and the
    queue he was clearing refilled itself with what he had just thrown out.

Both halves are fixed here: `review.reject` writes the tombstone, and
`extract.new_entity` - the one door eight scattered INSERTs now go through -
refuses a name that carries one.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp())
_db_iso.DB_PATH = _TMP / "next.db"
dn.DB_PATH = _TMP / "next.db"
dn.init()
_db_iso.init()

from wikimatica import extract, review  # noqa: E402

con = dn.connect()
con.executescript(
    "INSERT INTO worlds (id, name) VALUES (1, 'W');"
    "INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S');"
    "INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1);")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 1, 'One', 'Hope walked to the Mountain Keep.')")
con.commit()


def _entity(name, status="provisional"):
    con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
                "VALUES (1,?,'character',?,'ai')", (name, status))
    con.commit()
    return con.execute("SELECT id FROM entities WHERE name=?",
                       (name,)).fetchone()["id"]


# ------------------------------------------- 1. APPROVAL DOES ALL FOUR THINGS
src = _entity("Julia", "canon")
eid = _entity("Pinklia")
con.execute("INSERT INTO aliases (entity_id, alias, approved) "
            "VALUES (?,'Pink',0)", (eid,))
con.execute("INSERT INTO facts (entity_id, statement, status, origin) "
            "VALUES (?,'Pinklia wears a pink ribbon.','provisional','ai')",
            (src,))
fid = con.execute("SELECT id FROM facts ORDER BY id DESC LIMIT 1").fetchone()["id"]
con.execute("INSERT INTO spinoff_proposals (entity_id, source_entity_id, "
            "reason, fact_ids) VALUES (?,?,'a sister, not Julia',?)",
            (eid, src, json.dumps([fid])))
con.commit()

review.approve(con, "entity", eid, world_id=1, propagate=False)
row = con.execute("SELECT status, protection, entity_state FROM entities "
                  "WHERE id=?", (eid,)).fetchone()
assert row["status"] == "canon", dict(row)
assert row["protection"] == "no-destroy", dict(row)
# ONSTAGE IS NOT THE SAME AS REAL - `status` says it has been ruled on,
# `entity_state` says the story currently has them in it. Approving answers
# both, which is what the old single `status='active'` said in one word.
assert row["entity_state"] == "active", dict(row)
assert con.execute("SELECT approved FROM aliases WHERE entity_id=?",
                   (eid,)).fetchone()["approved"] == 1, \
    "an approved entity's aliases were left waiting in a second queue"
# THE SPIN-OFF'S FACTS MOVE, or the ruling is a no-op and the new row is an
# empty name.
assert con.execute("SELECT entity_id FROM facts WHERE id=?",
                   (fid,)).fetchone()["entity_id"] == eid
assert con.execute("SELECT COUNT(*) n FROM spinoff_proposals "
                   "WHERE entity_id=?", (eid,)).fetchone()["n"] == 0
assert con.execute("SELECT COUNT(*) n FROM pages WHERE entity_id=?",
                   (eid,)).fetchone()["n"] == 1, \
    "the stub appears the moment it is approved - free, and without it an " \
    "approved entity looks broken until a generate run reaches it"
print("approving an entity does all four things, not one OK")


# --------------------------------- 2. REJECTION IS REMEMBERED, AND HONOURED
gone = _entity("Investing")
review.reject(con, "entity", gone, world_id=1, propagate=False)
assert con.execute("SELECT COUNT(*) n FROM entities WHERE id=?",
                   (gone,)).fetchone()["n"] == 0
assert con.execute(
    "SELECT COUNT(*) n FROM tombstones WHERE world_id=1 AND kind='entity' "
    "AND value='Investing'").fetchone()["n"] == 1, \
    "\"it will not be offered again\" has to be written down somewhere"

# ...AND THE SCAN READS IT. This is the half that was missing even when the
# legacy screen wrote the tombstone: only `extraction._tombstoned` ever
# consulted the table, and that is the pipeline being replaced.
assert extract.tombstoned(con, 1, "Investing")
assert extract.tombstoned(con, 1, "investing"), "he ruled on a NAME, not a case"
assert not extract.tombstoned(con, 1, "Hope")
made = extract.new_entity(con, 1, "Investing", "concept", model="m",
                          tier="strict")
assert made == 0, "the door must refuse a name he rejected"
assert con.execute("SELECT COUNT(*) n FROM entities WHERE name='Investing'"
                   ).fetchone()["n"] == 0
# It is REFUSED, not silently dropped: the instrument carries the reason, the
# same way every other door refusal does.
assert con.execute(
    "SELECT COUNT(*) n FROM instrument_events WHERE kind='rejected' "
    "AND target_kind='entity'").fetchone()["n"] >= 1
# And an ordinary name still gets in.
assert extract.new_entity(con, 1, "Mountain Keep", "location", model="m",
                          tier="strict") > 0
print("a rejected name is remembered, and the scan will not offer it again OK")


# ----------------------------------------- 3. ONE DOOR, NOT EIGHT
_src = (Path(__file__).resolve().parent.parent / "wikimatica"
        / "extract.py").read_text(encoding="utf-8")
assert _src.count("INSERT INTO entities") == 1, \
    "eight byte-identical inserts is why the tombstone check had nowhere to " \
    "live; there is one door now and it must stay one"
assert "def new_entity" in _src
_rev = (Path(__file__).resolve().parent.parent / "wikimatica"
        / "review.py").read_text(encoding="utf-8")
assert "tombstones" in _rev
# AND THE LEGACY SCREEN DELEGATES rather than keeping a second definition.
# Two copies of a ruling is how the two `entity_check` branches came to mean
# opposite things twenty lines apart.
_ent = (Path(__file__).resolve().parent.parent / "wikimatica" / "routers"
        / "entities.py").read_text(encoding="utf-8")
_ap = _ent.split("def _approve_pending")[1][:1800]
assert "review.approve(" in _ap, \
    "the retiring screen must not be a second definition of approval"
assert "UPDATE entities SET status='canon'" not in _ap
_rj = _ent.split("def _reject_pending")[1][:1400]
assert "review.reject(" in _rj
print("there is one definition of approving and rejecting an entity OK")


# --- A DEDUP RULING MUST NOT BLOCK A REJECTION -----------------------------
# His report: "Entity denial isn't working in the card queue." `dedup_ok` holds
# his "these two are not duplicates" rulings and references `facts(id)` both
# ways round with NO ACTION, so once he had ruled on one pair, rejecting the
# entity owning either fact raised FOREIGN KEY constraint failed — and the card
# queue swallowed it, so the card vanished and nothing was deleted. It got
# worse as he worked the queue: 4 rows became 15 in an afternoon.
#
# `authority.delete_fact` had this right all along; `review.reject` and
# `_wipe_wiki_data` (finding 20) are the two places that did not.
con.execute("INSERT INTO entities (id, world_id, type, name, status, origin) "
            "VALUES (900,1,'character','Clive','provisional','ai')")
con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) VALUES "
            "(901,900,'Clive kept a ledger.','provisional','ai'), "
            "(902,900,'Clive kept the accounts.','provisional','ai')")
con.execute("INSERT INTO dedup_ok (fact_a, fact_b) VALUES (901, 902)")
con.commit()
out = review.reject(con, "entity", 900, world_id=1)
assert out["rejected"] >= 1, out
assert not con.execute("SELECT 1 FROM entities WHERE id=900").fetchone(), \
    "the entity must be gone"
assert not con.execute("SELECT 1 FROM facts WHERE entity_id=900").fetchone(), \
    "its facts go with it"
assert not con.execute("SELECT 1 FROM dedup_ok WHERE fact_a=901").fetchone(), \
    "and so does the dedup ruling that named them"
# The same fault by the other door: rejecting the FACT itself.
con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) VALUES "
            "(903,1,'A ledger was kept.','provisional','ai'), "
            "(904,1,'The accounts were kept.','provisional','ai')")
con.execute("INSERT INTO dedup_ok (fact_a, fact_b) VALUES (903, 904)")
con.commit()
review.reject(con, "fact", 903, world_id=1)
assert not con.execute("SELECT 1 FROM facts WHERE id=903").fetchone()
print("a dedup ruling no longer blocks rejecting an entity or a fact OK")


# --- A RELATIONSHIP NAMES BOTH ENDS, ON BOTH QUEUES ------------------------
# His report: "Relationships don't say who relationships are between in Card
# Queue, making it very difficult to parse." `CLAIM['relationship']` is `note`
# — the column an EDIT writes — so the card showed a fragment, or nothing at
# all, with neither end named and no type. "unlabeled" tells you nothing about
# who it is between.
con.execute("INSERT INTO entities (id, world_id, type, name, status, origin) "
            "VALUES (910,1,'character','Ada','canon','ai'), "
            "(911,1,'character','Bram','canon','ai')")
con.execute("INSERT INTO relationships (id, entity_a, entity_b, "
            "directed_from, type, note, status, origin) VALUES "
            "(920,910,911,910,'family','her brother','provisional','ai')")
con.commit()
rc = review.card(con, "relationship", 920)
assert "Ada" in rc["claim"] and "Bram" in rc["claim"], rc["claim"]
assert "family" in rc["claim"] and "her brother" in rc["claim"], rc["claim"]
assert "→" in rc["claim"], f"direction must show: {rc['claim']}"
listed = next((r for r in review.pending(con, 1, kind="relationship")
               if r["id"] == 920), None)
assert listed, "the relationship must be in the queue"
assert listed["claim"] == rc["claim"], (listed["claim"], rc["claim"])
# EDIT still writes the column it always wrote. Conflating the display claim
# with the editable one would type "Ada -> Bram: family" into `note`.
assert review.CLAIM["relationship"] == "note"
print(f"relationship reads {rc['claim']!r} on both queues OK")

print("all one-approval tests passed")
