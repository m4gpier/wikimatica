"""Closing a thread: the question nothing in the rebuild ever asked.

Found 2026-08-31, on his own reading of the log: 15 threads, every one `open`,
zero proposals. Three separate faults, and the first is decisive.

  1. `threadcheck.PROMPT` asks `real`, `sharper` and `duplicate_of`. There is
     no "has the story answered this" anywhere in it, so nothing could ever
     propose a close.
  2. It could not have answered it if asked. `build_prompt` shows a thread the
     sentences it was DRAWN from - all earlier than any payoff.
  3. The three actions it does propose were no-ops on approval:
     `authority.resolve` had a branch for `thread` + `update` only, so
     accepting `invalid`, `merge` or `sharpen` changed nothing and then marked
     the proposal accepted. `update` - the one that closes a thread - worked
     perfectly and was proposed by nobody.

His ruling: BOTH mechanisms, dialled by `thread_close`, and `both` on
Everything. Either way it PROPOSES: a wrong close says a plot point finished
when it did not, and unlike a wrong fact nothing downstream would question it.
"""
import json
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

from wikimatica import (anchors, authority, extract, matrix,  # noqa: E402
                        profiles, threadcheck)

con = dn.connect()
matrix.seed_calls(con)
CH = {
    1: ("Beatrice found a sealed letter under the gate. She could not read "
        "the seal. Nobody knew who had left it there."),
    2: "The captain drilled the guard at dawn. Rain fell on the courtyard.",
    3: ("Beatrice broke the seal at last. The letter was from her brother, "
        "alive after all."),
}
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
for i, text in CH.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
                "VALUES (?,1,?,?)", (i, i, text))
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(1,1,'Who left the sealed letter under the gate?',1,'open',"
            "'provisional')")
con.commit()
for i in CH:
    anchors.build(con, "chapter", i)


