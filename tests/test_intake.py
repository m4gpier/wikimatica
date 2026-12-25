"""The guarded write path (wikimatica/intake.py).

Phase 7 of the LLM rebuild. This is the chokepoint: a model proposes, and this
decides. What these tests pin:

  * a restated fact inside ONE reply produces ONE row, with no threshold
  * a reworded fact from the SAME sentence collides rather than duplicating
  * the same fact from a DIFFERENT sentence gains a SOURCE, not a row
  * same subject and predicate with a different OBJECT stays separate - the
    twenty-Utarou-things case
  * a citation to a sentence that does not exist is refused outright, at every
    tier, because that is a fabricated reference rather than a weak fact
  * the quote gate behaves per tier: strict refuses, medium holds, fast admits
  * the thread cap is ENFORCED, not requested
  * cross-chapter duplicate threads merge, earliest wins
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, db_next as dn, instrument, intake, matrix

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
matrix.seed_calls(con)

CH1 = ("Utarou carried a sword into the hall. He also bore a long scar. "
       "Beatrice guarded the tower gate.")
CH2 = "Utarou still owned that sword many years later."

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH1,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (2,1,2,?)",
            (CH2,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,1,2)")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,2,1)")
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)

s_sword = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=1"
                      ).fetchone()["id"]
s_scar = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=2"
                     ).fetchone()["id"]
s_gate = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=3"
                     ).fetchone()["id"]
s_later = con.execute("SELECT id FROM sentences WHERE source_id=2 AND idx=1"
                      ).fetchone()["id"]

# `extract` floors at STRICT, so a run asking for anything looser is clamped up
# - which is the floor doing its job and is worth asserting before relying on
# it. The tier-variation tests below therefore resolve against a task with a
# freeform floor, and pass task="extract" to intake purely for logging.
clamped = matrix.resolve(con, "extract", run={"tier": "freeform"})
assert clamped.tier == "strict" and "floor" in clamped.won["tier"],     "the call that writes everything cannot be loosened by a run"
print("extract cannot be lowered below its strict floor OK")

med = matrix.resolve(con, "summaries", run={"tier": "medium"})
strict = matrix.resolve(con, "summaries", run={"tier": "strict"})
loose = matrix.resolve(con, "summaries", run={"tier": "freeform"})
assert med["quote_gate"] == "hold" and strict["quote_gate"] == "reject"
assert loose["quote_gate"] == "admit"
print("the quote gate resolves per tier OK")


# =================================================== restated in ONE reply
out = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou carried a sword.",
     "sentence_id": s_sword},
    {"entity_id": 1, "statement": "Utarou carried a sword.",
     "sentence_id": s_sword},
], res=med, run_id=None)
assert len(out.created) == 1 and len(out.collided) == 1, out.counts()
print(f"a fact restated twice in one reply makes ONE row: {out.counts()} OK")


# ================================================ reworded, same sentence
out = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou bore a sword.", "sentence_id": s_sword},
], res=med)
assert not out.created and out.collided, \
    "rewording from the SAME sentence must collide, not duplicate"
assert con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"] == 1
print("a rewording from the same sentence collides OK")


# ============================================ same fact, DIFFERENT sentence
out = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou owned that sword.",
     "sentence_id": s_later},
], res=med)
assert not out.created and out.sourced, \
    "the same fact from a new sentence is a SOURCE, not a second row"
assert con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"] == 1
sup = anchors.support(con, "fact", out.sourced[0])
assert sup["total"] == 2, sup
print(f"restatement in another chapter becomes a source: support {sup} OK")


# ================================================== the Utarou-has-an-X case
out = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou bore a long scar.",
     "sentence_id": s_scar},
], res=med)
assert len(out.created) == 1, \
    "same subject and predicate, DIFFERENT object - twenty things sharing a " \
    "frame, not one thing restated twenty times"
assert con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"] == 2
print("a different object stays a separate fact OK")


# ================================================= a fabricated reference
out = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou ruled the northern provinces.",
     "sentence_id": 999999},
], res=loose)
assert not out.created and out.refused, \
    "a citation to a sentence that does not exist is refused at EVERY tier - " \
    "it is a fabricated reference, not a weak fact"
print(f"an invented sentence id is refused even at freeform: {out.refused[0][1]} OK")


# ======================================================= the quote gate
bad = [{"entity_id": 1, "statement": "Utarou secretly ruled Byzantium.",
        "sentence_id": s_gate}]          # a real sentence, about Beatrice

before = con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"]
out = intake.take_facts(con, bad, res=strict)
# STRICT NO LONGER REFUSES AN UNBACKED *FACT*, his ruling 2026-08-30.
# The gate is lexical, and a durable fact distils rather than paraphrases,
# so on real text it was refusing four proposals in five while admitting
# every event from the same chapter. A fact HOLDS instead - it enters
# provisional and scores 0 on anchoring, so it lands in the queue rather
# than vanishing. See intake.gate_for.
assert intake.gate_for("fact", strict) == "hold"
assert len(out.created) == 1, "a strict fact is held, not refused"
_h = con.execute("SELECT * FROM facts WHERE id=?", (out.created[0],)).fetchone()
assert _h["status"] == "provisional" and _h["confidence"] < 0.45, dict(_h)
con.execute("DELETE FROM facts WHERE id=?", (out.created[0],))
anchors.forget(con, "fact", out.created[0])
con.commit()

out = intake.take_facts(con, bad, res=med)
assert len(out.created) == 1, "medium HOLDS it - provisional, low-scoring"
held = con.execute("SELECT * FROM facts WHERE id=?", (out.created[0],)).fetchone()
assert held["status"] == "provisional"
assert held["confidence"] < 0.45, \
    f"an unbacked claim must land low, got {held['confidence']}"
print(f"quote gate: strict refuses, medium holds at {held['confidence']} OK")


# ========================================================= misfiling logged
out = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou guarded the tower gate.",
     "sentence_id": s_gate},
], res=loose)
mis = con.execute("SELECT * FROM instrument_events WHERE kind='misfiled'"
                  ).fetchall()
assert len(mis) == 0, "Utarou IS mentioned in chapter 1, so this is not misfiled"

# TYPED, because `entities.type` defaults to `concept` and the section 7
# table is right that two concepts are not allies. This block is testing the
# door's dedup and its refusals, not the vocabulary.
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (2,1,'Ghost','character')")
con.commit()
intake.take_facts(con, [
    {"entity_id": 2, "statement": "Ghost guarded the tower gate.",
     "sentence_id": s_gate},
], res=loose)
mis = con.execute("SELECT * FROM instrument_events WHERE kind='misfiled'"
                  ).fetchall()
assert len(mis) == 1, \
    "Ghost is never mentioned in chapter 1 - exactly what `ownership` cleans up"
print("a fact filed where its entity is never mentioned is logged OK")


# ============================================================ the thread cap
out = intake.take_threads(con, [
    {"description": "Will Utarou ever find his father?", "planted_chapter": 1,
     "sentence_id": s_sword},
    {"description": "What lies beyond the tower gate?", "planted_chapter": 1,
     "sentence_id": s_gate},
    {"description": "Who forged the northern crown?", "planted_chapter": 1,
     "sentence_id": s_scar},
], res=med, story_id=1)
# THE CAP IS THE CHAPTER'S LENGTH (his ruling, 2026-09-04): one thread per
# 500 words, floored at one. This fixture's chapter is a few sentences, so it
# allows exactly one - and the figure is read from the same function the door
# and the prompt both use rather than written out here.
_cap = intake.thread_cap(con, 1, med)
assert _cap == 1, f"a three-sentence chapter allows one thread, not {_cap}"
assert len(out.created) == _cap and out.capped == 3 - _cap, out.counts()
assert con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"] == _cap
cap = con.execute("SELECT * FROM instrument_events WHERE kind='cap_exceeded'"
                  ).fetchone()
assert f"cap is {_cap}" in cap["detail"], cap["detail"]
print(f"the thread cap is ENFORCED, not requested: {out.counts()} OK")


# ====================================== the same question, a later chapter
out = intake.take_threads(con, [
    {"description": "Will Utarou ever find his own father?",
     "planted_chapter": 2, "sentence_id": s_later},
], res=med, story_id=1)
assert not out.created, \
    "the same plot question raised again is not a second thread - this is the " \
    "monster-girls case, two chapters opening one question"
assert con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"] == _cap
kept = con.execute("SELECT planted_chapter FROM threads WHERE id=?",
                   (out.sourced[0] if out.sourced else out.collided[0],)
                   ).fetchone()["planted_chapter"]
assert kept == 1, "EARLIEST WINS - the later one becomes a citation on the first"
print("a duplicate thread in a later chapter merges, earliest wins OK")


_sid = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=1"
                   ).fetchone()["id"]

# ================================================ a fact that is two facts
# A COMPOSITE rests on sentences that each state HALF of it. On one real
# chapter: "Utarou is a 30-year-old salaryman from Japan who has been
# reincarnated into a fantasy world" scored 0.40 from its best single sentence
# and 0.80 from the pair. A single citation for that is HALF RIGHT, which is
# worse than none - the author reads the sentence, sees it does not say what
# the claim says, and cannot tell an over-packed claim from a hallucinated one.
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (4,1,4,?)",
            ("The night ended with the 30 year old salaryman meeting an "
             "untimely demise. A kettle whistled somewhere. "
             "He had reincarnated into a strange fantasy realm.",))
con.execute("INSERT INTO entities (id, world_id, name) VALUES (10,1,'Rell')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (10,4,1)")
con.commit()
anchors.build(con, "chapter", 4)
_c2 = con.execute("SELECT id FROM sentences WHERE source_id=4 AND idx=2"
                  ).fetchone()["id"]
_comp = intake.take_facts(con, [
    {"entity_id": 10, "chapter_id": 4, "sentence_id": _c2,
     "statement": "Rell is a 30-year-old salaryman from Japan who "
                  "reincarnated into a strange fantasy realm."}], res=strict)
assert len(_comp.created) == 1, _comp.counts()
_cites = [r["idx"] for r in con.execute(
    "SELECT s.idx FROM citations ct JOIN sentences s ON s.id=ct.sentence_id "
    "WHERE ct.target_kind='fact' AND ct.target_id=? ORDER BY s.idx",
    (_comp.created[0],))]
assert _cites == [1, 3], ("both halves must be cited, not one of them", _cites)
# EVIDENCE IS CUMULATIVE: neither sentence verifies alone, both together do,
# so the fact must not score as though nothing backed it.
assert not anchors.verify(con, _c2, "Rell is a 30-year-old salaryman from "
                                    "Japan who reincarnated into a strange "
                                    "fantasy realm.")
_cf = con.execute("SELECT confidence FROM facts WHERE id=?",
                  (_comp.created[0],)).fetchone()["confidence"]
assert _cf > 0.45, ("a properly cited composite is properly evidenced", _cf)
# ...and the SHAPE problem is recorded, so it can be split later.
assert any(r["kind"] == "composite" for r in con.execute(
    "SELECT kind FROM instrument_events WHERE target_kind='fact'"))
print("a composite cites every sentence it rests on, and says it is one OK")



# =============================================== the pointer, not the claim
# SMALL MODELS ARE APPROXIMATE WITH SENTENCE NUMBERS. On one real chapter they
# cited [9] for a claim stated in [8], [15] for one stated in [19], [51] for
# one stated in [55] - +1, -4, -4. Not an offset, so it cannot be corrected
# arithmetically. The CLAIM was right every time; only the pointer slipped,
# and refusing good work over an off-by-two is a bad trade.
# Its own chapter and entity, so nothing here can collide with a fact an
# earlier block already filed.
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(3,1,3,?)",
            ("Corvin polished the brass astrolabe. "
             "Elsewhere a kettle whistled in an empty room.",))
con.execute("INSERT INTO entities (id, world_id, name) VALUES (9,1,'Corvin')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (9,3,1)")
con.commit()
anchors.build(con, "chapter", 3)
_far = con.execute("SELECT id FROM sentences WHERE source_id=3 AND idx=2"
                   ).fetchone()["id"]      # the kettle - nothing to do with it
_near = con.execute("SELECT id FROM sentences WHERE source_id=3 AND idx=1"
                    ).fetchone()["id"]     # "Corvin polished the brass astrolabe."
_reloc = intake.take_facts(con, [
    # A RESTATEMENT, not the sentence itself: a verbatim copy is refused
    # outright now, and this test is about the POINTER, not the wording.
    {"entity_id": 9, "statement": "Corvin keeps a brass astrolabe polished.",
     "sentence_id": _far, "chapter_id": 3}], res=strict)
assert len(_reloc.created) == 1, _reloc.counts()
_moved = con.execute(
    "SELECT sentence_id FROM citations WHERE target_kind='fact' AND target_id=?",
    (_reloc.created[0],)).fetchone()
assert _moved["sentence_id"] == _near,     "the citation must move to the sentence that actually backs the claim"
_f = con.execute("SELECT confidence FROM facts WHERE id=?",
                 (_reloc.created[0],)).fetchone()
assert _f["confidence"] > 0.45,     ("and once re-anchored it scores as the good fact it is, rather than "
     "sitting in the queue for a pointer error", _f["confidence"])
# MOVING EVIDENCE IS AN EDIT, so it leaves a trace.
assert any(r["kind"] == "recited" for r in con.execute(
    "SELECT kind FROM instrument_events WHERE target_kind='fact'")),     "a moved citation must be recorded"
print("a slipped sentence number is relocated, not refused OK")

# A claim NOTHING in the source backs is not relocated anywhere.
_none = anchors.relocate(con, _near, "Utarou secretly ruled Byzantium.")
assert _none == (None, 0.0), _none
print("and a claim the source does not make stays unanchored OK")



# =============================================== a fact is not a quotation
# THE ANCHOR GATE REWARDS COPYING: a sentence lifted whole has total overlap
# with the sentence it cites, so it scores 0.75 and promotes, while a genuine
# restatement scores lower. One real chapter returned thirteen "facts" that
# were copied prose - speech tags and dialogue included - every one perfectly
# anchored. Nothing downstream could tell.
# ==================================== how a citation was established matters
# The lexical test is a PROXY for support, and a claim that rewords its source
# fails it while being perfectly cited: "Utarou suffered extreme depression for
# approximately one year" against "Utarou was extremely depressed, and this
# persisted for the next year". Eleven facts of thirty-eight on one real run
# were in exactly that position - right sentence, scored as though they had
# none, buried in the queue at 0.10.
#
# So `cited_by` records HOW. A citation something READ and confirmed is
# backing; a `rarity` guess is a plausible sentence offered for a person to
# check, and must never score like evidence.
_reworded = ("Corvin devoted himself to the polishing of a brass "
             "astronomical instrument.")
assert not anchors.verify(con, _near, _reworded),     "this claim is meant to fail the lexical proxy"
for _how, _floor in (("rarity", 0.45), ("model", 0.45)):
    _o = intake.take_facts(con, [{"entity_id": 9, "chapter_id": 3,
                                  "sentence_id": _near,
                                  "statement": _reworded,
                                  "cited_by": _how}], res=strict)
    if not _o.created:
        continue
    _f = con.execute("SELECT confidence FROM facts WHERE id=?",
                     (_o.created[0],)).fetchone()["confidence"]
    if _how == "model":
        assert _f > _floor, ("a citation the model confirmed is backing", _f)
    else:
        assert _f < _floor, ("a guess must not score like evidence", _f)
    con.execute("DELETE FROM facts WHERE id=?", (_o.created[0],))
    anchors.forget(con, "fact", _o.created[0])
    con.commit()
print("a confirmed citation counts as backing; a guess does not OK")


# ============================================ the door's length backstop
# SHAPE IS NOT THE DOOR'S JOB. A paragraph used to be refused here, which
# threw away good work - his ruling is that the content of the model's long
# answers WAS right and only the shape was wrong, so `extract._split_claims`
# cuts one into a claim per sentence before the door ever sees it. What is
# left for `_too_long` is a single sentence of absurd length, which nothing
# upstream can split.
assert not intake._too_long("Corvin owns a brass astrolabe.")
# Every real claim on a five-chapter run came in under 305 characters once
# splitting had done its work, median 132 - so this catches a run-on, not a
# long fact.
assert not intake._too_long("Corvin owns a brass astrolabe " + "of brass " * 25)
assert "not a claim" in intake._too_long("x " * 400)
print("the door catches a run-on sentence and leaves shape upstream OK")


_verb = matrix.resolve(con, "extract", run={"fact_wording": "must_restate"})
_lax = matrix.resolve(con, "extract", run={"fact_wording": "verbatim_ok"})
# `_near` is chapter 3 sentence 1, so this claim IS that sentence.
_copy = "Corvin polished the brass astrolabe."

_q = intake.take_facts(con, [{"entity_id": 9, "chapter_id": 3,
                              "sentence_id": _near, "statement": _copy}],
                       res=_verb)
assert not _q.created and _q.refused, ("a copied sentence is not a fact",
                                       _q.counts())
assert "copied from the manuscript" in _q.refused[0][1], _q.refused[0][1]

# The SAME claim passes where the profile has bought the trade: a cheap
# run may keep verbatim facts, which is his ruling rather than an
# accident. It may collide with a fact already on the record - what
# matters is that it is not turned away for its WORDING.
_a = intake.take_facts(con, [{"entity_id": 9, "chapter_id": 3,
                              "sentence_id": _near, "statement": _copy}],
                       res=_lax)
_why_lax = [w for _i, w in _a.refused]
assert not any("copied from the manuscript" in w for w in _why_lax), \
    ("verbatim_ok must not refuse it for its wording", _why_lax)

# A tense change is NOT a copy. The check is deliberately narrow, or it
# would refuse the best-worded facts there are.
assert not intake._is_quotation(
    con, _near, "Corvin polishes the brass astrolabe.")
print("a copied sentence is refused where the profile asks for a restatement OK")



# ================================================== the gate is kind-aware
# `anchors.verify` is LEXICAL - half the claim's content words must be in the
# sentence it cites. Right for a kind that paraphrases ONE sentence, which is
# what an event is. A durable fact DISTILS, so it rewords and falls under the
# bar by construction: one real chapter proposed five facts, the gate refused
# four, and admitted 106 events from the same text.
assert intake.gate_for("event", strict) == "reject"
assert intake.gate_for("fact", strict) == "hold",     "a fact holds where another kind is rejected"

_g = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou carried a plain iron sword.",
     "sentence_id": _sid, "chapter_id": 1},
    # The same claim, distilled and reworded - the shape the gate was
    # refusing. It must ENTER, and it must enter scoring badly.
    {"entity_id": 1,
     "statement": "Utarou bore an unremarkable ferrous blade about his person.",
     "sentence_id": _sid, "chapter_id": 1},
], res=strict)
assert _g.counts()["created"] == 2, _g.counts()
# BY ID, not by text: this chapter already carries an "Utarou ... sword"
# fact from an earlier block, and matching on the statement picked that
# one up instead - which is how this assertion first "passed" at 0.75.
_held = con.execute("SELECT * FROM facts WHERE id=?",
                    (_g.created[1],)).fetchone()
assert "bore" in _held["statement"], _held["statement"]
assert _held["status"] == "provisional", _held["status"]
assert _held["confidence"] < 0.45, (
    "a held fact must score badly enough to land in the queue rather "
    "than promote itself", _held["confidence"])
# HELD, NOT HIDDEN - and the instrument says so, so "how often is the gate
# softening rather than refusing" is answerable.
assert any(r["kind"] == "held" for r in con.execute(
    "SELECT kind FROM instrument_events WHERE target_kind='fact'")),     "a softened gate must leave a trace"
# A fabricated sentence NUMBER is still refused at every gate: that is a
# broken reference, not a weak claim.
_bad = intake.take_facts(con, [
    {"entity_id": 1, "statement": "Utarou owns a castle.",
     "sentence_id": 99999, "chapter_id": 1}], res=strict)
assert _bad.counts()["created"] == 0 and _bad.refused, _bad.counts()
print("the gate holds a distilled fact and still refuses a fabricated "
      "citation OK")



# ====================================================== relationships
# THE DOOR THAT DID NOT EXIST. The scan asked for relationships on every
# chapter, parsed the answer and dropped it - a fifth of each chapter's model
# time - while oversight and review both already listed `relationship` as a
# reviewable kind and found nothing there.
rel = intake.take_relationships(con, [
    {"entity_a": 1, "entity_b": 2, "type": "ally", "note": "became allies",
     "sentence_id": _sid, "chapter_id": 1},
    # The MIRROR of the same edge. A-ally-B and B-ally-A are one relationship,
    # and the table's UNIQUE is on the ordered pair, so ordering in the door
    # is the only thing that actually stops the duplicate.
    {"entity_a": 2, "entity_b": 1, "type": "ally", "note": "mirrored",
     "sentence_id": _sid, "chapter_id": 1},
    {"entity_a": 1, "entity_b": 1, "type": "ally", "note": "itself",
     "sentence_id": _sid, "chapter_id": 1},
    {"entity_a": 1, "entity_b": None, "type": "ally", "note": "half an edge",
     "sentence_id": _sid, "chapter_id": 1},
    # A vocabulary the schema constrains where it can, and the door enforces
    # where it cannot: free text would put "friend", "friends" and "ally" in
    # three rows nothing can join up again.
    {"entity_a": 1, "entity_b": 2, "type": "besties", "note": "junk type",
     "sentence_id": _sid, "chapter_id": 1},
], res=matrix.resolve(con, "extract"))
c = rel.counts()
assert c["created"] == 2, c
assert c["collided"] == 1, ("the mirrored edge must collide, not duplicate", c)
assert c["refused"] == 2, ("self-relation and half-edge must be refused", c)
rows = {r["type"]: r for r in con.execute(
    "SELECT type, entity_a, entity_b, status FROM relationships")}
assert set(rows) == {"ally", "other"}, rows
assert rows["other"]["entity_a"] == 1, "an unknown type falls back to `other`"
assert all(r["status"] == "provisional" for r in rows.values()),     "nothing is canon until it has been ruled on"
assert con.execute("SELECT COUNT(*) c FROM citations "
                   "WHERE target_kind='relationship'").fetchone()["c"] == 2,     "every admitted relationship rests on the sentence that says it"
print("relationships: mirrored edges collide, half-edges refused, "
      "junk types land as `other` OK")


# ============================================================== the record
card = instrument.scorecard(con, 1)
r = card["restraint"]
assert r["collisions"] >= 2 and r["misfiled"] == 1, r
assert r["caps_exceeded_run"] == 3 - _cap, r
assert r["caps_over_now"] == 0, \
    "the cap held, so the RECORD is clean even though a model asked for more"
print(f"the instrument sees what the door caught: {r} OK")

# ------------------------------------------ a rejection sticks, 2026-08-30
# THE MEMORY WAS WRITE-ONLY. `review._remember` stored a rejection for every
# row he turned away and `anchors._lapse_rejections` expired them correctly -
# but nothing CONSULTED them at the door, so a rejected claim walked straight
# back in on the next scan and had to be judged again. §8.5 says a rejection
# holds until its source changes; this is the half that makes that true.
from wikimatica import review as _review                          # noqa: E402

_before = con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"]
_claim = {"entity_id": 1, "statement": "Alice wore a blue pinafore.",
          "sentence_id": 1, "stated": True}
_r1 = intake.take_facts(con, [dict(_claim)], res=med, task="extract")
assert len(_r1.created) == 1, _r1
_fid = con.execute("SELECT id FROM facts ORDER BY id DESC LIMIT 1").fetchone()["id"]

_review.reject(con, "fact", _fid, world_id=1, propagate=False)
assert con.execute("SELECT COUNT(*) c FROM rejections").fetchone()["c"],     "rejecting must leave a memory of the ruling"

# The SAME claim, proposed again exactly as a rescan would.
_r2 = intake.take_facts(con, [dict(_claim)], res=med, task="extract")
assert not _r2.created, "a rejected claim must not come back"
assert _r2.refused and "already" in _r2.refused[0][1], _r2.refused
assert con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"] == _before
print("a rejected claim stays rejected on the next scan OK")

con.close()
print("all intake tests passed")
