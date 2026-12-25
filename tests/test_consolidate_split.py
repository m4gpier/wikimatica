"""Writing the article and judging the record are separate passes.

They used to be one call, and a 24B model asked to write AND consolidate did
the destructive half worst: one real run retired 90 of a protagonist's 101
facts. Generation now touches nothing but the page, its summary and its
clarifier. Judging happens in consolidate.py, from mechanically-detected
candidates, one small question at a time, and it rules only through the Queue.
"""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: the recheck it books runs
# for real on a background thread.
import _offline  # noqa: E402,F401
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ai, consolidate, pages
import _fakecall as fakecall  # noqa: E402

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1,'S',0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1,'B',0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES "
            "(1,1,'C1','Kaeli stole the sealed letter from the archive.')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1,'character','Kaeli','active')")
# Two statements that restate each other, plus one that plainly does not.
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1,1,'Kaeli stole the sealed letter from the archive.',?)", (time.time(),))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1,1,'Kaeli stole the sealed letter out of the archive.',?)", (time.time(),))
con.execute("INSERT INTO facts (entity_id, chapter_id, statement, created_at) VALUES "
            "(1,1,'Kaeli was crowned queen of Dryholm.',?)", (time.time(),))
con.commit()
ALL = [r["id"] for r in con.execute("SELECT id FROM facts ORDER BY id")]


def canon():
    return {r["id"] for r in con.execute(
        "SELECT id FROM facts WHERE entity_id=1 AND status='canon'")}


def pending():
    return con.execute("SELECT COUNT(*) n FROM proposals WHERE status='pending' "
                       "AND action='dedup'").fetchone()["n"]


# --- generation cannot retire a fact, however hard the model tries ----------
# The old contract is fed back deliberately: even if a model volunteers
# obsolete_fact_ids, relationships and spin-offs, the writing pass must ignore
# every one of them.
def writer(prompt, model, timeout=600, **kwargs):
    usage = {"input_tokens": 5, "output_tokens": 5, "log_name": None}
    if "choose the" in prompt[:200]:
        return ([], usage)
    return ({"article_html": "<p>Kaeli stole the letter (Ch 1).</p>",
             "summary": "A thief.", "clarifier": "Kaeli steals things.",
             "obsolete_fact_ids": ALL,          # would once have wiped the record
             "relationships": [{"with": "Nobody", "type": "ally"}],
             "spinoff_articles": [{"name": "The Archive Theft", "type": "concept",
                                   "summary": "x", "fact_ids": ALL}]}, usage)


before = canon()
with fakecall.patched(writer):
    pages.generate_prose(con, None, 1, "m")
assert canon() == before, "the writing pass must never retire a fact"
assert con.execute("SELECT COUNT(*) n FROM relationships").fetchone()["n"] == 0, \
    "the writing pass must never rewrite the relationship list"
assert con.execute("SELECT COUNT(*) n FROM spinoff_proposals").fetchone()["n"] == 0, \
    "the writing pass must never file spin-offs"