class Fake:
    """Answers the payoff question, and remembers what it was asked."""

    supports_schema = True

    def __init__(self, answered=True, by=1):
        self.prompt = None
        self.reply = {"answered": answered, "by": by,
                      "answer": "Beatrice's brother left the letter.",
                      "why": "the letter is opened"}

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        # THE SECOND READING (`payoff_verify`, on for Everything since
        # 2026-09-04) is a different question and gets its own answer; the
        # refusal path is pinned in `test_thread_shape`.
        if "Read ONLY the line" in prompt:
            return {"text": json.dumps({"stated": True, "answers": True}),
                    "input_tokens": 1, "output_tokens": 1, "estimated": False}
        self.prompt = prompt
        return {"text": json.dumps(self.reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


# ------------------------------- PYTHON FINDS THE LATER TEXT, FOR FREE
cands = threadcheck.payoff_candidates(con, 1)
assert cands, "the sieve threw away the chapter that answers the question"
assert any(c["ordinal"] == 3 for c in cands), [c["ordinal"] for c in cands]
# THE CUT MOVED FROM THE CHAPTER TO THE SENTENCE, 2026-09-04. His
# report: "many of the questions could've been answered within the same
# chapter as well" - and the planting chapter was being excluded whole,
# which threw away a median of 88 sentences of evidence per thread.
# What must never appear is a line from BEFORE the question, and that
# is what this checks now.
planted = threadcheck._planted_at(con, 1, 1)
for c in cands:
    if c["ordinal"] == 1 and c["kind"] == "sentence":
        idx = con.execute("SELECT idx FROM sentences WHERE id=?",
                          (c["sentence_id"],)).fetchone()["idx"]
        assert idx > planted, \
            "a payoff is LATER than the question; an earlier line cannot settle it"
# THE FLOOR IS LOW ON PURPOSE. A payoff rewords: this thread and the sentence
# that answers it share one content word out of five. Set the sieve high and
# it discards the answer before anything can read it.
assert threadcheck.PAYOFF_CHAPTER_FLOOR <= 0.2, \
    threadcheck.PAYOFF_CHAPTER_FLOOR
print(f"the later text is found mechanically: chapters "
      f"{sorted({c['ordinal'] for c in cands})} OK")


# ------------------------------------------- ONE SMALL QUESTION, THEN A CARD
# BALANCED, not Everything: this block is about the QUEUE path, and
# Everything now rules on thread marks itself (see the auto block below).
f = Fake()
got = threadcheck.check_payoff(con, [1], world_id=1, model="m", provider=f,
                               profile="medium")
# `reached` counts threads asked about on the later EVENTS alone, because
# nothing shared their wording - 0 here, where the mechanical shortlist found
# chapter 3 by itself.
assert got == {"asked": 1, "proposed": 1, "applied": 0,
               "deferred": 0, "reached": 0, "refused": 0, "before": 0}, got
# THE READER FRAMING (his ruling, 2026-09-04): *"I want this to act like a
# reader asking any questions they might have, and when they get
# answered."* The old bar - "a line that merely mentions the same people
# or place answers nothing" - is a whodunit's, and refused 61 of 62 of
# his questions about what happens to somebody.
assert "READER who asked it" in f.prompt
assert "would still be waiting to find out" in f.prompt
assert "Who left the sealed letter" in f.prompt
assert "(chapter 3)" in f.prompt, f.prompt
p = con.execute("SELECT * FROM proposals WHERE target_kind='thread'").fetchone()
assert p["action"] == "update", dict(p)
_payload = json.loads(p["proposed"])
assert _payload["thread_state"] == "paid_off"
assert _payload["resolved_chapter"] == 3
# AND THE LINE TRAVELS WITH IT (plan 8). The chapter alone was all that was
# ever recorded, so a closed thread said "paid off in chapter 31" and nothing
# could say WHICH SENTENCE paid it — the one line the whole pass exists to
# find, thrown away at the last step. `authority.resolve` turns this into a
# citation with role `payoff`, which is what the card reads to show the
# plant and the payoff side by side.
assert _payload["payoff_sentence"], _payload
assert con.execute("SELECT source_id FROM sentences WHERE id=?",
                   (_payload["payoff_sentence"],)).fetchone()["source_id"] == 3
# NOTHING MOVED YET. The pass proposes; a person rules.
row = con.execute("SELECT thread_state FROM threads WHERE id=1").fetchone()
assert row["thread_state"] == "open", dict(row)
print("the payoff question is asked of the later sentences and lands as a "
      "card, not a write OK")

assert authority.resolve(con, p["id"], "accept") == "Proposal accepted."
row = con.execute("SELECT thread_state, resolved_chapter FROM threads "
                  "WHERE id=1").fetchone()
assert (row["thread_state"], row["resolved_chapter"]) == ("paid_off", 3), \
    dict(row)
print("and accepting it closes the thread at the chapter that answered it OK")


# ------------------------------------- A WANDERING ANSWER IS REFUSED
con.execute("UPDATE threads SET thread_state='open', resolved_chapter=NULL "
            "WHERE id=1")
con.execute("DELETE FROM proposals")
con.commit()
got = threadcheck.check_payoff(con, [1], world_id=1, model="m",
                               provider=Fake(by=99), profile="medium")
assert got["proposed"] == 0, "a sentence number it was never shown is refused"
got = threadcheck.check_payoff(con, [1], world_id=1, model="m",
                               provider=Fake(answered=False), profile="medium")
assert got["proposed"] == 0, "still open means still open"
assert not con.execute("SELECT 1 FROM proposals").fetchone()
print("an answer outside the list it was shown, and a plain no, both propose "
      "nothing OK")


# --------------------------------- THE PER-CHAPTER HALF, AND ITS DIAL
_off = matrix.resolve(con, "extract", model="m", run={"thread_close": "off"})
_on = matrix.resolve(con, "extract", model="m", run={"thread_close": "both"})
p_off, s_off = extract.build_prompt(con, "chapter", 2, 1, ("threads",),
                                    res=_off)
p_on, s_on = extract.build_prompt(con, "chapter", 2, 1, ("threads",), res=_on)
# THE OPENING CALL IS ONE JOB, on every profile (his ruling, 2026-09-04): its
# list of open questions carries no ids and exists only to prevent a
# duplicate, and it asks for no `resolved`. The close is its own call.
for p, s in ((p_off, s_off), (p_on, s_on)):
    assert "Who left the sealed letter" in p, "the list still prevents duplicates"
    assert "[1] Who left" not in p, "ids belong to the close call now"
    assert "resolved" not in s["properties"]
    assert "resolved" not in p
# THE DEDICATED CALL is shown only the open questions the chapter TOUCHES.
# Chapter 2 is about the guard drilling in the rain: nothing to ask, no call.
_p, _s, _c = extract.close_prompt(con, 2, world_id=1, story_id=1, res=_on)
assert not _c and not _p, "a chapter that touches no open question is free"
assert extract.close_threads_chapter(con, 2, world_id=1, story_id=1,
                                     res=_on, ids={}) == (0, 0)
# Chapter 3 opens the letter: the question is listed WITH its id, below the
# chapter, and the schema asks for objects.
_p, _s, _c = extract.close_prompt(con, 3, world_id=1, story_id=1, res=_on)
assert [t["id"] for t in _c] == [1], _c
assert "[1] Who left the sealed letter" in _p
assert _p.rindex("[1] Who left") > _p.rindex("--- CHAPTER ---"), \
    "the list and the ask sit below the chapter, sharing the prefix"
# LOOSE, his ruling: the reader is asked whether the chapter answered it
# and how - not for a line. The answer is required; the line is optional.
assert "as `id`" in _p and "as `answer`" in _p
assert "You are that reader" in _p
assert "would still be waiting" in _p
_item = _s["properties"]["resolved"]["items"]
assert _item["type"] == "object", _item
assert set(_item["required"]) == {"id", "answer"}, _item
assert "sentence" in _item["properties"] and \
    "sentence" not in _item["required"], "a line is welcome, never demanded"
# AND THE DIAL GATES THE CALL, not the list.
assert extract.close_threads_chapter(con, 3, world_id=1, story_id=1,
                                     res=_off, ids={}) == (0, 0)
print("the opening call is one job; the close call is shown only what the "
      "chapter touches, and only where the dial asks for it OK")

# AND THE ANSWER IS CHECKED. A thread from another story, one already closed,
# and a number that names nothing all propose nothing.
con.execute("INSERT INTO stories (id, world_id, name) VALUES (2,1,'Other')")
con.execute("INSERT INTO threads (id, story_id, description, thread_state, "
            "status) VALUES (2,2,'A question in another book','open',"
            "'provisional')")
con.commit()
assert extract._close_threads(con, [2], world_id=1, story_id=1, chapter_id=3) == 0
assert extract._close_threads(con, [999], world_id=1, story_id=1,
                              chapter_id=3) == 0
assert extract._close_threads(con, ["not a number"], world_id=1, story_id=1,
                              chapter_id=3) == 0
assert extract._close_threads(con, [1], world_id=1, story_id=1,
                              chapter_id=3) == 1
# ONE CARD PER THREAD. Forty-eight chapters each naming the same thread would
# otherwise be forty-eight identical cards.
assert extract._close_threads(con, [1], world_id=1, story_id=1,
                              chapter_id=3) == 0
print("a chapter may only close an OPEN thread of its own story, once OK")


# ------------------------------- THE THREE DEAD ACTIONS NOW DO SOMETHING
con.execute("DELETE FROM proposals")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(3,1,'Who is the brother?',1,'open','provisional'),"
            "(4,1,'Who is the brother, really?',2,'open','provisional')")
con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
            "source_kind, source_id, created_at) "
            "SELECT 'thread', 4, id, 'chapter', 3, 0 FROM sentences "
            "WHERE source_kind='chapter' AND source_id=3 LIMIT 1")
