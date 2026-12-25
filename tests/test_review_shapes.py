"""The other two review shapes, and where oversight is set.

Three screens on the rebuilt record, all reached by URL only until cutover:

  /review/blocks        a chapter at a time, ruled as a block
  /review/exceptions    what went wrong, worst first
  /settings/oversight   the level and the four dials underneath it

What these tests pin:

  * the block's SCOPE is a choice with a per-profile default, and the three
    scopes really show different things
  * a block ruling settles the chapter and one undo puts it back
  * ticking rows rules only those
  * the exception list carries the three kinds he chose and NOT the audit
    sample
  * a REFUSED item shows its text, not just a reason - the thing that was
    missing until the exception list needed it
  * saving the settings page writes a profile dial, and clearing a box hands
    that dial back to the level
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

# BOTH databases go to a temp dir before the app is imported: the shell and
# theme still come from the old one, so pointing only db_next at a scratch file
# would write his real appearance settings.
_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "old.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import anchors, confidence, intake, matrix, nlp  # noqa: E402
from wikimatica import oversight, review  # noqa: E402
from wikimatica.app import app  # noqa: E402

c = TestClient(app)

# The old database only has to be non-empty enough for the shell to render.
old = db.connect()
old.execute("INSERT INTO worlds (name) VALUES ('W')")
old.commit()
old.close()

con = dn.connect()
CH1 = ("Utarou carried a plain iron sword. He had bought it in the northern "
       "market. The innkeeper eyed the blade warily.")
CH2 = "Beatrice guarded the gate. She had held the post for nine years."
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1,1,1,'One',?)", (CH1,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (2,1,2,'Two',?)", (CH2,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)
sent = {(r["source_id"], r["idx"]): r["id"] for r in con.execute(
    "SELECT id, source_id, idx FROM sentences")}


def mkfact(fid, statement, chapter, idx, stated=1):
    subj, pred, obj = nlp.structure(statement)
    con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
                "stated, status, origin, model, tier) VALUES (?,1,?,?,?,?,?,"
                "'provisional','ai','m','strict')", (fid, statement, subj, pred, obj, stated))
    con.commit()
    anchors.cite(con, "fact", fid, sent[(chapter, idx)], primary=True)
    confidence.apply(con, "fact", fid)


mkfact(1, "Utarou carried a plain iron sword.", 1, 1)
mkfact(2, "Utarou bought the sword in the northern market.", 1, 2)
mkfact(3, "The innkeeper distrusted Utarou.", 1, 3, stated=0)
mkfact(4, "Beatrice guarded the gate.", 2, 1)

D = oversight.dials(con, run={"oversight": "medium", "oversight_audit": 0})


# ------------------------------------------------------------ the block screen
r = c.get("/world/1/review/blocks")
assert r.status_code == 200, r.status_code
assert "One" in r.text and "Two" in r.text
assert "Utarou carried a plain iron sword." in r.text
print("the block screen renders every chapter with its waiting rows OK")

for scope in review.BLOCK_SCOPES:
    assert c.get(f"/world/1/review/blocks?scope={scope}").status_code == 200
print(f"and renders at all three scopes {review.BLOCK_SCOPES} OK")

# Promote everything, then check the three scopes genuinely differ.
oversight.sweep(con, 1, run={"oversight": "off", "oversight_audit": 0})
waiting = c.get("/world/1/review/blocks?scope=waiting").text
every = c.get("/world/1/review/blocks?scope=all").text
collapsed = c.get("/world/1/review/blocks?scope=collapsed").text
assert "Utarou carried a plain iron sword." not in waiting
assert "Utarou carried a plain iron sword." in every
assert "promoted without asking" in collapsed
print("the scopes differ: `waiting` hides what promoted, `all` shows it, "
      "`collapsed` puts it behind an expander OK")

con.execute("UPDATE facts SET status='provisional', protection='open'")
con.commit()


# ------------------------------------------------------------- ruling a block
r = c.post("/world/1/review/block", json={"chapter_id": 1, "action": "approve"})
out = r.json()
assert out["ruled"] == 3 and out["undo_steps"] == 1, out
left = [x["id"] for x in con.execute(
    "SELECT id FROM facts WHERE status='provisional'")]
assert left == [4], left
print(f"one block ruling settled chapter 1's {out['ruled']} rows, leaving "
      "chapter 2 alone OK")

c.post("/world/1/review/undo")
assert con.execute("SELECT COUNT(*) c FROM facts WHERE status='canon'"
                   ).fetchone()["c"] == 0
print("and Undo put the whole block back in one press OK")

r = c.post("/world/1/review/block", json={"chapter_id": 1, "action": "approve",
                                  "ids": [2]})
assert r.json()["ruled"] == 1, r.json()
assert con.execute("SELECT status FROM facts WHERE id=2").fetchone()[0] == "canon"
assert con.execute("SELECT status FROM facts WHERE id=1").fetchone()[0] \
    == "provisional"
print("ticking one row ruled only that row OK")
c.post("/world/1/review/undo")


# -------------------------------------------------------- the exception screen
# A refusal that carries its TEXT. Until the exception list needed it,
# intake logged only the reason - so a discarded claim left no trace of
# its content.
#
# The refusal used here is an UNCITED fact. It used to be the unbacked
# one, but `intake.gate_for` now holds those for review rather than
# discarding them - a durable fact distils and rewords, so the lexical
# gate was refusing four proposals in five on real text. An uncited claim
# is still refused outright: `hold` softens a citation that fails to
# verify, never the absence of one.
matrix.seed_calls(con)
res = matrix.resolve(con, "extract", model="m")
intake.take_facts(con, [{"entity_id": 1, "sentence_id": None,
                         "statement": "Utarou once ruled a distant province."}],
                  res=res)
con.execute("UPDATE citations SET anchor_state='broken' WHERE target_id=4")
con.commit()

r = c.get("/world/1/review/exceptions")
assert r.status_code == 200
assert "once ruled a distant province" in r.text, "refusal text is missing"
assert "no sentence cited" in r.text
print("the exception list shows WHAT was refused, not only that something "
      "was OK")

rows = review.exceptions(con, 1, dials=D)
whys = {x["why"] for x in rows}
assert whys <= set(review.EXCEPTION_KINDS), whys
assert "below-bar" in whys and "anchor" in whys and "refused" in whys, whys
assert not any("audit" in (x["detail"] or "") for x in rows)
print(f"and carries the three kinds he chose, {sorted(whys)}, with the audit "
      "sample deliberately absent OK")

for w in review.EXCEPTION_KINDS:
    assert c.get(f"/review/exceptions?why={w}").status_code == 200
print("each filter renders OK")


# ------------------------------------------------------------ the settings page
r = c.get("/settings/oversight")
assert r.status_code == 200
for lv in oversight.LEVELS:
    assert f'value="{lv}"' in r.text
assert "What this would do to everything waiting right now" in r.text
print("the settings page offers all five levels and previews the sweep OK")

r = c.post("/settings/oversight",
           data={"level": "high", "bar": "0.5", "protect": "", "audit": "20",
                 "block": "all"}, follow_redirects=False)
assert r.status_code == 303, r.status_code
d = oversight.dials(con, **oversight.scopes(con))
assert d["level"] == "high", d
assert d["bar"] == 0.5 and d["won"]["bar"] == "profile", d
assert d["audit"] == 20.0, d
# `protect` was left blank, so the LEVEL's value stands rather than a stale one.
assert d["protect_above"] == oversight.LEVEL_TABLE["high"]["protect_above"], d
assert oversight.block_scope(con, **oversight.scopes(con))[0] == "all"
print("saving writes profile dials, and a blank box hands that dial back to "
      f"the level ({d['protect_above']} from high) OK")

# And back again: clearing a box that HAD an override removes it.
c.post("/settings/oversight", data={"level": "high", "bar": "", "protect": "",
                                    "audit": "", "block": ""},
       follow_redirects=False)
d = oversight.dials(con, **oversight.scopes(con))
assert d["bar"] == oversight.LEVEL_TABLE["high"]["bar"], d
assert d["won"]["bar"] == "level:high", d
print("clearing an override that existed removes it too OK")

# ----------------------------------------------------- grouped, and mass-ruled
# HIS CALL: "accept all facts, all events, all things for a chapter." A fact
# and an event sitting next to each other are two different questions wearing
# one list.
con.execute("INSERT INTO events (id, story_id, description, status, origin, "
            "model, tier) VALUES (9,1,'Utarou reaches the market.',"
            "'provisional','ai','m','strict')")
con.commit()
anchors.cite(con, "event", 9, sent[(1, 2)], primary=True)
confidence.apply(con, "event", 9)

b = review.blocks(con, 1, dials=D)
ch1 = [x for x in b if x["chapter_id"] == 1][0]
kinds = [g["kind"] for g in ch1["groups"]]
assert kinds == ["fact", "event"], kinds
assert sum(g["n"] for g in ch1["groups"]) == ch1["waiting_n"]
print(f"chapter 1 groups by kind: "
      f"{ {g['kind']: g['n'] for g in ch1['groups']} } OK")

r = c.get("/world/1/review/blocks")
assert "Approve all facts" in r.text and "Approve all events" in r.text
print("and each group carries its own mass-approve button OK")

# One group at a time: approving the facts leaves the events alone.
out = c.post("/world/1/review/block", json={"chapter_id": 1, "action": "approve",
                                    "kinds": ["fact"]}).json()
assert out["ruled"] == 3, out
assert con.execute("SELECT status FROM events WHERE id=9").fetchone()[0] \
    == "provisional"
print(f"approving one group settled {out['ruled']} facts and left the event "
      "untouched OK")
c.post("/world/1/review/undo")


# --------------------------------------------------------------------- skip
# NOT A RULING: it clears rows he does not want to decide on now. They stay in
# the card stream, and the chapter says how many were set aside.
out = c.post("/world/1/review/block", json={"chapter_id": 1, "action": "skip"}).json()
assert out["action"] == "skip" and out["ruled"] == 4, out
ch1 = [x for x in review.blocks(con, 1, dials=D)
       if x["chapter_id"] == 1][0]
assert ch1["waiting_n"] == 0 and ch1["skipped_n"] == 4, ch1
assert con.execute("SELECT COUNT(*) c FROM facts WHERE status='canon'"
                   ).fetchone()["c"] == 0
print(f"skipping the rest cleared {out['ruled']} rows off the screen and ruled "
      "on none of them OK")

still = [r["id"] for r in review.pending(con, 1, kind="fact")]
# Fact 4 is chapter 2 and was NOT skipped, so it correctly leads: the queue
# orders unskipped first, then walks the book.
assert still[-3:] == [1, 2, 3] and still[0] == 4, still
print(f"they are still in the card stream, sorted to the back: {still} OK")

for _ in range(out["undo_steps"]):
    c.post("/world/1/review/undo")
ch1 = [x for x in review.blocks(con, 1, dials=D)
       if x["chapter_id"] == 1][0]
assert ch1["skipped_n"] == 0 and ch1["waiting_n"] == 4, ch1
print("and undo brings the whole skipped block back, not one row of it OK")

con.close()
print("all review-shape tests passed")