# What it IS allowed to do: the page, the summary, the clarifier.
row = con.execute("SELECT summary, clarifier FROM entities WHERE id=1").fetchone()
assert row["summary"] == "A thief." and "steals things" in row["clarifier"]
assert "stole the letter" in con.execute(
    "SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
print("generation writes the page and touches nothing else OK")

# The prompt no longer even asks for the destructive fields, and it does demand
# chronological history, which is what stops unrelated events reading as linked.
assert "obsolete_fact_ids" not in pages.PROSE_PROMPT.split("SEPARATE pass")[0]
assert "HISTORY IS DIVIDED BY CHAPTER" in pages.PROSE_PROMPT
assert "FIXED LIST" in pages.PROSE_PROMPT, \
    "the h2 vocabulary must be closed, or the model invents topic sections"
print("the writing prompt asks only for writing, in chapter order OK")

# --- chronology is enforced mechanically, not merely requested -------------
# Asking for it did not hold: told that h3s inside History mark spans of time,
# a real run emitted free-form h2 topic headings and no History at all, so the
# rule never bound. The check below is the one that actually binds.
from wikimatica import linter as _lint
topic_cut = ("<h2>Governance</h2><p>a (Ch 7) b (Ch 32)</p>"
             "<h2>Military Actions</h2><p>c (Ch 11) d (Ch 47)</p>")
# Relationships and the Overview range over the whole story, and may.
assert not _lint.out_of_order_sections(
    "<h2>Overview</h2><p>a (Ch 1) b (Ch 60)</p>"
    "<h2>History</h2><p>a (Ch 1) b (Ch 60)</p>"
    "<h2>Relationships</h2><p>a (Ch 2) b (Ch 50)</p>")
assert any("cut by topic" in v for v in _lint.out_of_order_sections(topic_cut)), \
    "a section restarting the story must be a violation"
assert not _lint.out_of_order_sections(
    "<h2>Early</h2><p>a (Ch 1) b (Ch 9)</p><h2>Late</h2><p>c (Ch 20) d (Ch 40)</p>"), \
    "a chronological article must stay clean"
assert not _lint.out_of_order_sections(
    "<h2>One</h2><p>a (Ch 10) b (Ch 20)</p><h2>Two</h2><p>c (Ch 18) d (Ch 30)</p>"), \
    "sections may overlap a little at the seam"
# A standalone lead ranges over the whole arc by design and is exempt.
assert not _lint.out_of_order_sections(
    "<p>lead (Ch 1) (Ch 47)</p><h2>Early</h2><p>a (Ch 1) b (Ch 9)</p>")
# History is divided BY CHAPTER: the author's own unit, and the only division
# that can be checked exactly rather than judged.
by_ch = ("<h2>History</h2><h3>First Steps (Ch 1-5)</h3><p>a (Ch 1)</p>"
         "<h3>The Plee (Ch 12)</h3><p>b (Ch 12)</p>"
         "<h3>Duke of Dracons (Ch 20-25)</h3><p>c (Ch 22)</p>")
assert not _lint.chapter_subsections(by_ch), "chapter-keyed History must pass"
assert _lint.chapter_subsections(
    "<h2>History</h2><h3>Monster Girl Experiments</h3><p>a (Ch 4)</p>"), \
    "a topic subheading inside History is a violation"
assert _lint.chapter_subsections(
    "<h2>History</h2><h3>Late Days (Ch 20)</h3><p>a (Ch 20)</p>"
    "<h3>Early Days (Ch 4)</h3><p>b (Ch 4)</p>"), \
    "chapter headings must run forward"
assert _lint.chapter_subsections(
    "<h2>History</h2><h3>Early Days (Ch 1-20)</h3><p>a</p>"
    "<h3>Later Days (Ch 15-30)</h3><p>b</p>"), \
    "chapter headings must not overlap"
assert _lint.chapter_subsections(
    "<h2>History</h2><h3>First Steps (Ch 1-5)</h3><p>a (Ch 1) then later (Ch 40)</p>"), \
    "an event from Ch 40 must not sit under Ch 1-5"
assert not _lint.chapter_subsections(
    "<h2>History</h2><h3>Late Days (Ch 20-25)</h3><p>as in (Ch 4), now (Ch 22)</p>"), \
    "referring back to an earlier chapter is normal prose, not a violation"
assert not _lint.chapter_subsections("<p>A short entity, one lead (Ch 3).</p>"), \
    "an article with no History section is exempt"
# Order INSIDE a section counts too. Paragraphs read as a sequence, so a Ch 45
# paragraph after a Ch 46 one tells the reader the story went that way. Judged
# on each paragraph's FIRST citation, so a callback mid-paragraph is fine.
assert _lint.chapter_subsections(
    "<h2>History</h2><h3>Late Days (Ch 44-47)</h3>"
    "<p>a (Ch 46)</p><p>b (Ch 46)</p><p>c (Ch 45)</p>"), \
    "paragraphs must run forward within a section"
assert not _lint.chapter_subsections(
    "<h2>History</h2><h3>Late Days (Ch 44-47)</h3>"
    "<p>a (Ch 45)</p><p>b (Ch 46)</p><p>c (Ch 47)</p>"), \
    "forward paragraphs are clean"
assert not _lint.chapter_subsections(
    "<h2>History</h2><h3>Late Days (Ch 44-47)</h3>"
    "<p>a (Ch 45) recalling (Ch 4)</p><p>b (Ch 46)</p>"), \
    "a callback inside a paragraph is normal prose, not disorder"
# Given chapter headings, a model drops the inline citations as redundant, and
# then nothing can prove the paragraph under "Ch 1-5" is not describing Ch 40:
# the placement check goes toothless. A real run did exactly that, so the
# citations are required outright rather than merely asked for.
assert _lint.chapter_subsections(
    "<h2>History</h2><h3>First Steps (Ch 1-5)</h3><p>" + "He did a thing. " * 30 + "</p>"), \
    "a substantial subsection citing nothing is a violation"
assert not _lint.chapter_subsections(
    "<h2>History</h2><h3>First Steps (Ch 1-5)</h3><p>Brief.</p>"), \
    "a one-line subsection needs no citation of its own"
# The retry must be ALLOWED to restructure for these: nothing else can fix
# them, and the usual "change only the wording" instruction forbids the fix.
fix = pages._lint_fix_prompt("<p>x</p>", ["History subheading 'X' is not a chapter"])
assert "BY CHAPTER" in fix and "Do not restructure" not in fix, fix[-300:]
plain = pages._lint_fix_prompt("<p>x</p>", ["banned phrase 'serves as'"])
assert "Do not restructure" in plain, "other violations keep the minimal-edit rule"
print("topic-cut articles are a lint violation, and the retry may reorder OK")

# --- the judge is asked one small question per mechanical candidate ---------
asked = []          # only the dedup-judge questions
def judge(verdict, confident=True):
    def _f(prompt, model, timeout=600, **kwargs):
        usage = {"input_tokens": 5, "output_tokens": 5, "log_name": None}
        if prompt.startswith("Two or more statements"):
            asked.append(prompt)
            return ({"same": verdict, "confident": confident, "keep": ALL[0],
                     "why": "same wording"}, usage)
        # The other two record jobs are their own focused calls in this pass.
        return ({"relationships": [], "spinoff_articles": []}, usage)
    return _f

with fakecall.patched(side_effect=judge(True)):
    s = consolidate.consolidate_entity(con, None, 1, "m")
assert s["candidates"] >= 1, s
assert len(asked) == s["candidates"], "one focused call per candidate group"
assert s["calls"] == s["candidates"] + 2,     "plus one call each for relationships and spin-offs, separately"
for p in asked:
    assert "Kaeli was crowned queen" not in p, \
        "an unrelated fact must never enter the judge's question"
    assert p.count("[") <= 6, "the judge sees a handful of statements, not the record"
assert s["duplicates"] >= 1 and canon() == before, \
    "a confirmed duplicate is QUEUED, never retired"
assert pending() >= 1, "the ruling must land in the Queue"
print("judge sees one candidate group at a time, files to the Queue OK")

# --- an unsure judge downgrades to debatable, still queued ------------------
con.execute("DELETE FROM proposals")
con.execute("DELETE FROM dedup_ok")
con.commit()
with fakecall.patched(side_effect=judge(True, confident=False)):
    s = consolidate.consolidate_entity(con, None, 1, "m")
assert s["debatable"] >= 1 and s["duplicates"] == 0, s
detail = con.execute("SELECT reason FROM proposals WHERE status='pending'").fetchone()
assert "DEBATABLE" in detail["reason"], detail["reason"]
assert canon() == before
print("an unsure judge produces a debatable card, not a retirement OK")

# --- 'not the same' is remembered so the sweep stops re-asking --------------
con.execute("DELETE FROM proposals")
con.execute("DELETE FROM dedup_ok")
con.commit()
with fakecall.patched(side_effect=judge(False)):
    s = consolidate.consolidate_entity(con, None, 1, "m")
assert s["distinct"] >= 1 and pending() == 0, s
assert con.execute("SELECT COUNT(*) n FROM dedup_ok").fetchone()["n"] >= 1, \
    "a distinct ruling must be remembered"
# Asked again, the pair is no longer even a candidate.
asked.clear()
with fakecall.patched(side_effect=judge(False)):
    s2 = consolidate.consolidate_entity(con, None, 1, "m")
assert s2["candidates"] == 0 and not asked, "a remembered ruling must not be re-asked"
print("a distinct ruling sticks and is never re-asked OK")

# --- a broken judge is treated as 'unsure', never as permission ------------
con.execute("DELETE FROM dedup_ok")
con.commit()
def broken(prompt, model, timeout=600, **kwargs):
    raise ai.ClaudeError("backend down")
with fakecall.patched(broken):
    s = consolidate.consolidate_entity(con, None, 1, "m")
assert canon() == before, "a failed judge must never cost a fact"
assert s["duplicates"] == 0, s
print("a failed judge loses nothing OK")

print("all consolidate-split tests passed")

# --- the Sort out button: everything mechanically checkable, in one pass -----
# Its job is to repair a record damaged by database manipulation (splits,
# merges, deletes) or by the manuscript changing underneath it.
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash, "
            "last_extracted_hash) VALUES (1, 2, 'C2', 'x', 'aaa', 'bbb')")
