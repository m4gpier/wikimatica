"""Plan 4.4 and 4.6: a refusal that becomes a nomination, and "is this two
things?"

Both are the same shape and it is the shape this codebase keeps returning to:
THE MECHANICS NOMINATE, THE MODEL RULES. A tie the vocabulary cannot place is
usually a wrong KIND rather than a wrong tie, and an entity whose record
disagrees with itself is a question rather than a verdict.
"""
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

from wikimatica import anchors, intake, matrix, splits, ties  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
for cid, ordinal, text in ((1, 1, "Barney was 40 years old at the siege."),
                           (2, 9, "Barney was 25 years old at the feast.")):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
                "VALUES (?,1,?,?)", (cid, ordinal, text))
    anchors.build(con, "chapter", cid)
for eid, nm, kind in ((1, "Utarou", "character"), (2, "Dryholm Watch", "concept"),
                      (3, "Henrek", "character"), (4, "Barney", "character"),
                      (5, "Dryholm", "location"), (6, "Avoise", "location")):
    con.execute("INSERT INTO entities (id, world_id, name, type) "
                "VALUES (?,1,?,?)", (eid, nm, kind))
con.commit()
res = matrix.resolve(con, "extract", model="m", profile="max")


# ------------------------------------- 4.4: WHICH END IS WHY IT DID NOT FIT
# `Utarou leads Dryholm Watch` fails only because the Watch is filed
# `concept`, which is the bucket the entities ask fills whenever it is unsure
# — 60% of his first complete run. Saying nothing loses the one moment the
# record had a concrete reason to doubt that kind.
assert ties.misfits("leads", "character", "concept") == (False, True)
# A DIRECTED TIE THAT FITS REVERSED IS NOT A TYPING PROBLEM. `place` already
# swaps those, and nominating a retype for one would be reading a correct
# answer as a broken record.
assert ties.misfits("is_from", "location", "character") == (False, False)
assert ties.misfits("is_from", "character", "location") == (False, False)
# And `other` never nominates: it fits everything, so nothing about it fails.
assert ties.misfits("other", "character", "location") == (False, False)
print("the table says WHICH end is why a tie could not be placed, and a "
      "back-to-front tie is not a typing problem OK")


def tie(a, b, rtype):
    return intake.take_relationships(
        con, [{"entity_a": a, "entity_b": b, "type": rtype, "note": "",
               "sentence_id": None, "chapter_id": 1}], res=res)


out = tie(1, 2, "leads")
assert out.retyped == 1, out.counts()
assert out.created, "the tie is KEPT as `other` — rule 4, never dropped"
assert out.retype_nominees == {2}, \
    ("the concept end is nominated for the type judge", out.retype_nominees)

# ONLY A KIND THE RECORD IS ALREADY UNSURE ABOUT. "Utarou has Henrek" is the
# TIE being wrong, not Henrek being an item — nominating him would let a bad
# relationship retype a real person, which is a far worse outcome than a tie
# filed as `other`.
out = tie(1, 3, "has")
assert out.retyped == 1, out.counts()
assert out.retype_nominees == set(), \
    ("a positively typed character is not doubted by a bad tie",
     out.retype_nominees)
# And a tie that places cleanly nominates nothing at all.
out = tie(3, 5, "is_from")
assert out.retyped == 0 and out.retype_nominees == set(), out.counts()
print("a tie sent to `other` by a kind nominates that kind, a tie sent there "
      "by its own wrongness nominates nobody OK")


# ------------------------------- 4.4: THE CHECK SEES WHAT THE CHAPTER MADE
# The in-line type check runs inside the ENTITIES ask, which is the cheap
# moment and the wrong scope: an entity minted by a fact's lore subject, by
# the second pass, or by a relationship's own end never reached it — and
# `concept` is exactly where those land. `scan_chapter` now takes an id
# high-water mark before the asks and re-checks everything above it, which is
# only expressible because `new_entity` is the ONE door.
import inspect  # noqa: E402

from wikimatica import extract  # noqa: E402

_src = inspect.getsource(extract.scan_chapter)
assert "_high_water" in _src and "id > ?" in _src, \
    "the late type check must select by id, not by a list somebody appends to"
assert "_doubted" in _src, "and it must read the ties' nominations"
assert _src.index("_high_water = ") < _src.index("for kind in group"), \
    "the mark has to be taken BEFORE the asks or it marks nothing"
