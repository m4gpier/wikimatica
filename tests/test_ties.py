"""P4: the relationship table (plan section 7, his ruling on question 9).

THE MEASURED NEED. Twenty of fifty relationship refusals on his record were
one sentence: "`has` is for things, not people." Utarou owns Rhiney, May tames
Rhinoplasty — real ties in a book about people keeping monster girls, and a
seven-word vocabulary that was almost entirely person-to-person had nowhere to
put them. They were refused, and the model's work was thrown away.

The table widens the vocabulary, restricts by kind, hardens direction, and —
the part that matters most — makes a tie it cannot place a NOMINATION rather
than a refusal.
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

from wikimatica import extract, intake, matrix, review, ties  # noqa: E402


# ------------------------------------------------------------- THE TABLE
assert "other" in ties.TYPES, "the catch-all must never leave the table"
# EVERYTHING THE OLD VOCABULARY ACCEPTED IS STILL ACCEPTED. That is what makes
# this a widening rather than a change, and what stops a rescan of an existing
# record refusing rows it wrote last week.
for old in ties.LEGACY:
    assert old in ties.BY_NAME, old
assert len(ties.TYPES) > len(ties.LEGACY), "and it is genuinely wider"
# A DIRECTED TIE IS ONE WHERE ORDER IS THE MEANING.
assert "has" in ties.DIRECTED and "pet" in ties.DIRECTED
assert "family" not in ties.DIRECTED and "ally" not in ties.DIRECTED
print(f"the table carries {len(ties.TYPES)} types, every old one among them, "
      "and knows which are directed OK")


# ------------------------------------------------ THE ENDS ARE RESTRICTED
# The rule that caused the twenty refusals, kept where it is right and given
# somewhere to go where it is not.
assert ties.place("has", "character", "concept")[0] == "has"
assert ties.place("has", "character", "item")[0] == "has"
# A PERSON IS NOT A POSSESSION, and neither is a kind of creature — the rule
# that was right all along, now expressed by the table instead of by hand.
assert ties.place("has", "character", "character")[0] == "other"
assert ties.place("has", "character", "species")[0] == "other"
# AND THE TIE THAT USED TO BE REFUSED NOW HAS A NAME.
assert ties.place("pet", "character", "species")[0] == "pet"
assert ties.place("pet", "character", "character")[0] == "pet", \
    "Rhinoplasty is a named character, and still somebody's"
assert ties.place("lives_in", "character", "location")[0] == "lives_in"
assert ties.place("member_of", "character", "faction")[0] == "member_of"
print("`has` keeps the rule that was right, and the ties it was wrongly "
      "refusing have their own names OK")


# ---------------------------------------------------- DIRECTION IS HARDENED
# "Dryholm is Henrek's home town" and "Henrek is from Dryholm" are the same
# fact; a model asked for one gives whichever the sentence puts first. Reading
# its answer is not correcting it.
name, swap, why = ties.place("is_from", "location", "character")
assert (name, swap) == ("is_from", True), (name, swap, why)
assert ties.place("is_from", "character", "location")[1] is False
# A SYMMETRIC TYPE CANNOT BE SWAPPED INTO FITTING — both ends take the same
# kinds, so "it fits reversed" would be a fiction that let `family` join a
# character to a location.
assert ties.place("family", "character", "location") == \
    ("other", False, ties.place("family", "character", "location")[2])
print("ends given the wrong way round are swapped; a symmetric type is not "
      "swapped into fitting OK")


# ------------------------------------------- AN UNKNOWN KIND IS NOT A VERDICT
# Rule 4 again: a row the record has not typed is a gap in the record, not
# evidence the tie is wrong. Retyping on a missing kind would punish exactly
# the rows that know least about themselves.
assert ties.place("ally", "", "")[0] == "ally"
assert ties.place("has", "character", "")[0] == "has"
# And a world's OWN kind is never refused by a table that has not heard of
# it (2026-09-06 — the assert here used to pin the OPPOSITE, against its own
# comment: `skills` failed every tuple it was not in, "Utarou has Cooking
# Magic" landed as `other`, cross-type, and the old cleanup then deleted it.
# Only a kind the table itself NAMES can be at the wrong end of anything).
assert ties.place("has", "character", "skill")[0] == "has", \
    "a custom kind is unknown to the table, and unknown is not wrong"
assert ties.place("pet", "character", "skill")[0] == "pet"
# A BUILT-IN kind at the wrong end is still refused - the widening is only
# for kinds the table has no opinion about.
assert ties.place("has", "character", "character")[0] == "other"
assert "location" in ties._NAMED_KINDS and "skill" not in ties._NAMED_KINDS
print("an untyped or custom kind satisfies anything, because absent is not "
      "wrong OK")


# ------------------------------------------------------------- THE WORDING
# `pet` and `member_of` are names for a programmer; "keeps" and "belongs to"
# are what a writer is asked to rule on. One table, so the page, the card and
# the article prompt say the same words.
assert ties.reads("pet") == "keeps"
assert ties.reads("pet", reversed_=True) == "is kept by"
assert ties.reads("family") == "is family of"
assert ties.reads("nonsense") == "is connected to"
# THE PROMPT IS RENDERED FROM THE TABLE, never restated beside it — the fault
# the threads cap had, where the prompt named a number the dial overrode.
rendered = ties.for_prompt()
for tie in ties.TABLE:
    assert tie.name in rendered, tie.name
assert ties.for_prompt() in extract.ASKS["relationships"]
_enum = extract.SCHEMAS["relationships"]["properties"]["relationships"][
    "items"]["properties"]["type"]["enum"]
assert list(_enum) == list(ties.TYPES), "the decoder is offered the same list"
print("the prompt and the schema are rendered from the table, so they cannot "
      "drift from the door OK")


# --------------------------------------------------- WHAT THE DOOR DOES WITH IT
con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1,1,1,'Utarou keeps Rhiney. Henrek is from Dryholm.')")
for eid, nm, kind in ((1, "Utarou", "character"), (2, "Rhiney", "species"),
                      (3, "Dryholm", "location"), (4, "Henrek", "character"),
                      (5, "Perfect Immortality", "concept")):
    con.execute("INSERT INTO entities (id, world_id, name, type) "
                "VALUES (?,1,?,?)", (eid, nm, kind))
con.commit()
res = matrix.resolve(con, "extract", model="m", profile="max")


def take(a, b, rtype, note=""):
    return intake.take_relationships(
        con, [{"entity_a": a, "entity_b": b, "type": rtype, "note": note,
               "sentence_id": None, "chapter_id": 1}], res=res)


# THE TWENTY REFUSALS, admitted. This is the sentence the audit counted.
out = take(1, 2, "pet", "Utarou keeps Rhiney")
assert out.created and not out.refused, out.counts()
row = con.execute("SELECT type, entity_a, entity_b FROM relationships "
                  "WHERE id=?", (out.created[0],)).fetchone()
assert row["type"] == "pet" and row["entity_a"] == 1, dict(row)

# THE ENDS ARE SWAPPED RATHER THAN REFUSED.
out = take(3, 4, "is_from", "Dryholm is Henrek's home town")
assert out.created and not out.refused, out.counts()
row = con.execute("SELECT type, entity_a, entity_b FROM relationships "
                  "WHERE id=?", (out.created[0],)).fetchone()
assert (row["entity_a"], row["entity_b"]) == (4, 3), \
    "the person is at `a` whichever way the sentence put them"

# AND A TIE THE TABLE CANNOT PLACE IS KEPT, not dropped. The model committed
# to a relationship; filing it imprecisely beats losing it.
out = take(1, 3, "romantic", "he loves that town")
assert out.created and not out.refused, out.counts()
assert out.retyped == 1, out.counts()
row = con.execute("SELECT type, note FROM relationships WHERE id=?",
                  (out.created[0],)).fetchone()
assert row["type"] == "other", dict(row)
assert "loves that town" in (row["note"] or ""), "the note survives with it"
print("the door admits what it used to refuse, swaps what was back to front, "
      "and keeps what it cannot place OK")

# `has` STILL REFUSES A PERSON, which was the rule worth keeping.
out = take(1, 4, "has", "Utarou has Henrek")
assert out.retyped == 1 and out.created, out.counts()
assert con.execute("SELECT type FROM relationships WHERE id=?",
                   (out.created[0],)).fetchone()["type"] == "other"
out = take(1, 5, "has", "Utarou has Perfect Immortality")
assert out.created and out.retyped == 0, out.counts()
assert con.execute("SELECT type FROM relationships WHERE id=?",
                   (out.created[0],)).fetchone()["type"] == "has"
print("a person is still not a possession, and a skill still is OK")


# ------------------------------------------------------ AND IT READS ON SCREEN
row = con.execute(
    "SELECT * FROM relationships WHERE entity_a=1 AND entity_b=2").fetchone()
shown = review._claim_text(con, "relationship", row)
assert "Utarou" in shown and "Rhiney" in shown, shown
assert "keeps" in shown, ("the card shows how the tie READS, not its "
                          "programmer name", shown)
assert "pet" not in shown, shown
print("the queue card reads 'keeps', not 'pet' OK")

con.close()
print("all relationship-table tests passed")