con.commit()

threadcheck._propose(con, 1, 3, "sharpen", "Who is Beatrice's brother?", "", None)
threadcheck._propose(con, 1, 4, "merge", 3, "", None)
con.commit()
rows = {r["action"]: r["id"] for r in con.execute(
    "SELECT id, action FROM proposals WHERE status='pending'")}

authority.resolve(con, rows["sharpen"], "accept")
assert con.execute("SELECT description FROM threads WHERE id=3").fetchone()[
    "description"] == "Who is Beatrice's brother?"

authority.resolve(con, rows["merge"], "accept")
assert con.execute("SELECT status FROM threads WHERE id=4").fetchone()[
    "status"] == "obsolete", "the later thread folds into the earlier one"
# THE EVIDENCE MOVES WITH IT - that is what makes it a merge rather than a
# deletion with extra steps.
assert con.execute("SELECT COUNT(*) c FROM citations WHERE "
                   "target_kind='thread' AND target_id=3").fetchone()["c"] == 1
assert con.execute("SELECT COUNT(*) c FROM citations WHERE "
                   "target_kind='thread' AND target_id=4").fetchone()["c"] == 0

threadcheck._propose(con, 1, 3, "invalid", "", "not a question", None)
con.commit()
bad = con.execute("SELECT id FROM proposals WHERE action='invalid'").fetchone()
authority.resolve(con, bad["id"], "accept")
assert con.execute("SELECT status FROM threads WHERE id=3").fetchone()[
    "status"] == "obsolete", "invalid retires the row; it does not delete it"