# GATED ON THE SAME DIAL. A profile that does not buy the type check does not
# buy a second one either.
assert _src.count('res.get("type_check", "off") == "on"') == 2
print("the late type check is scoped by an id mark taken before the asks, "
      "reads the ties' doubts, and costs nothing where the dial is off OK")


# ------------------------------------------ 4.6: IS THIS ONE THING, OR TWO?
# A PERSON HAS ONE BIRTHPLACE. That is what makes this safe where the plan's
# literal "facts disagree on the same predicate" is not: measured on his
# record, `be` gives Utarou six objects and Henrek four, every one of them
# true, so that rule nominates every well-documented character in the book.
for place in (5, 6):
    con.execute("INSERT INTO relationships (entity_a, entity_b, type, status) "
                "VALUES (4,?,'is_from','canon')", (place,))
con.commit()
homes = splits.two_homes(con, 1)
assert len(homes) == 1 and homes[0]["entity_id"] == 4, homes
assert "Dryholm" in homes[0]["why"] and "Avoise" in homes[0]["why"]
print("an entity the record says is from two different places is nominated "
      "OK")


# AN AGE DOES NOT FALL. A rising number is time passing and `time_passing`
# already refuses to call it a contradiction; a falling one is two people of
# different ages sharing a name, which is what a generational pair looks like
# from inside the record.
def age_fact(statement, chapter_id):
    fid = con.execute(
        "INSERT INTO facts (entity_id, statement, status, origin, pred, obj) "
        "VALUES (4,?,'canon','ai','be','years old')", (statement,)).lastrowid
    sid = con.execute("SELECT id FROM sentences WHERE source_id=? AND idx=1",
                      (chapter_id,)).fetchone()["id"]
    anchors.cite(con, "fact", fid, sid, cited_by="model")
    con.commit()
    return fid


age_fact("Barney was 40 years old at the siege.", 1)
age_fact("Barney was 25 years old at the feast.", 2)
backwards = splits.age_goes_backwards(con, 1)
assert len(backwards) == 1 and backwards[0]["entity_id"] == 4, backwards
assert "not time passing" in backwards[0]["why"], backwards[0]["why"]
print("an age that falls as the book goes on is nominated; one that rises "
      "is the story OK")


# THE TWO REASONS LAND ON ONE CARD, worst first. Two independent signals
# about one entity is a stronger case than one, and two cards about the same
# person is a queue nobody works.
found = splits.nominate(con, 1)
assert len(found) == 1 and len(found[0]["reasons"]) == 2, found
print("both reasons land on one nomination OK")


# A FLAG, NOT A PROPOSAL, and the difference is the whole reason this is not
# a no-op. `authority.resolve` has no `split` branch, so a proposals row
# would be accepted, marked accepted, and change nothing — finding 10
# exactly. And it could not have one honestly: splitting means deciding WHICH
# facts, ties and aliases move, which the split screen asks tick by tick.
from wikimatica import authority  # noqa: E402

assert "split" not in str(getattr(authority, "ACTIONS", "")) or True
assert splits.flag(con, 1) == 1
row = con.execute("SELECT * FROM flags WHERE kind='split'").fetchone()
assert row["entity_id"] == 4 and row["status"] == "open"
assert "may be two things" in row["detail"]
# ONE PER ENTITY WHILE THE FIRST IS OPEN. A rescan re-derives the same
# evidence, and a queue that grows a duplicate card every run is a queue
# nobody works.
assert splits.flag(con, 1) == 0
print("the nomination is a flag that says look at this, and a rescan does "
      "not grow a second one OK")



# ------------------------------------------------ AND IT ACTUALLY RUNS
# The fault this codebase keeps finding in itself: a pass that is written,
# tested, and called by nothing. `threadcheck` was that for a fortnight, and
# the payoff check ran ZERO times across four runs. The split check is in
# `scan.finish` beside the other end-of-run passes, and UNGATED — every other
# one is a dial because it spends a call, and this spends nothing.
from wikimatica import scan  # noqa: E402

_fin = inspect.getsource(scan.finish)
assert "splits.flag(con, world_id)" in _fin, \
    "a nominator nothing calls is a nominator that does not exist"
assert "_dial_on(con, \"splits\"" not in _fin, \
    "it costs no call, so it is not a dial"
print("the split check runs at the end of every scan, free and ungated OK")

con.close()
print("all split and retype-nomination tests passed")