CH2 = con.execute("SELECT id FROM chapters WHERE ordinal=2").fetchone()["id"]
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, ?, 12)",
            (CH2,))
# A chapter he is all over that recorded nothing.
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1, 3, 'C3', 'x')")
CH3 = con.execute("SELECT id FROM chapters WHERE ordinal=3").fetchone()["id"]
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1, ?, 25)",
            (CH3,))
# Wreckage from a delete: a digest pointing at an entity that is gone. Foreign
# keys normally prevent this, which is why prune_orphans is a backstop for
# manipulation that happened with them off.
con.commit()                 # PRAGMA is a no-op inside an open transaction
con.execute("PRAGMA foreign_keys=OFF")
con.execute("INSERT INTO scene_digests (entity_id, chapter_id, scene_ix, "
            "source_hash, digest, created_at) VALUES (99999, ?, 0, 'h', 'd', 0)", (CH2,))
con.commit()
con.execute("PRAGMA foreign_keys=ON")

e1 = con.execute("SELECT id, name, world_id, type FROM entities WHERE id=1").fetchone()
assert consolidate.stale_chapters(con, e1) == 1, "a rewritten chapter must be flagged"
f = con.execute("SELECT detail FROM flags WHERE kind='stale-source'").fetchone()
assert "rewritten since it was last read" in f["detail"], f["detail"]
assert consolidate.stale_chapters(con, e1) == 0, "flags must not duplicate on re-run"

