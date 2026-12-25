"""Four structural faults found by auditing a real 48-chapter run against the
manuscript, 2026-08-31. None of them was hallucination.

  1. A SECOND WRITE PATH WITH NO RULES. `intake.take_threads` refuses a
     compound or over-long question; `authority.resolve`'s `sharpen` wrote one
     straight into the row. 47 sharpens were accepted on that run and five
     turned a clean single question INTO a compound one - on `thread_apply:
     auto` that lands unread. One door means one door.
  2. THE FIX WAS APPLIED TO THE COPY. A lore subject with no doubt was
     inserted as a `concept` with NO gate at all, while the SECOND pass
     carried both gates and a comment explaining why. That minted `ritual`,
     `ritual performed`, `graveyard`, `watch tower` and `monster woman` as
     canon entities.
  3. AND THE GATE WOULD NOT HAVE HELD ANYWAY. `proper_noun` searched
     case-sensitively for the candidate AS GIVEN, so a LOWERCASE candidate
     matched its own lowercase occurrences and scored like a name; and
     `_common_noun` returned 0.0 for anything already lowercase. Both waved
     every lowercase candidate through.
  4. `cited_by` WAS A DEFAULT, NOT A MEASUREMENT. Eleven primary citations
     shared zero content words with their claim and every one said `lexical`,
     the word that means "the words genuinely agree". One cited the sentence
     "Yeah".

And the fifth, found while rehearsing the migration for (4) on a copy of his
live file: rebuilding a table whose indexes have followed it through a rename
silently leaves the new table with NO INDEXES.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "next.db"
_db_iso.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()

from wikimatica import (anchors, authority, confidence, extract,  # noqa: E402
                        intake, matrix, terminology, threadcheck)

con = dn.connect()
matrix.seed_calls(con)
CH = ("Utarou performed the ritual at dawn. The graveyard lay beyond the "
      "watch tower, and Nugenesis had named it. A monster woman waited there "
      "for Nugenesis, who had crossed the graveyard before.")
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (1,1,1,?)", (CH,))
con.commit()
anchors.build(con, "chapter", 1)
res = matrix.resolve(con, "extract", model="m", profile="max")


# ------------------- 1. A SHARPEN IS A DOOR, AND OBEYS THE DOOR'S RULES
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(1,1,'Who is Templar Adam?',1,'open','provisional')")
con.commit()
# A COMPOUND SHARPEN IS CUT, exactly as the door cuts one: the first question
# is the thread and refusing the whole card would throw it away.
cut = threadcheck._propose(
    con, 1, 1, "sharpen",
    "Who is Templar Adam and what is his role in this expedition?", "", None)
authority.resolve(con, cut, "accept")
assert con.execute("SELECT description FROM threads WHERE id=1").fetchone()[
    "description"] == "Who is Templar Adam?", "cut at the join, like the door"

# What CANNOT be salvaged is refused, and the row does not move.
bad = threadcheck._propose(
    con, 1, 1, "sharpen",
    "Who is Templar Adam of the Avoisan order " + " ".join(["and"] * 30) + "?",
    "", None)
msg = authority.resolve(con, bad, "accept")
assert "not an improvement" in msg, msg
assert con.execute("SELECT description FROM threads WHERE id=1").fetchone()[
    "description"] == "Who is Templar Adam?", "the row must not have moved"
assert con.execute("SELECT status FROM proposals WHERE id=?",
                   (bad,)).fetchone()["status"] == "rejected"

# And a sharpen that is genuinely an improvement still lands untouched.
ok = threadcheck._propose(con, 1, 1, "sharpen",
                          "Who is Templar Adam of the Avoisan order?", "", None)
authority.resolve(con, ok, "accept")
assert con.execute("SELECT description FROM threads WHERE id=1").fetchone()[
    "description"] == "Who is Templar Adam of the Avoisan order?"
print("a sharpen obeys the same shape rules as the door it bypassed OK")


# ------------------ 2/3. THE NAME TESTS SEE A LOWERCASE CANDIDATE
# Every junk name here is a real entity from his 48-chapter run.
for junk in ("ritual", "graveyard", "watch tower", "monster woman"):
    assert extract.proper_noun(CH, junk) == 0, \
        f"{junk!r}: a lowercase word is not a name, whatever it matches"
    assert extract._common_noun(CH, junk) >= extract.COMMON_NOUN_RATIO, \
        (junk, extract._common_noun(CH, junk))
# ...and a real name still walks in.
assert extract.proper_noun(CH, "Nugenesis") >= 1
assert extract._common_noun(CH, "Nugenesis") == 0.0
# SENTENCE CASE IS NOT A NAME: capitalised only where a sentence started, and
# lower case everywhere else, scores nothing. This is the case `lore_subject`
# manufactures - it builds a candidate from a claim's opening words.
assert extract.proper_noun("Ritual magic began at dawn. Utarou watched the "
                           "ritual and said nothing.", "Ritual") == 0
# But a capital mid-sentence IS the evidence, wherever it sits.
assert extract.proper_noun("At dawn the Ritual began.", "Ritual") == 1
print("the name tests separate a lowercase common noun from a real name OK")

# The first pass now puts a name the chapter never capitalises to the check,
# which is what the SECOND pass has always done.
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "extract.py").read_text(encoding="utf-8")
assert src.count("never used as a name in this chapter") == 1, \
    "the first-pass lore path must gate on the same evidence"
# ANCHOR ON THE CALL, NOT ITS ARGUMENT. This read `lore_subject(it.get` and
# broke the moment the call took a second argument and wrapped over two
# lines - a guard that fails on reformatting is a guard nobody trusts.
_first = src.split("cand, doubt = lore_subject(")[1][:1800]
assert "COMMON_NOUN_RATIO" in _first and "proper_noun(" in _first, \
    "and it must apply BOTH gates, not just the doubt the model volunteered"
print("the first-pass lore path gates what the second pass always gated OK")


# --------------------------- 4. `cited_by` SAYS WHAT WAS MEASURED
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")
con.commit()
SID = [r["id"] for r in con.execute(
    "SELECT id FROM sentences WHERE source_id=1 ORDER BY idx")]

# A claim whose words agree with the sentence it cites - RESTATED, not
# copied, because Everything refuses a fact that is a sentence of his prose
# handed back to him.
good = intake.take_facts(con, [
    {"entity_id": 1, "chapter_id": 1, "sentence_id": SID[0],
     "statement": "Utarou is someone who performed a dawn ritual."}], res=res)
assert good.created, good.refused
assert con.execute("SELECT cited_by FROM citations WHERE target_id=? AND "
                   "target_kind='fact'", (good.created[0],)).fetchone()[
    "cited_by"] == "lexical"

# A claim pointed at a sentence that says nothing of the kind. It is KEPT -
# a pointer to check beats none - and it says so.
weak = intake.take_facts(con, [
    {"entity_id": 1, "chapter_id": 1, "sentence_id": SID[1],
     "statement": "Utarou commands a fleet of seventy ships."}], res=res)
assert weak.created, weak.counts()
assert con.execute("SELECT cited_by FROM citations WHERE target_id=? AND "
                   "target_kind='fact'", (weak.created[0],)).fetchone()[
    "cited_by"] == "unverified", "the label must not say the words agree"
# AND IT COUNTS FOR NOTHING, which is the point of recording it honestly.
assert confidence.ANCHORED_BY["unverified"] == 0.0
score, _ = confidence.score(con, "fact", weak.created[0])
assert score < 0.5, score
print("a citation nothing verified is labelled `unverified` and scores as "
      "such OK")

# The caller still speaks for what IT knows.
told = intake.take_facts(con, [
    {"entity_id": 1, "chapter_id": 1, "sentence_id": SID[1],
     "statement": "Utarou keeps a second name.", "cited_by": "model"}],
    res=res)
assert con.execute("SELECT cited_by FROM citations WHERE target_id=? AND "
                   "target_kind='fact'", (told.created[0],)).fetchone()[
    "cited_by"] == "model"
print("and a caller that read both still says so OK")


# --------------------------- the migration keeps the rows AND the indexes
idx = sorted(r["name"] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type='index' AND "
    "tbl_name='citations'") if not r["name"].startswith("sqlite_"))
assert idx == ["citations_anchor", "citations_sentence", "citations_source",
               "citations_target"], idx
assert "'unverified'" in con.execute(
    "SELECT sql FROM sqlite_master WHERE name='citations'").fetchone()["sql"]
print("citations carries the widened vocabulary and all four indexes OK")


# ------------- DRIFT BECOMES A RULING INSTEAD OF A WALL NOBODY READS
con.execute("INSERT INTO entities (id, world_id, name, type) VALUES "
            "(2,1,'Avoisan Church','location'), "
            "(3,1,'Avoisian Church','concept')")
con.commit()
moved = terminology.hint_entities(
    con, 1, [("Avoisan Church", 57), ("Avoisian Church", 11)])
assert moved == 1, moved
assert con.execute("SELECT dup_hint_entity_id FROM entities WHERE id=3"
                   ).fetchone()["dup_hint_entity_id"] == 2, \
    "the rarer spelling points at the commoner one, which is the author's vote"
assert con.execute("SELECT dup_hint_entity_id FROM entities WHERE id=2"
                   ).fetchone()["dup_hint_entity_id"] is None
# Idempotent, and it never overwrites a hint that is already there.
assert terminology.hint_entities(
    con, 1, [("Avoisian Church", 11), ("Avoisan Church", 57)]) == 0
print("a spelling-drift cluster of two entities becomes a duplicate hint OK")


# ----------- AND A NAME THAT CONTAINS AN ENTITY'S NAME SAYS SO TO THE MODEL
seen = {}


class Fake:
    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        seen["prompt"] = prompt
        return {"text": '{"types": {}}', "input_tokens": 1, "output_tokens": 1,
                "estimated": False}


extract.judge_types(con, 1, ["Utarou Porak"], model="m", provider=Fake(),
                    res=res, text="Utarou Porak rode north.")
assert "contains the character “Utarou”" in seen["prompt"], seen["prompt"]
print("the type check is told when a name contains one already on record OK")

# ------------- SELF-SUFFICIENCY IS MAX'S GOAL; THE DIALS ARE EVERY OTHER'S
# His ruling, 2026-08-31: *"self sufficiency is the goal for the max profile
# specifically, different profiles will have different needs, hence the knobs
# and dials and matrix"*. The mechanical gate added above routes a lowercase
# lore subject to `judge_entities` - and that check is a DIAL. Left as it was
# written, `entity_check: off` meant the held candidate was never processed at
# all, so on Quick, Wide Pass and Careful Draft the entity AND ITS FACT
# vanished with no record. A dial may buy a check; it may not silently delete
# what the check was going to rule on.
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "extract.py").read_text(encoding="utf-8")

# EVERY CALLER, ONE RULE. `judge_entities` returns None for "the check did
# not happen", which is not the same answer as an empty set, and every caller
# admits unchecked on it.
#
# THIS USED TO COUNT STRINGS — one `if keep is None:`, one `if kept is None:`,
# one `if keep_late is None:` — AND THAT PASSED WHILE `book_sweep` HAD NO
# CHECK AT ALL. It assigned to `keep` and never tested it, so the count of one
# was satisfied by a different caller. Found 2026-09-03 by running the
# pipeline end to end: one refused call raised a TypeError that `scan.finish`
# swallowed as "Book pass did not run", costing the whole pass.
#
# So it walks the callers now. A new one that forgets the rule fails here
# rather than at the next end-to-end run.
_chunks = src.split("judge_entities(")[1:]
# The DEFINITION is the chunk whose first line is the signature; every other
# is a call site.
_calls = [c for c in _chunks if "doubts: dict" not in c[:120]]
assert len(_calls) >= 3, f"expected three call sites, found {len(_calls)}"
for _i, _chunk in enumerate(_calls, start=1):
    assert " is None:" in _chunk[:900], (
        f"call site {_i} of judge_entities does not handle None — an "
        "unavailable check is an ABSENT check, not an empty answer")
# A WINDOW, NOT A CLIFF. 3000 characters stopped covering the function the
# moment its docstring grew to explain why it now reads the chapter.
assert "return None" in src.split("def judge_entities")[1][:5000], \
    "an unavailable check must be distinguishable from a check that said no"
print("an unavailable entity check admits unchecked, as a profile without one "
      "would OK")

# THE LOG LINE AND THE CODE AGREE. It used to say "the mechanical verdicts
# stand" while returning an empty set, which drops every candidate.
_fail = src.split("def judge_entities")[1][:5000]
# The old wording survives only inside the comment explaining why it
# was wrong; what the run LOG says must be the new one.
assert 'say(f"    entity check unavailable' in _fail
assert "admitting unchecked" in _fail
_line = _fail.split("entity check unavailable")[1][:200]
assert "admitting unchecked" in _line and "verdicts stand" not in _line
print("and it says what it actually does OK")

print("all record-audit tests passed")