print("invalid, merge and sharpen all change the record now, instead of "
      "silently accepting themselves OK")


# ------------------------------------------------------ the profile
assert matrix.DEFAULTS["thread_close"] == "off"
# No shipped profile closes threads since 2026-12-19: threads are outside the
# standard build. The dial still takes all four values.
for _p in profiles.all_profiles():
    assert _p["dials"]["thread_close"] == "off", _p["key"]
assert "thread_close" in matrix.DIRECT and "thread_close" in profiles.SETTABLE
print("Everything asks both halves of the question OK")

# ------------------------------- AUTO: THE MODEL RULES, ON EVERYTHING ONLY
# His ruling, 2026-08-31: "thread marks auto accepted on max mode, with the
# LLM making the judgement call" - all four actions.
#
# APPLIED THROUGH `authority.resolve`, the same path a click takes, so the
# accepted proposal stays on the record. Automatic is not invisible: every
# ruling the model made alone can be read back afterwards.
con.execute("DELETE FROM proposals")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(5,1,'Who left the sealed letter under the gate?',1,'open',"
            "'provisional')")
con.commit()

assert threadcheck.apply_mode(con, profile="max") == "auto"
assert threadcheck.apply_mode(con, profile="medium") == "queue"
assert matrix.DEFAULTS["thread_apply"] == "queue", \
    "a thread is the one kind nothing downstream ever questions"

got = threadcheck.check_payoff(con, [5], world_id=1, model="m",
                               provider=Fake(), profile="max")
assert got == {"asked": 1, "proposed": 1, "applied": 1,
               "deferred": 0, "reached": 0, "refused": 0, "before": 0}, got
row = con.execute("SELECT thread_state, resolved_chapter FROM threads "
                  "WHERE id=5").fetchone()
assert (row["thread_state"], row["resolved_chapter"]) == ("paid_off", 3), \
    dict(row)
# THE TRAIL. The card is still there, marked accepted, saying what was decided
# and why - which is the whole difference between automatic and invisible.
card = con.execute("SELECT status, action, reason FROM proposals "
                   "WHERE target_id=5").fetchone()
assert card["status"] == "accepted" and card["action"] == "update", dict(card)
assert card["reason"], "and it says why"
print("on Everything the model's close lands at once, and leaves the card "
      "behind as the account of it OK")

# The per-chapter half honours the same dial.
con.execute("UPDATE threads SET thread_state='open', resolved_chapter=NULL "
            "WHERE id=5")
con.execute("DELETE FROM proposals")
con.commit()
assert extract._close_threads(con, [5], world_id=1, story_id=1, chapter_id=3,
                              auto=True) == 1
assert con.execute("SELECT thread_state FROM threads WHERE id=5").fetchone()[
    "thread_state"] == "paid_off"

con.execute("UPDATE threads SET thread_state='open', resolved_chapter=NULL "
            "WHERE id=5")
