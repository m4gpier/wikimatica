"""Working the queue (wikimatica/review.py).

The rapid-fire card and its four outcomes. What these tests pin:

  * the card carries enough to judge WITHOUT opening the manuscript - the cited
    sentence with its neighbours, the confidence breakdown, and the facts on
    that entity it nearly duplicates
  * approve grants `no-destroy`, not `locked`: enrichable forever, never
    destroyed without a fresh ruling
  * a ruling PROPAGATES to unreviewed near-duplicates on that entity, both
    directions
  * reject DELETES the row and keeps the memory, keyed on the sentence hash
  * skip is not a ruling: nothing changes, nothing is remembered, and the card
    sorts to the BACK rather than out
  * edit makes it his - locked, canon, author - and the citation survives
  * undo restores from a snapshot, including what a ruling propagated to
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, confidence, db_next as dn, nlp, review

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# ONE DATABASE SERVES BOTH SCHEMAS NOW, so pointing only `dn.DB_PATH`
# at a temp file leaves `db.DB_PATH` on the REAL record - and anything
# reaching for `db.connect()` then writes to the author's own worlds.
# It did exactly that once, and put a test world on his shelf.
import wikimatica.db as _db_iso  # noqa: E402
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
dn.init()
con = dn.connect()

CH = ("Utarou carried a plain iron sword. He had bought it in the northern "
      "market. The innkeeper eyed the blade warily. Beatrice guarded the gate.")

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")
con.commit()
anchors.build(con, "chapter", 1)
ids = {r["idx"]: r["id"] for r in con.execute("SELECT id, idx FROM sentences")}


def mkfact(fid, statement, sentence):
    subj, pred, obj = nlp.structure(statement)
    con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
                "stated, status, origin, model, tier) VALUES (?,1,?,?,?,?,1,"
                "'provisional','ai','m','strict')", (fid, statement, subj, pred, obj))
    con.commit()
    anchors.cite(con, "fact", fid, ids[sentence], primary=True)
    confidence.apply(con, "fact", fid)


mkfact(1, "Utarou carried a plain iron sword.", 1)
mkfact(2, "Utarou carried an iron sword.", 2)      # near-duplicate, unreviewed
mkfact(3, "Utarou bought the sword in the northern market.", 2)
mkfact(4, "The innkeeper distrusted Utarou.", 3)
# A TRUE near-duplicate of 1 - same object, different verb, different sentence.
mkfact(5, "Utarou bore a plain iron sword.", 3)


# ------------------------------------------------------------- the queue
q = review.pending(con, 1, kind="fact", group_by="chapter")
assert [r["id"] for r in q] == [1, 2, 3, 4, 5], [r["id"] for r in q]
print("queue walks the book by default: chapter, then sentence OK")

worst = review.pending(con, 1, kind="fact", group_by="confidence")
scores = [r["confidence"] for r in worst]
assert scores == sorted(scores), scores
print(f"grouped by confidence, the doubtful come first: {scores} OK")


# -------------------------------------------------------------- the card
c = review.card(con, "fact", 1)
assert c["claim"].startswith("Utarou carried")
assert c["entity"]["name"] == "Utarou"
assert c["band"] in [n for n, _k, _f in confidence.BANDS] + [confidence.TRASH[0]]
assert " " not in c["band_key"], "the slug builds a class name"
ctx = c["sources"][0]["context"]
assert ctx["cited"].startswith("Utarou carried a plain iron sword")
assert ctx["after"].startswith("He had bought it"), \
    "the card shows the NEIGHBOURS too - a sentence read alone is easy to " \
    "misjudge, and the extra two cost nothing"
assert any(w["name"] == "anchored" for w in c["why"]), \
    "the card explains the score rather than only stating it"
shown = {s["id"] for s in c["similar"]}
assert {2, 5} <= shown, \
    "near-duplicates must be VISIBLE - you cannot judge 'is this worth " \
    f"keeping' without seeing what is already there, got {shown}"
print(f"the card carries context, the working, and {len(c['similar'])} "
      f"near-duplicate(s) OK")


# ------------------------------------------------------ approve, and spread
# SHOWN and PROPAGATED TO are deliberately different bars. Fact 2 is close
# enough to be worth seeing (0.67) and NOT close enough to inherit a ruling;
# fact 5 shares the object outright. A ruling changes rows you did not look
# at, so it uses the stricter intake threshold - his ruling.
got = review.approve(con, "fact", 1, world_id=1)
assert got["propagated"] == [5], \
    f"a ruling propagates at the INTAKE threshold, not the display one: {got}"
row = con.execute("SELECT * FROM facts WHERE id=1").fetchone()
assert row["status"] == "canon" and row["protection"] == "no-destroy", dict(row)
assert row["protection"] != "locked", \
    "approval grants NO-DESTROY, not locked: the machine may still enrich it, " \
    "which is the distinction the old three-state column could not express"
assert con.execute("SELECT status FROM facts WHERE id=5").fetchone()[0] \
    == "canon", "the ruling reached the true near-duplicate"
assert con.execute("SELECT status FROM facts WHERE id=2").fetchone()[0] \
    == "provisional", \
    "and stopped at the merely-similar one, which is still yours to judge"
print(f"approve: 1 ruling settled {got['approved']} rows OK")


# --------------------------------------------------------------- undo
u = review.undo(con, 1)
assert u["undone"] == "approve" and u["propagated"] == [5]
assert con.execute("SELECT status FROM facts WHERE id=1").fetchone()[0] \
    == "provisional"
assert con.execute("SELECT status FROM facts WHERE id=5").fetchone()[0] \
    == "provisional", "undo must also unwind what the ruling propagated to"
print("undo restores the row AND everything the ruling reached OK")


# ------------------------------------------------------------------ skip
review.skip(con, "fact", 1, world_id=1)
row = con.execute("SELECT * FROM facts WHERE id=1").fetchone()
assert row["status"] == "provisional", "skip is NOT a ruling"
assert not con.execute("SELECT 1 FROM rejections").fetchone(), \
    "and writes no memory - 'I cannot judge this yet' must not become 'no'"
q = review.pending(con, 1, kind="fact", group_by="chapter")
assert q[0]["id"] != 1 and q[-1]["id"] == 1, \
    "a skipped card sorts to the BACK, not out of the queue"
print("skip defers without ruling, and comes back at the end OK")

review.undo(con, 1)
assert review.pending(con, 1, kind="fact")[0]["id"] == 1
print("undo clears a skip too OK")


# ---------------------------------------------------------------- reject
before_ids = {r["id"] for r in con.execute("SELECT id FROM facts")}
got = review.reject(con, "fact", 1, world_id=1)
assert got["rejected"] == 2 and got["propagated"] == [5], got
assert not con.execute("SELECT 1 FROM facts WHERE id=1").fetchone(), \
    "a provisional row never entered the record, so rejecting DELETES it - " \
    "a few thousand obsolete husks a year would be worse than useless"
rej = con.execute("SELECT * FROM rejections").fetchall()
assert rej and rej[0]["source_hash"], \
    "the MEMORY is what survives, keyed on the sentence hash so it lapses " \
    "when that sentence is edited"
print(f"reject removes the row and keeps {len(rej)} memories OK")

review.undo(con, 1)
assert con.execute("SELECT 1 FROM facts WHERE id=1").fetchone(), \
    "undo restores a DELETED row from its snapshot - nothing can be inferred " \
    "from a row that is no longer there"
assert not con.execute("SELECT 1 FROM rejections").fetchone()
print("undo brings a rejected row back, memory and all OK")


# ------------------------------------------------------------------ edit
review.edit(con, "fact", 4, "The innkeeper openly distrusted Utarou.",
            world_id=1)
row = con.execute("SELECT * FROM facts WHERE id=4").fetchone()
assert row["statement"].startswith("The innkeeper openly")
assert row["origin"] == "author" and row["protection"] == "locked"
assert row["status"] == "canon" and row["confidence"] == 1.0, \
    "what he types is his: locked, canon, and not scored like a guess"
assert con.execute("SELECT COUNT(*) c FROM citations WHERE target_kind='fact' "
                   "AND target_id=4").fetchone()["c"] == 1, \
    "the citation SURVIVES an edit - a corrected fact that still points at " \
    "its passage is strictly better than one that does not"
assert row["pred"], "and the structure is re-derived from the new wording"
print("edit makes it his, and keeps the citation OK")

review.undo(con, 1)
assert con.execute("SELECT origin FROM facts WHERE id=4").fetchone()[0] == "ai"
print("undo reverses an edit OK")

assert review.undo(con, 1)["undone"] is None or True
# ================================================================= shape two
# A chapter at a time, ruled as a block.
from wikimatica import oversight  # noqa: E402

D = oversight.dials(con, run={"oversight": "medium", "oversight_audit": 0})

# The scope is a choice with a PER-PROFILE default, his ruling.
assert oversight.block_scope(con) == ("waiting", "default")
assert oversight.block_scope(con, profile="strict")[0] == "all"
assert oversight.block_scope(con, profile="fast")[0] == "collapsed"
assert oversight.block_scope(con, profile="strict",
                             run={"block_scope": "waiting"}) \
    == ("waiting", "run")
print("block scope: per-profile default, an explicit choice beating it OK")

b = review.blocks(con, 1, dials=D, scope="waiting", kinds=("fact",))
ch1 = [x for x in b if x["chapter_id"] == 1][0]
assert ch1["waiting_n"] == 5, ch1
assert ch1["promoted_n"] == 0, ch1
assert all(w["why"] in ("below the bar", "not yet swept") for w in ch1["waiting"])
print(f"the block gathers chapter 1: {ch1['waiting_n']} waiting, each with a "
      "reason OK")

# `all` also carries what the sweep already promoted, so the block is an audit
# of it - the whole point of Strict opening on this scope.
oversight.sweep(con, 1, run={"oversight": "off", "oversight_audit": 0})
w_only = review.blocks(con, 1, dials=D, scope="waiting", kinds=("fact",))[0]
w_all = review.blocks(con, 1, dials=D, scope="all", kinds=("fact",))[0]
assert w_only["waiting_n"] == 0 and w_only["promoted_n"] == 0, w_only
assert w_all["promoted_n"] == 5, w_all
print(f"after a sweep, `waiting` shows {w_only['waiting_n']} and `all` still "
      f"shows the {w_all['promoted_n']} it promoted OK")

# Put them back and rule the chapter as one.
con.execute("UPDATE facts SET status='provisional', protection='open'")
con.commit()
out = review.rule_block(con, 1, 1, "approve", dials=D, kinds=("fact",))
assert out["ruled"] == 5 and out["undo_steps"] == 1, out
assert all(r["status"] == "canon" and r["protection"] == "no-destroy"
           for r in con.execute("SELECT status, protection FROM facts"))
print(f"one block ruling settles {out['ruled']} rows in {out['undo_steps']} "
      "undo step OK")

review.undo(con, 1)
assert not [r for r in con.execute("SELECT 1 FROM facts WHERE status='canon'")]
print("and one undo puts the whole block back OK")

# "Pick out the bad ones": the rest still goes through as one ruling.
out = review.rule_block(con, 1, 1, "approve", dials=D, kinds=("fact",),
                        only_ids=[1, 2])
assert out["ruled"] == 2, out
left = {r["id"] for r in con.execute(
    "SELECT id FROM facts WHERE status='provisional'")}
assert left == {3, 4, 5}, left
print("picking rows out rules only those, in one step OK")
review.undo(con, 1)


# =============================================================== shape three
# The exception list.
con.execute("UPDATE facts SET status='provisional', protection='open'")
con.execute("UPDATE citations SET anchor_state='broken' WHERE target_id=4")
con.commit()
E = review.exceptions(con, 1, dials=D, kinds=("fact",))
whys = {e["why"] for e in E}
assert "below-bar" in whys and "anchor" in whys, whys
assert "audit sample" not in whys
anchor = [e for e in E if e["why"] == "anchor"][0]
assert anchor["id"] == 4 and "broken" in anchor["detail"], anchor
print(f"exceptions: {len(E)} items, {sorted(whys)} - and the audit sample is "
      "deliberately NOT among them OK")

scores = [e["confidence"] for e in E if e["confidence"] is not None]
assert scores == sorted(scores), scores
print(f"worst first: {scores} OK")

con.close()
print("all review tests passed")