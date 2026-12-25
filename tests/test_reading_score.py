"""P4b, plan 6.2 and 6.3: the reading basis, and clashes read off the record.

WHY THE WORDS STOP BEING THE MEASURE ON EVERYTHING. On his own 48-chapter run
nearly every fact was RIGHT and the lexical score was measuring retrieval
instead of truth — a claim that rewords its source scored as though it had no
source at all. Everything is the profile that pays to have every citation
READ, so on that profile the reading is the better evidence and the overlap is
only how the shortlist got chosen.

Section 6.2 is MY RECOMMENDATION and the plan says so, in as many words: "He
left question 8 to me. The recommendation, his to overturn." The alternative
is in the plan beside it — no score at all on Everything, only the three facts
stated plainly.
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

from wikimatica import (anchors, confidence, continuity, intake,  # noqa: E402
                        matrix, profiles)

con = db.connect()
matrix.seed_calls(con)
CH = ('Henrek is a knight of Dryholm. '
      'Henrek was twenty years old at the siege. '
      '"The tower holds gold," May told the room. '
      'Henrek is a peasant. '
      'Henrek was twenty five years old by the coronation.')
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (1,1,1,?)", (CH,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (2,1,2,'Henrek rode to the coronation.')")
for eid, nm in ((1, "Henrek"), (2, "May")):
    con.execute("INSERT INTO entities (id, world_id, name, type) "
                "VALUES (?,1,?,'character')", (eid, nm))
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)
IDX = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1 AND idx > 0")}


def a_fact(statement, idx, **cols):
    cur = con.execute(
        "INSERT INTO facts (entity_id, statement, status, origin, "
        "confidence_regime, voice, speaker_id, pred, obj) "
        "VALUES (?,?,'provisional','ai','model',?,?,?,?)",
        (cols.get("entity_id", 1), statement, cols.get("voice", "narrator"),
         cols.get("speaker_id"), cols.get("pred", "be"), cols.get("obj", "")))
    fid = cur.lastrowid
    anchors.cite(con, "fact", fid, IDX[idx], cited_by=cols.get("by", "model"),
                 certainty=cols.get("sure"))
    con.commit()
    return fid


# --------------------------------------------------- THE REGIME IS REACHABLE
# It was not, and that is why this had to move. `extract` floors at tier
# strict, so a tier-carried regime is IDENTICAL on every profile and cannot
# express a trade — the same argument that made every other extraction dial
# DIRECT. Everything was the one profile that could not say "the reading is
# the score".
assert "confidence_regime" in profiles.SETTABLE
assert matrix.resolve(con, "extract", model="m",
                      profile="max")["confidence_regime"] == "model"
for key in ("strict", "medium", "fast"):
    assert matrix.resolve(con, "extract", model="m",
                          profile=key)["confidence_regime"] != "model", key
# AND THE GATES DID NOT MOVE WITH IT. A profile still cannot let an unbacked
# claim into the record, which is what that whitelist is actually for.
assert "quote_gate" not in profiles.SETTABLE
assert "repair" not in profiles.SETTABLE
print("Everything can say the reading is the score, and the two gates stayed "
      "where they were OK")


# ------------------------------------------------------- WHAT IT MEASURES
one = a_fact("Henrek is a knight of Dryholm.", 1, sure=0.9)
value, breakdown = confidence.read_score(con, "fact", one)
assert set(breakdown) == {"read", "agreement", "uncontradicted", "voice"}
assert abs(sum(b["contributed"] for b in breakdown.values()) - value) < 1e-6, \
    "the drawer must not disagree with the number it explains"
assert sum(confidence.READ_WEIGHTS.values()) == confidence.CEILING, \
    "0.90 is the machine ceiling and 1.0 stays his, on every basis"
# A HEDGED READING SCORES BELOW A CONFIDENT ONE, which is the whole point of
# asking how sure it was.
hedged = a_fact("Henrek is a knight of the realm.", 1, sure=0.3)
assert confidence.read_score(con, "fact", hedged)[0] < value
# AND A CITATION NOTHING READ IS NOT A READING. A lexical pick chose what the
# model would read; it is not itself evidence that anything read it.
lexical = a_fact("Henrek is a knight, plainly.", 1, by="lexical")
assert confidence.read_signals(con, "fact", lexical)["read"] == 0.0
print("the score is the reading, a hedged reading is worth less, and a "
      "citation nothing read counts nothing OK")


# ------------------------------------------------------- VOICE IS AN INPUT
# 6.1 finally gave the record somewhere to say "this is one man's word", and
# this is what reads it. A character speaking about THEMSELF takes no penalty
# — "I was born in Dryholm" from Henrek is the best evidence about Henrek
# there is. May asserting something about Henrek is the shape a wiki hedges.
own = a_fact("Henrek was at the siege.", 2, voice="spoken", speaker_id=1,
             sure=1.0)
hearsay = a_fact("Henrek was at the gate.", 2, voice="spoken", speaker_id=2,
                 sure=1.0)
assert confidence.read_signals(con, "fact", own)["voice"] == 1.0
assert confidence.read_signals(con, "fact", hearsay)["voice"] < 1.0
assert confidence.read_score(con, "fact", hearsay)[0] < \
    confidence.read_score(con, "fact", own)[0]
# SPEECH WITH NOBODY NAMED TAKES NO PENALTY. `chapter_voices` leaves the
# speaker out rather than guessing, and an ABSENT speaker is not evidence
# that a claim is hearsay — the same distinction an unavailable check makes.
nameless = a_fact("Henrek was at the wall.", 2, voice="spoken", sure=1.0)
assert confidence.read_signals(con, "fact", nameless)["voice"] == 1.0
print("a character's word about somebody else is hedged, their word about "
      "themself is not, and an unnamed speaker is not hearsay OK")


# ---------------------------------------------- THE ROW KEEPS ITS BARGAIN
# EVERYTHING THAT RECOMPUTES A SCORE COMES THROUGH `current`. The sweep
# decides promotion from a recomputed number and the queue shows one; if
# either recomputes on the lexical basis a row that was scored by reading,
# the number on screen is not the number the row carries and the sweep
# promotes against a measurement nobody made.
assert confidence.current(con, "fact", one)[0] == \
    confidence.read_score(con, "fact", one)[0]
con.execute("UPDATE facts SET confidence_regime='python+selfreport' "
            "WHERE id=?", (one,))
con.commit()
assert confidence.current(con, "fact", one)[0] == \
    confidence.score(con, "fact", one)[0]
con.execute("UPDATE facts SET confidence_regime='model' WHERE id=?", (one,))
con.commit()
# A SELF-SCORED ROW KEEPS ITS STORED NUMBER. Nothing local reproduces a
# model's own opinion, so recomputing would swap it for a different
# measurement wearing the same name. `model_self_report` is what tells the
# two `model` rows apart.
confidence.apply(con, "fact", one, regime="model", model_score=0.42)
assert con.execute("SELECT confidence FROM facts WHERE id=?",
                   (one,)).fetchone()["confidence"] == 0.42
assert confidence.current(con, "fact", one)[0] == 0.42
before = confidence.rescore(con, ("fact",))
assert con.execute("SELECT confidence FROM facts WHERE id=?",
                   (one,)).fetchone()["confidence"] == 0.42, \
    "a self-scored row is not silently replaced by a mechanical number"
# A READING-BASIS ROW IS RECOMPUTED LIKE ANY OTHER, and it must be, or a
# citation that drifted or a contradiction raised afterwards would never
# reach the number.
assert before > 0
con.execute("UPDATE facts SET confidence=0.0 WHERE id=?", (hedged,))
con.commit()
confidence.rescore(con, ("fact",))
assert con.execute("SELECT confidence FROM facts WHERE id=?",
                   (hedged,)).fetchone()["confidence"] > 0.0
print("a row is rescored on the basis it was made under, and a self-scored "
      "one is left alone OK")


# ------------------------------------------ A CONTRADICTION REACHES THE SCORE
# THE SIGNAL HAD NEVER FIRED. `continuity.check_run` writes its verdicts as
# `kind='continuity'` and every reader of `uncontradicted` looked for
# `kind='contradiction'`, so a flagged row went on scoring a clean 1.0 for
# "does not fight anything". The detail named neither fact either, so even
# the right kind would have matched nothing.
clash = a_fact("Henrek is a peasant.", 4, sure=1.0, obj="a peasant")
clean = confidence.read_signals(con, "fact", clash)["uncontradicted"]
con.execute(
    "INSERT INTO flags (kind, detail, entity_id, status, world_id) VALUES "
    "('continuity', ?, 1, 'open', 1)",
    (f"[fact:{one} fact:{clash}] Henrek: \"a knight\" vs \"a peasant\"",))
con.commit()
assert clean == 1.0
assert confidence.read_signals(con, "fact", clash)["uncontradicted"] == 0.0
assert confidence.signals(con, "fact", clash)["uncontradicted"] == 0.0, \
    "the lexical basis reads the same flags"
print("a flagged contradiction reaches the score of the fact it is about, on "
      "both bases OK")


# ------------------------------------------------ TIME PASSING IS NOT A CLASH
# HIS PLAN'S RULE, 6.3. "Utarou is 24" in chapter 3 and "Utarou is 25" in
# chapter 40 is the story working; flagging it teaches a writer to ignore the
# flags, which costs more than the flag was worth.
assert continuity.quantity("Henrek was twenty years old") == 20
assert continuity.quantity("he was 17 in 1420") is None, \
    "two numbers is not one number, and guessing which is guessing"
def aged(statement, chapter_id):
    """One age claim, cited from the chapter that states it. The CHAPTER is
    what makes time passing legible — `created_at` says when the scan reached
    a claim, and a rescan writes in an order the story knows nothing about."""
    cur = con.execute(
        "INSERT INTO facts (entity_id, statement, status, origin, "
        "confidence_regime, pred, obj) VALUES (1,?,'canon','ai','model',"
        "'be','years old')", (statement,))
    fid = cur.lastrowid
    sid = con.execute("SELECT id FROM sentences WHERE source_id=? AND idx=1",
                      (chapter_id,)).fetchone()["id"]
    anchors.cite(con, "fact", fid, sid, cited_by="model")
    con.commit()
    return con.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()


young = aged("Henrek was 20 years old at the siege.", 1)
later = aged("Henrek was 25 years old by the coronation.", 2)
assert continuity.time_passing(con, young, later), \
    "a number that RISES with chapter order is the story, not a mistake"
assert not continuity.time_passing(con, later, young), \
    "and it is directional — the same pair the other way round is not"
print("a number rising with the book is time passing and never a "
      "contradiction OK")


# -------------------------------------- THE CLEANEST CLASH SHARES NO WORDS
# "Henrek is a knight" and "Henrek is a peasant" share `henrek` and nothing
# else, so the keyword route at min_overlap=2 never sees them — while the
# structure the record already derived says plainly they are one subject and
# one predicate with different objects.
con.execute("UPDATE facts SET status='canon' WHERE id IN (?,?)",
            (one, clash))
con.execute("UPDATE facts SET created_at=1 WHERE id=?", (one,))
con.execute("UPDATE facts SET created_at=9999 WHERE id=?", (clash,))
con.commit()
found = continuity.structural_pairs(con, 1, since=100)
assert any({p["old_id"], p["new_id"]} == {one, clash} for p in found), \
    ("a knight and a peasant are the same subject and predicate with "
     "different objects", found)
# AND A DIFFERING OBJECT IS A QUESTION, NOT A VERDICT — the pair is put to
# the judge, which is why "Hope has long white hair" and "Hope has pale
# yellow eyes" being that shape too costs nothing.
assert all("contradicts" not in p for p in found)
print("a clash with no words in common is nominated through the structure, "
      "and nominated is not ruled OK")


# ----------------------------------------- ONE SENTENCE, ONE CLAIM SAID TWICE
# NOT THE PLAN'S RULE, and the difference is measured. Plan 6.3 says same
# entity + same sentence + same predicate is ONE claim; on his record that is
# 10 groups holding 22 facts and most of them are genuinely different —
# `Hope has long white hair` and `Hope has pale yellow eyes` are one sentence,
# one predicate and two true facts, as are `Henrek has no noble house` and
# `no lands`. Folding on the predicate alone would destroy them.
assert intake._swallows("a peasant who happened to be good with a sword",
                        "good with a sword")
assert not intake._swallows("long white hair", "pale yellow eyes")
assert not intake._swallows("no noble house", "no lands")
# PUNCTUATION MUST NOT DECIDE IT. The shorter claim ends in a full stop and
# the longer one carries on, so comparing the raw text failed every real case
# on one character.
assert intake._swallows("Henrek is good with a sword and a bow.",
                        "Henrek is good with a sword")
# THREE WORDS MINIMUM, because a two-word fragment lands inside half the
# sentences in a book.
assert not intake._swallows("through the burning gate", "the gate")
# And a contiguous run, not a bag of words: the same words in another order
# are another claim.
assert not intake._swallows("a sword owns Henrek", "Henrek owns a sword")
print("a claim wholly inside another from the same sentence folds; two true "
      "claims sharing a predicate do not OK")


# ------------------------------------------ A CLAIM THE BOOK KEEPS RETURNING TO
# CHAPTERS, not sentences: three sentences of one paragraph are one telling,
# and three chapters are the book coming back to the same ground.
assert anchors.STABLE_CHAPTERS == 3
assert not anchors.stable(con, "fact", one)
for ch in (2, 3, 4):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
                "(?,1,?,'Henrek is a knight of Dryholm still.')",
                (ch + 10, ch + 10))
    anchors.build(con, "chapter", ch + 10)
    sid = con.execute("SELECT id FROM sentences WHERE source_id=? AND idx=1",
                      (ch + 10,)).fetchone()["id"]
    anchors.cite(con, "fact", one, sid, cited_by="model")
con.commit()
assert anchors.stable(con, "fact", one)
assert anchors.stable_ids(con, "fact", [one, clash]) == {one}, \
    "and the batched form must agree with the single one"
print("a fact backed from three chapters is stable, and the batch agrees "
      "with the single OK")

con.close()
print("all reading-score and contradiction tests passed")