con.execute("DELETE FROM proposals")
con.commit()
assert extract._close_threads(con, [5], world_id=1, story_id=1, chapter_id=3,
                              auto=False) == 1
assert con.execute("SELECT thread_state FROM threads WHERE id=5").fetchone()[
    "thread_state"] == "open", "queue mode still waits for him"
print("the per-chapter half reads the same dial OK")

assert profiles.get("max")["dials"]["thread_apply"] == "auto"
assert "thread_apply" in matrix.DIRECT and "thread_apply" in profiles.SETTABLE
print("Everything lets the model rule on thread marks OK")

# ------------------------ THE THREE REASONS THREADS DID NOT CLOSE (2026-08-31)
# Measured on his own record after 18 chapters: 23 open, 1 closed. Three causes
# beneath that, all mechanical, none of them the model's judgement.
from wikimatica import intake as _intake, nlp as _nlp  # noqa: E402

# 1. THE THREADS THEMSELVES COULD NOT BE ANSWERED. Fifteen of twenty-three were
#    two questions welded with "and how" / "and what" - answer either half and
#    the other half is still open, for ever.
_COMPOUND = ("What is Utarou's plan to create Monster Girls using Legacy "
             "Skills and how will Hope react to being named?")
assert _intake._compound(_COMPOUND)
assert _intake.split_question(_COMPOUND) == \
    "What is Utarou's plan to create Monster Girls using Legacy Skills?"
# CUT, NOT REFUSED: refusing all fifteen throws the material away instead of
# fixing it, and the first half is the thread.
assert not _intake._compound(_intake.split_question(_COMPOUND))
# A join with nothing usable in front of it is left alone rather than shredded.
assert _intake.split_question("What and how?") == "What and how?"
# One question that merely contains "and" is NOT compound.
_fine = "Who left the letter and the knife under the gate?"
assert not _intake._compound(_fine) and _intake.split_question(_fine) == _fine
print("a two-part thread is cut to its first question, and a plain 'and' is "
      "left alone OK")

# 2. LENGTH. A thread is a question, not a summary of the plot.
assert _intake._thread_too_long(" ".join(["word"] * 40))
assert not _intake._thread_too_long("Who left the sealed letter?")

# 3. RESTATEMENTS ENTERED AS NEW THREADS. The door compared whole descriptions
#    at 0.75; two recordings of one question scored 0.58 and both got in.
#    Compared on the CORE, after the cut, the true pair scores 1.0 and the
#    nearest unrelated pair 0.33 - a wide, safe band.
_a = _intake.split_question("What is Utarou's plan to create Monster Girls "
                            "using Legacy Skills and how will Hope react?")
_b = _intake.split_question("What is Utarou's specific plan to create Monster "
                            "Girls using Legacy Skills and what happens next?")
_sim = _nlp.similarity(_nlp.sketch(_nlp.question_core(_a)),
                       _nlp.sketch(_nlp.question_core(_b)))
assert _sim >= _intake.THREAD_MATCH, (_sim, _intake.THREAD_MATCH)
# The core strips scaffolding, never the subject.
assert "monster girls" in _nlp.question_core(_b).lower()
assert not _nlp.question_core(_b).lower().startswith("what is")
print(f"two recordings of one question now collide at {_sim:.2f} against a "
      f"bar of {_intake.THREAD_MATCH} OK")

# AND THE EVIDENCE REACHES THE MODEL. Nine of his twenty-three threads used to
# arrive with nothing to read, because a twenty-word question shares only a
# fraction of itself with any one chapter. Entities are indexed per chapter, so
# the record can answer "where is this thread's subject talked about" exactly.
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (7,1,'Beatrice','character')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
            "VALUES (7,3,9)")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(8,1,'Where did Beatrice go?',1,'open','provisional')")
con.commit()
_c = threadcheck.payoff_candidates(con, 8)
assert any(x["ordinal"] == 3 for x in _c), _c
assert threadcheck._named_in(con, 1, "Where did Beatrice go?") == [7]
print("a thread with no shared wording still reaches the chapters that mention "
      "its subject OK")

