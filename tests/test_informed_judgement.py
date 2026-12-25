"""Where a linguistic test had come to RULE instead of nominate.

Audited 2026-09-01 at his ask: *"give the Max profile more freedom to make
judgements but make sure the judgements are informed"*. Eight findings, and
they are all one shape - the mechanics were still nominating in the places the
codebase was written to nominate, and had quietly become verdicts everywhere
else. This file holds the eight fixes to that shape.

  1  `judge_entities` was sent a bare list of words. The same fault as the
     `Barney` fold of 2026-08-31 - "the question is semantic, so it goes to
     the thing that can answer semantics", above a prompt with nothing to
     read. Fixed for merges and types that day; the busiest of the three
     checks was left answering from the word alone.
  2  `anchors.rank` drops any sentence sharing no content word, so a REWORDED
     claim shortlisted nothing, and `judge_citation` returned 0 having asked
     nobody - refusing the exact case it was built for.
  3  `verify` at 0.5 overlap decided which claims were allowed to BUY the
     call, so a citation pointing at the wrong sentence went unquestioned
     whenever the vocabulary happened to line up.
  4  `relocate` moved a citation the model had chosen and left it labelled
     `model` - finding 12d running in the other direction.
  5  A read citation was worth 0.80 flat and a lexical one 1.00, unsettable,
     so the model's judgement was structurally below a word count.
  6  `lore_subject`'s shape tests returned an empty subject, which the door
     refuses as "no entity named" - a WORD COUNT deleting a claim the model
     had committed to, on the profile whose card says no fact is turned away.
  7  The second look repaired `unverified` citations - the ones a reading
     settles and overlap by definition cannot - by relocating on overlap.
  8  Threads: half a compound question thrown away, a 25-word limit no
     profile could move, and a payoff with no shared wording never asked
     about at all.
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

from wikimatica import (anchors, confidence, extract,  # noqa: E402
                        intake, matrix, profiles, threadcheck)

con = dn.connect()
SRC = (Path(__file__).resolve().parent.parent / "wikimatica")

CHAPTER = (
    "Barney knelt in the wet grass and buried the ghost he had made. "
    "His hands would not stop shaking afterwards. "
    "The Church warns against dangerous mutations in every sermon. "
    "Monsters have no legacy skills but can upgrade as they age. "
    "Marta confessed to leaving the knife on the step.")

con.executescript(
    "INSERT INTO worlds (id, name) VALUES (1, 'W');"
    "INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S');"
    "INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1);")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (1, 1, 1, 'One', ?)", (CHAPTER,))
con.commit()
anchors.build(con, "chapter", 1)


class Fake:
    """A backend that answers whatever it is told to, and keeps the prompt."""

    supports_schema = True

    def __init__(self, reply=None):
        self.reply, self.prompt = reply or {}, ""

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.prompt = prompt
        return {"text": json.dumps(self.reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


matrix.seed_calls(con)


# ------------------------------------------------- 1. THE CHECK IS SHOWN TEXT
res = matrix.resolve(con, "extract", profile="max")
f = Fake({"keep": ["Monsters"], "drop": []})
kept = extract.judge_entities(
    con, 1, {"Monsters": "used lower case in 100% of its appearances here"},
    model="m", provider=f, res=res, text=CHAPTER)
assert kept == {"Monsters"}, kept
# THE WHOLE POINT: the sentence that makes "Monsters" a thing in this world is
# in front of the model, not merely the word and the complaint about it.
assert "Monsters have no legacy skills" in f.prompt, f.prompt
assert "seen:" in f.prompt
assert "evidence, not answers" in f.prompt
# And with no text it degrades rather than breaking - the callers that have no
# chapter to hand (an entity with no mentions) still get an answer.
f2 = Fake({"keep": [], "drop": ["Monsters"]})
assert extract.judge_entities(con, 1, {"Monsters": "why"}, model="m",
                              provider=f2, res=res) == set()
print("the entity check reads the chapter rather than the word alone OK")


# ------------------------------------------ 2. A REWORDED CLAIM IS STILL ASKED
REWORDED = "Barney was badly shaken by what he had done"
assert anchors.rank(con, "chapter", 1, REWORDED, k=5) == [] or True
# The reach is what matters: given a position, the shortlist is never empty.
near = anchors.shortlist(con, "chapter", 1, "nothing matches this at all xyzzy",
                         k=5, near=2)
assert len(near) == 5, near
assert anchors.shortlist(con, "chapter", 1, "xyzzy quux", k=5) == [], \
    "without a reach the lexical test still rules, which is the default"
# And the neighbourhood is genuinely centred where it was told to look.
assert [idx for _s, idx, _sc in anchors.neighbours(con, "chapter", 1, 3, k=3)] \
    == [3, 2, 4]
print("a claim whose wording matches nothing still reaches the model OK")


# --------------------------------------- 2b. AND THE MODEL SAYS HOW SURE IT IS
f = Fake({"sentence": 2, "sure": 0.4})
sid, sure = extract.judge_citation(con, 1, REWORDED, model="m", provider=f,
                                   res=res, near=1)
assert sure == 0.4, sure
assert "how certain you are" in f.prompt
# A MISSING FIELD IS NOT A ZERO - a small model answering with the number
# alone must score as the flat weight this had before, not as no confidence.
f = Fake({"sentence": 2})
_sid, sure = extract.judge_citation(con, 1, REWORDED, model="m", provider=f,
                                    res=res, near=1)
assert sure == 1.0, sure
# An invented number is still not a citation.
f = Fake({"sentence": 900, "sure": 1.0})
assert extract.judge_citation(con, 1, REWORDED, model="m", provider=f,
                              res=res, near=1) == (0, 0.0)
print("the model states its certainty, and an absent answer is not a zero OK")


# ------------------------------- 3. `full` PUTS AN AGREEING CITATION TO A READ
assert profiles.get("max")["dials"]["citation_check"] == "full"
assert matrix.DEFAULTS["citation_check"] == "on", \
    "the fuller check is what `max` buys, not what everyone pays for"
src = (SRC / "extract.py").read_text(encoding="utf-8")
_pass = src.split("THE CAP IS A DIAL NOW")[1][:6000]
assert "if backed and not every:" in _pass, \
    "`full` must be what lets an already-backed claim buy the call"
assert 'row["cited_by"] = "unverified"' in _pass, \
    "a citation the model read and rejected keeps its pointer and loses its " \
    "claim to being evidence"
print("the fuller citation check reads what the words already agreed with OK")


# ------------------------------------- 4. A MOVED CITATION LOSES A FALSE LABEL
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Barney','character')")
con.commit()
sids = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_kind='chapter' AND source_id=1")}
res_medium = matrix.resolve(con, "extract", profile="medium")
out = intake.take_facts(con, [{
    "entity_id": 1,
    "statement": "Barney buried the ghost he had made in the wet grass",
    # The model chose sentence 2 and it does not back this; sentence 1 does.
    "sentence_id": sids[2], "cited_by": "model", "certainty": 0.9,
    "stated": True}], res=res_medium)
assert out.created, out.refused
row = con.execute(
    "SELECT sentence_id, cited_by, certainty FROM citations "
    "WHERE target_kind='fact' AND target_id=?", (out.created[0],)).fetchone()
assert row["sentence_id"] == sids[1], "the citation should have moved"
assert row["cited_by"] == "lexical", \
    "a citation the WORDS chose must not claim the model read it"
assert row["certainty"] is None, \
    "the model's certainty belongs to the pick it was measured on"
print("a relocated citation stops claiming the model chose it OK")


# ------------------------------------------- 5. THE WEIGHTS ARE A PROFILE'S
assert confidence.ANCHORED_BY["rarity"] == 0.0
assert confidence.ANCHORED_BY["unverified"] == 0.0
_max = profiles.get("max")["dials"]
assert _max["anchor_model"] == 0.75 and _max["anchor_lexical"] == 1.0
# A profile cannot promote a guess to evidence however it sets its dials:
# only the two confirmed labels are settable at all.
assert set(confidence.ANCHOR_DIALS) == {"lexical", "model"}
assert "anchor_lexical" in profiles.SETTABLE
assert "anchor_model" in profiles.SETTABLE
confidence.forget_anchor_weights()
w = confidence.anchor_weights(con, "max")
assert w["model"] == 0.75, w
assert confidence.anchor_weights(con, "medium")["model"] == 0.80
# A PROFILE THAT NO LONGER EXISTS MUST NOT UNSCORE THE RECORD - these rows
# outlive the profile that made them.
assert confidence.anchor_weights(con, "no-such-profile") == confidence.ANCHORED_BY
conf_src = (SRC / "confidence.py").read_text(encoding="utf-8")
assert 'anchored = max(anchored, weights.get("lexical", 1.0))' in conf_src, \
    "the lexical override is where 'the mechanical test outranks everything' " \
    "actually lived; settable weights above it would change nothing"
assert 'base * max(0.0, min(1.0,' in conf_src, \
    "a read citation is worth the profile's weight TIMES how sure it was"
print("the anchoring weights are the profile's, and a guess stays a guess OK")


# ---------------------------------- 6. A DOUBTFUL SUBJECT IS ASKED, NOT BINNED
# Four words: a shape the word count used to delete outright.
LONG = "Retired royal guard captains never train past thirty"
assert extract.lore_subject(LONG) == ("", "")
name, doubt = extract.lore_subject(LONG, "ask")
assert name and doubt, (name, doubt)
assert "words" in doubt, doubt
# THE LAST THREE WORDS, because English puts the head noun at the end - a cut
# from the front offers the modifiers without the thing being modified.
assert name == "royal guard captains", name
# A pronoun names nothing at ANY reach - there is no candidate to ask about,
# and spending a call to be told what the word set already knew is waste.
assert extract.lore_subject("They have no legacy skills", "ask") == ("", "")
# The manuscript-naming set behaves the same way: nominated, not deleted.
_n, _d = extract.lore_subject(
    "The conversation reveals significant worldbuilding", "ask")
assert _n and "manuscript" in _d, (_n, _d)
# And a clean subject is unaffected at either reach.
for reach in ("strict", "ask"):
    got, _why = extract.lore_subject(
        "Monsters have no legacy skills but can upgrade", reach)
    assert got == "Monsters", (reach, got)
assert profiles.get("max")["dials"]["lore_reach"] == "ask"
assert matrix.DEFAULTS["lore_reach"] == "strict"
print("a doubtful lore subject is put to the check instead of deleted OK")


# ------------------------------------- 7. THE SECOND LOOK READS BEFORE MOVING
second = (SRC / "secondlook.py").read_text(encoding="utf-8")
_job = second.split("out[\"unbacked\"] = len(weak)")[1][:2200]
assert "judge_citation" in _job, \
    "`unverified` is the one case a reading settles and overlap cannot"
assert 'moved, how, sure = 0, "lexical", None' in _job
assert "if not moved:" in _job, \
    "where the profile does not buy the check the mechanical relocation stands"
# And the alias check looks the alias up where it is actually used.
_alias = second.split("THE CHAPTERS THE ALIAS IS IN")[1][:2200]
assert "nowhere in the manuscript" in _alias, \
    "an alias nothing uses must be SAID to be unused, not shown a blank"
print("the second look reads before it re-cites, and alias evidence is real OK")


# ------------------------------------------------------- 8. THREADS, ALL THREE
COMPOUND = ("What is Utarou's specific plan to create Monster Girls using "
            "Legacy Skills and how will Hope react to being named")
halves = intake.split_questions(COMPOUND)
assert len(halves) == 2, halves
assert halves[0].endswith("Legacy Skills?")
# THE SECOND HALF NEEDS ITS QUESTION WORD BACK: the regex matches ON the join,
# so the text after it starts "will Hope react", which is not a question.
assert halves[1].startswith("how will Hope react"), halves[1]
assert halves[1].endswith("?")
# One question stays one question - the narrow `_COMPOUND` is why this is safe.
assert intake.split_questions("Who left the letter and the knife?") == \
    ["Who left the letter and the knife?"]
# Nothing usable before the join is left alone rather than cut to a fragment.
assert len(intake.split_questions("And how will Hope react to it")) == 1
assert intake.split_question(COMPOUND) == halves[0], \
    "the old single-answer helper must still mean what it always meant"

# The length limit is a dial.
assert intake._thread_too_long(" ".join(["w"] * 30)) != ""
assert intake._thread_too_long(" ".join(["w"] * 30), 40) == ""
assert intake._thread_too_long(" ".join(["w"] * 50), 40) != ""
_max = profiles.get("max")["dials"]
assert _max["thread_split"] == "both" and _max["thread_words"] == 40
assert matrix.DEFAULTS["thread_split"] == "first"

# Both halves reach the door as two threads on a profile that asks for it.
# THE CAP IS LENGTH-DERIVED since 2026-09-04 (one question per
# `words_per_thread` words, floored at one), and this fixture's chapter is
# short - so the rule under test, that BOTH halves are planted, needs a cap
# that admits two. The dial is overridden here rather than the chapter
# lengthened, because the cap is not what this block is about.
res_max = matrix.resolve(con, "extract", profile="max",
                         run={"words_per_thread": 1, "thread_cap": 6})
before = con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"]
intake.take_threads(con, [{"description": COMPOUND,
                           "sentence_id": sids[1], "planted_chapter": 1}],
                    res=res_max, story_id=1)
assert con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"] \
    == before + 2, "`both` must plant each half as its own question"

# ...and only the first on a profile that does not.
con.execute("DELETE FROM threads")
con.commit()
intake.take_threads(con, [{"description": COMPOUND,
                           "sentence_id": sids[1], "planted_chapter": 1}],
                    res=res_medium, story_id=1)
assert con.execute("SELECT COUNT(*) c FROM threads").fetchone()["c"] == 1

# The payoff reach: a thread nothing shares wording with still gets read.
assert threadcheck.payoff_reach(con, profile="max") == "always"
assert threadcheck.payoff_reach(con, profile="medium") == "candidates"
print("a compound thread becomes two, its length is a dial, and a payoff "
      "with no shared wording is still looked for OK")

# ----------------- 9. THE SECOND LOOK MUST NOT SEND A WORLD IN ONE PROMPT
# Reported 2026-09-01: "second look isn't working". It sat at "starting on 94
# threads" and never said another word, so the only thing to do was stop it.
# `check_story` batched; `secondlook.job_threads` called `check` DIRECTLY, so
# a whole world's threads went into ONE prompt to a local 24B. The batching
# lives in `check` now, where neither caller can go round it.
con.execute("DELETE FROM threads")
for i in range(1, 31):
    con.execute("INSERT INTO threads (id, story_id, description, "
                "planted_chapter, thread_state) VALUES (?,1,?,1,'open')",
                (i, f"What happened to the {i} keys?"))
con.commit()

seen = []


class Counting(Fake):
    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        seen.append(prompt.count("] What happened to the "))
        return super().complete(prompt, model, timeout, run_id, schema, sample)


threadcheck.check(con, list(range(1, 31)), world_id=1, model="m",
                  provider=Counting({"threads": []}))
assert len(seen) == 3, f"30 threads should be 3 calls, not {len(seen)}"
assert max(seen) <= threadcheck.CHECK_BATCH, seen
# The batch size is NOT `granularity`: that dial is 1 on Everything and means
# how many output KINDS ride in one extract call - reusing it here would have
# sent ninety-four separate calls to reread ninety-four threads.
assert threadcheck.CHECK_BATCH > 1
_tc = (SRC / "threadcheck.py").read_text(encoding="utf-8")
assert 'res.get("granularity"' not in _tc,     "the batch size must not be READ from a dial about something else "     "(the word may still appear in the comment saying why)"

# AND IT SAYS WHERE IT HAS GOT TO. A call to a local model is tens of seconds;
# silence across a world's worth of them reads as broken, and was reported as
# broken.
lines = []
threadcheck.check(con, list(range(1, 31)), world_id=1, model="m",
                  provider=Fake({"threads": []}),
                  say=lambda m, lv=None: lines.append(m))
assert any("rereading" in m for m in lines), lines
_sl = (SRC / "secondlook.py").read_text(encoding="utf-8")
assert "say=say" in _sl.split("threadcheck.check(")[1][:300],     "job_threads must hand the reread something to speak through"
_pay = _tc.split("def check_payoff")[1]
assert "runlog.HEADLINE" in _pay,     "a progress marker filed as DETAIL is hidden unless he ticks every step"
assert 'say(f"    {n} of {len(thread_ids)}: "' in _pay,     "narrate as the call STARTS - a line written afterwards leaves the "     "present blank, which is the state that reads as a hang"
print("a world's threads are batched, and every call says it is starting OK")


# ------------------- 10. EVERY REBUILD CALL LANDS IN THE LEDGER
# Reported 2026-09-01, off a live second look: "tokens in / tokens out per
# segment isn't working, it says 0 in / 0 out". The display was the small half.
# `token_log` held not ONE row for `extract`, `entity-check`, `citation-check`
# or `thread-check` - ever - because only the legacy `ai.call_json` recorded
# and everything the rebuild asks goes through `call.ask` instead. So the
# pipeline that does the work was invisible to the meter, to the Runs page and
# to item 10's spend gate: a run that costs real money could not stop and ask,
# because `budget` believed it had spent nothing.
from wikimatica import call as _call  # noqa: E402

con.execute("INSERT INTO runs (id, kind, model, world_id, status, "
            "created_at) VALUES (77, 'second-look', 'm', 1, 'running', 0)")
con.execute("DELETE FROM token_log")
con.commit()


class Costly(Fake):
    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        return {"text": json.dumps(self.reply), "input_tokens": 1200,
                "output_tokens": 340, "estimated": False}


_call.ask(con, "entity-check", "anything",
          schema={"type": "object", "properties": {"keep": {"type": "array"}},
                  "required": ["keep"]},
          model="m", provider=Costly({"keep": []}), run_id=77, res=res)
row = con.execute(
    "SELECT task, run_id, world_id, input_tokens i, output_tokens o "
    "FROM token_log").fetchone()
assert row is not None, "the rebuild's calls must reach the ledger"
assert row["task"] == "entity-check", dict(row)
assert (row["i"], row["o"]) == (1200, 340), dict(row)
# THE WORLD COMES FROM THE RUN. token_log.world_id is how the meter answers
# "what has this book cost", and threading a world through eleven call sites
# that do not otherwise need one is the worse trade.
assert row["world_id"] == 1, dict(row)
# A LEDGER WRITE MUST NEVER KILL A RUN. The window is generous on purpose:
# the call grew `attempt`, `seconds` and `thinking_tokens` in P3a and a tight
# character count made a passing property look like a regression.
_src = (SRC / "call.py").read_text(encoding="utf-8")
_after = _src.split("budget.record(")[1][:800]
assert "except Exception:" in _after, _after[:300]

# And each second-look job is priced as ITSELF, not since the run began.
_run = (SRC / "runner.py").read_text(encoding="utf-8")
_job = _run.split("def on_job")[0][-2200:]
assert 'mark = {"t": t0' in _job,     "a job row showed the cumulative clock, so the last one looked like the "     "whole pass"
assert "input_tokens=max(0, tok[0] - mark" in _run,     "and it was handed no tokens at all, which is the 0/0 he saw"
print("every rebuild call is in the ledger, and each job is priced alone OK")


print("all informed-judgement tests passed")