assert consolidate.extraction_holes(con, e1) >= 2, "mention-rich chapters with no facts"
details = " | ".join(r["detail"] for r in con.execute(
    "SELECT detail FROM flags WHERE kind='extraction'"))
assert "25 times but only 0 fact" in details, details
assert "12 times but only 0 fact" in details, details
# The chapter he IS well covered in is not flagged.
assert "Ch 1 " not in details, details

assert consolidate.prune_orphans(con, 1) >= 1, "orphaned digests must be cleared"
assert not con.execute("SELECT 1 FROM scene_digests WHERE entity_id=99999").fetchone()
print("sort out: stale sources, extraction holes and orphans OK")

# The mechanical-only mode costs nothing: no model is called at all, so the
# world-wide sweep can run it over every entity for free.
calls = []
def counted(prompt, model, timeout=600, **kwargs):
    calls.append(prompt)
    return ({}, {"input_tokens": 1, "output_tokens": 1, "log_name": None})
with fakecall.patched(counted):
    consolidate.sort_out_entity(con, None, 1, "m", ask=False)
assert not calls, "ask=False must not call the model at all"
print("mechanical-only mode makes no calls OK")

# Vague facts are found in Python before anything is asked.
assert consolidate._vague("He did it.", "Kaeli"), "pronoun-led and unnamed"
assert consolidate._vague("Kaeli somehow apparently did something.", "Kaeli"), "hedged"
assert not consolidate._vague(
    "Kaeli forced the archive door and took the sealed letter to the rampart.", "Kaeli")
print("vague-fact detection is mechanical OK")

# --- Complete Recheck: uncapped re-read, then the sort out ------------------
# The point of this button is that nothing is skipped. Refine settles for the
# densest fifteen chapters; a chapter left unread is exactly where damage from
# a manipulated database or a moved manuscript hides.
import tempfile as _tf
from pathlib import Path as _P
import wikimatica.db as _db
_db.DB_PATH = _P(_tf.mkdtemp()) / "r.db"
_db.init()
from fastapi.testclient import TestClient as _TC
from wikimatica.app import app as _app
from wikimatica import runner as _runner