# --------------- A QUESTION THE BOOK CANNOT ANSWER YET IS NOT ASKED
# A thread planted in the LAST chapter already cost nothing - it finds no
# candidates and is skipped before any call. But one planted two chapters from
# the end spends a real call on a question a single later chapter can almost
# never settle: measured on his 48-chapter run, two threads at chapter 47 with
# four candidate lines each, all from one chapter.
#
# DEFERRED AND COUNTED, not refused: these are open because the book has not
# got there yet, which is a different thing from open because nothing answered
# them - and the run says so rather than leaving him to wonder.
con.execute("UPDATE threads SET thread_state='open', resolved_chapter=NULL "
            "WHERE id=1")
con.execute("DELETE FROM proposals")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(20,1,'What is in the second letter?',3,'open','provisional')")
con.commit()
_late = Fake()
got = threadcheck.check_payoff(con, [20], world_id=1, model="m",
                               provider=_late, profile="medium")
assert got["deferred"] == 1 and got["asked"] == 0, got
assert _late.prompt is None, "and not a single call was spent on it"
assert threadcheck._later_chapters(con, 20) == 0
assert threadcheck._later_chapters(con, 1) >= threadcheck.PAYOFF_MIN_LATER
print("a thread with too little book after it is deferred, and costs nothing "
      "OK")


# ------------- THE CAP BOUNDS A CALL, NEVER THE LIST (2026-09-04)
# Measured on his record with every thread open: all 48 chapters saturated
# the old cap and 5 of 41 true answers were CUT from the list before the
# model could rule on them - a bound silently deleting what the check would
# have ruled on, the standing rule's exact bug class. The overflow now rides
# in further calls, `census.rule`'s shape; a chapter under the window still
# costs exactly one.
import math  # noqa: E402

con.execute("DELETE FROM proposals")
for i in range(200, 245):
    con.execute("INSERT INTO threads (id, story_id, description, "
                "thread_state, status) VALUES (?,1,?,'open','provisional')",
                (i, f"Question {i} about the letter and the brother?"))
con.commit()
allc = extract.closable_threads(con, 1, 1, 3)
assert len(allc) > extract.CLOSE_WINDOW, len(allc)
last_id = allc[-1]["id"]


class FakeClose:
    """Answers a close only when the asked-about id was in ITS prompt."""

    supports_schema = True

    def __init__(self, close_id=None):
        self.prompts = []
        self.close_id = close_id

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.prompts.append(prompt)
        resolved = []
        if self.close_id is not None and f"[{self.close_id}]" in prompt:
            resolved = [{"id": self.close_id, "answer": "It is answered."}]
        return {"text": json.dumps({"resolved": resolved}),
                "input_tokens": 1, "output_tokens": 1, "estimated": False}


fc = FakeClose(close_id=last_id)
calls, closed = extract.close_threads_chapter(
    con, 3, world_id=1, story_id=1, model="m", provider=fc, res=_on, ids={})
assert calls == math.ceil(len(allc) / extract.CLOSE_WINDOW), (calls, len(allc))
assert calls >= 2, "this fixture must actually overflow the window"
assert closed == 1, "the answer in the OVERFLOW chunk must land"
assert any(f"[{last_id}]" in p for p in fc.prompts), \
    "the last-ranked question was never shown to the model"
for p in fc.prompts:
    listed = [ln for ln in p.splitlines() if ln.startswith("  [")]
    assert len(listed) <= extract.CLOSE_WINDOW, \
        "one call may never carry more than the window"
# `close_prompt` on its own still means ONE bounded call.
_p1, _s1, _c1 = extract.close_prompt(con, 3, world_id=1, story_id=1, res=_on)
assert len(_c1) == extract.CLOSE_WINDOW, len(_c1)
con.execute("DELETE FROM threads WHERE id >= 200")
con.execute("DELETE FROM proposals")
con.commit()
print("a chapter touching more questions than the window gets every one "
      "asked, in chunks OK")

print("all thread-closing tests passed")