_c = _TC(_app)
rc = _db.connect()
rc.execute("INSERT INTO worlds (name) VALUES ('W')")
rc.execute("INSERT INTO stories (world_id,name,ord) VALUES (1,'S',0)")
rc.execute("INSERT INTO works (story_id,title,ord) VALUES (1,'B',0)")
rc.execute("INSERT INTO entities (world_id,type,name,status) VALUES "
           "(1,'character','Kaeli','active')")
for _ch in range(1, 26):            # 25 chapters: more than Refine's cap of 15
    _cur = rc.execute("INSERT INTO chapters (work_id,ordinal,title,text) "
                      "VALUES (1,?,?,?)", (_ch, f"C{_ch}", "Kaeli did things. " * 30))
    rc.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,?,5)",
               (_cur.lastrowid,))
rc.commit()

launched = {}
def _fake_start(kind, model, world_id, items, overridden,
                target_entities=None, sort_out=False, **kw):
    launched.update(kind=kind, items=len(items), targets=target_entities,
                    sort_out=sort_out)
    return 999

# The door is shut by default, and says why rather than 500ing.
r = _c.post("/world/1/entity/1/recheck", data={"model": "m"},
            headers={"accept": "application/json"})
# REFINE IS BACK ONLINE (plan §18.10). `web.REFINE_OFFLINE` was never about
# the feature -- it shut the LEGACY write door, which files facts with no
# citation. The per-entity button runs the rebuilt path now, where every fact
# goes through `intake` anchored and scored.
#
# AND IT IS PRICED BEFORE IT SPENDS. A recheck reads every chapter, so on a
# 25-chapter entity it is 26 calls and the budget gate stops to ask -- which
# is the gate doing its job, not the button failing. That it fires here is
# also the proof the uncapped case survived the launcher: capped at fifteen it
# would have been under the limit and sailed through silently.
assert r.json().get("needs_confirm"), (r.status_code, r.text)
assert "26 call" in r.json()["what"], r.json()["what"]
r = _c.post("/world/1/entity/1/recheck",
            data={"model": "m", "confirm": "true"},
            headers={"accept": "application/json"})
assert r.status_code == 200 and r.json().get("run_id"), r.text

# THE GUARANTEE THIS FILE EXISTS FOR, re-asserted against the rebuilt path:
# Complete Recheck reads EVERY chapter whether its text moved or not, where a
# plain Refine stops at its densest-fifteen default. That difference is the
# whole reason there are two buttons.
booked = {}


def _fake_refine(world_id, model, **kw):
    booked.clear()
    booked.update(kw)
    return 999


with patch("wikimatica.runner.start_refine", side_effect=_fake_refine):
    r = _c.post("/world/1/entity/1/recheck", data={"model": "m"},
                headers={"accept": "application/json"})
assert r.status_code == 200, (r.status_code, r.text[:200])
assert booked["force"] is True, "a recheck must not skip an unchanged chapter"
assert booked["cap"] == 0, "and must not stop at the densest fifteen"
assert booked["selection"]["entities"] == [1], booked["selection"]
assert set(booked["mode"]) == {"reread", "judge", "audit"}, \
    "the recheck must chain the sort out, which is what `judge` now means"

# Refine, by contrast, keeps the cap and the skip.
with patch("wikimatica.runner.start_refine", side_effect=_fake_refine):
    _c.post("/world/1/entity/1/refine", data={"model": "m"},
            headers={"accept": "application/json"})
assert not booked.get("force"), "a plain refine must still skip unchanged chapters"
assert booked["mode"] == ("reread",), "plain Refine must not chain the sort out"

# ...and the cap it keeps is a real fifteen, measured through the planner
# rather than trusted: the two buttons must differ in what they READ, not only
# in what they pass.
import wikimatica.db_next as _dn  # noqa: E402
from wikimatica import refine as _refine  # noqa: E402
_rec = _dn.connect()
try:
    _sel = _refine.scope(_rec, 1, entities=[1])
    assert len(_refine.plan(_rec, 1, _sel)["chapters"]) == 15
    assert len(_refine.plan(_rec, 1, _sel, force=True, cap=0)["chapters"]) == 25
finally:
    _rec.close()

print("Complete Recheck re-reads every chapter and chains the sort out OK")
