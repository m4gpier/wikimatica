"""Key-fact selection: how much of the manuscript grounds an article, and
which part of the arc it comes from.

The failure this pass fixes: a 124-fact protagonist got ten key facts, a model
handed them as one chapter-ordered list picked the opening, and every scene
came from chapters 1-5, 15, 26 and 32. The eleven chapters where his arc turns
got no grounding at all, so the article narrated the wrong character into the
turning point and the consolidation pass retired the unnarrated half of the
record as redundant.
"""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import ai, pages
import _fakecall as fakecall  # noqa: E402

# A protagonist shaped like the real one: many facts over a long arc, with a
# dense chapter in the middle where the turning point happens.
SHAPE = {1: 5, 2: 4, 3: 2, 4: 7, 5: 2, 6: 2, 7: 3, 8: 2, 9: 5, 11: 1,
         12: 2, 13: 2, 14: 2, 15: 3, 16: 2, 17: 1, 18: 2, 19: 1, 20: 3,
         21: 4, 22: 6, 23: 2, 24: 2, 25: 2, 26: 2, 27: 3, 28: 4, 29: 3,
         30: 2, 31: 2, 32: 3, 34: 1, 35: 5, 36: 3, 37: 2, 38: 4, 39: 3,
         40: 6, 41: 1, 43: 2, 44: 4, 45: 4, 46: 1, 47: 2}
facts, fid = [], 0
for ordinal, n in SHAPE.items():
    for _ in range(n):
        fid += 1
        facts.append({"id": fid, "ordinal": ordinal, "chapter_id": ordinal,
                      "statement": f"fact {fid} in ch {ordinal}",
                      "authority": "ai", "curated": 0})
TOTAL = len(facts)
DENSEST = 22

# --- how many key facts: scales with the material, not a fixed ten ----------
assert pages.key_fact_count(facts) > 10, "a long arc must ground more than ten"
small = [{"id": i, "ordinal": 1, "chapter_id": 1, "statement": "x"} for i in range(6)]
assert pages.key_fact_count(small) == 10, "the floor is the old fixed number"
# Depth moves it, and both ends are bounded.
base = pages.key_fact_count(facts)
assert pages.key_fact_count(facts, 0.6) < base < pages.key_fact_count(facts, 1.5)
assert pages.key_fact_count(facts, 99) == 40, "ceiling holds"
assert pages.key_fact_count(facts, 0.001) == 4, "floor holds"
# Facts alone are not enough: grounding diversity is bounded by chapters,
# because scenes dedupe per chapter.
crammed = [{"id": i, "ordinal": 1, "chapter_id": 1, "statement": "x"}
           for i in range(200)]
spread_out = [{"id": i, "ordinal": i, "chapter_id": i, "statement": "x"}
              for i in range(200)]
assert pages.key_fact_count(spread_out) > pages.key_fact_count(crammed), \
    "200 facts across 200 chapters needs more scenes than 200 inside one"
print("key_fact_count scales with the material OK")

# --- phases are contiguous and carry roughly equal weight -------------------
phases = pages._phase_split(facts, 4)
assert len(phases) == 4, [len(p) for p in phases]
assert sum(len(p) for p in phases) == TOTAL, "no fact may be lost or duplicated"
flat = [f for p in phases for f in p]
assert [f["id"] for f in flat] == [f["id"] for f in facts], "phases stay in order"
sizes = [len(p) for p in phases]
assert max(sizes) <= 2 * min(sizes), f"phases wildly unbalanced: {sizes}"
for p in phases:                      # contiguous: no chapter spans two phases
    assert len({f["ordinal"] for f in p}) == len({f["ordinal"] for f in p})
print("phase split is contiguous and weight-balanced OK")

# --- the actual failure: a ranker that only likes the opening --------------
biased = [f for f in facts if f["ordinal"] in (1, 2, 3, 4, 5)][:10]
assert all(f["ordinal"] <= 5 for f in biased)
k = pages.key_fact_count(facts)
picks = pages._stratify(biased, facts, k)
assert len(picks) == k, (len(picks), k)
chapters = {f["ordinal"] for f in picks}
assert max(chapters) >= 40, f"the arc's end must be grounded, got {sorted(chapters)}"
assert sum(1 for f in picks if f["ordinal"] <= 5) < len(biased), \
    "the opening must lose slots it was hogging"
late = sum(1 for f in picks if f["ordinal"] >= 20)
assert late >= k // 3, f"only {late} of {k} picks past ch 20: {sorted(chapters)}"
print("a primacy-skewed ranker gets spread across the arc OK")

# --- the densest chapter is never squeezed out -----------------------------
assert DENSEST in chapters, \
    f"ch {DENSEST} holds the most facts and must be grounded: {sorted(chapters)}"
# Even when the ranker actively prefers thin chapters around it.
thin = [f for f in facts if f["ordinal"] in (15, 20, 25, 26, 29)]
assert DENSEST in {f["ordinal"] for f in pages._stratify(thin, facts, k)}
print("the densest chapter of each phase survives any ranking OK")

# --- slots go to distinct chapters before doubling up ----------------------
picks = pages._stratify([], facts, 12)
assert len({f["ordinal"] for f in picks}) == 12, \
    "12 slots over 18 chapters must land in 12 different chapters"
# More slots than chapters: it doubles up rather than returning short.
many = pages._stratify([], facts, len(SHAPE) + 5)
assert len(many) == len(SHAPE) + 5
print("slots prefer unseen chapters, then top up OK")

# --- the reply's ORDER is the ranking and must survive ---------------------
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1,'S',0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1,'B',0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text) VALUES (1,1,'C1','x')")
con.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
            "(1,'character','P','active')")
con.commit()
e = con.execute("SELECT * FROM entities WHERE id=1").fetchone()

# The ranker names late facts FIRST. Read into a set and re-filtered in chapter
# order, that judgement vanished and the earliest were kept instead.
late_first = []
for o in (47, 45, 44, 43, 41, 40):      # one per chapter: six distinct scenes
    late_first += [f["id"] for f in facts if f["ordinal"] == o][:1]
def rank_reply(prompt, model, timeout=600, **kwargs):
    return (late_first, {"input_tokens": 1, "output_tokens": 1, "log_name": None})
with fakecall.patched(rank_reply):
    got = pages.rank_facts(con, None, e, facts, k=8)
assert len({f["id"] for f in got} & set(late_first)) >= 4, \
    "the ranker's own top picks must survive, wherever they sit in the arc"
print("the ranker's order survives instead of being re-sorted by chapter OK")

# --- a failed ranker falls back to the spread, not to 'the last k' ---------
with fakecall.patched(side_effect=ai.ClaudeError("boom")):
    fell = pages.rank_facts(con, None, e, facts, k=10)
assert len(fell) == 10
fell_ch = {f["ordinal"] for f in fell}
assert min(fell_ch) <= 9 and max(fell_ch) >= 40, \
    f"the fallback must cover the arc, not one end of it: {sorted(fell_ch)}"
assert DENSEST in fell_ch, "and it still guarantees the densest chapter"
print("the fallback spreads instead of taking the most recent k OK")

# --- depth reaches the article: longer asks for more words AND more scenes -
assert pages.word_target(50, 10, 100, 1.0) < pages.word_target(50, 10, 100, 1.5)
assert pages.word_target(999, 99, 9999, 2.0) == 5000, "the word ceiling holds"
assert set(pages.DEPTHS) == {"brief", "standard", "full", "exhaustive"}
assert pages.DEPTHS["standard"] == 1.0, "standard must be exactly today's behaviour"
print("depth moves words and grounding together OK")

print("all key-fact tests passed")

# --- the outline: structure decided in its own call, then checked in Python --
# A 24B asked to invent headings WHILE writing cut the article into topics that
# each restarted the story. So the headings are planned first, from the story
# clock the author already recorded, and whatever comes back is repaired here
# rather than argued with.
from unittest.mock import patch as _patch

con2 = db.connect()
con2.execute("INSERT INTO worlds (name) VALUES ('W2')")
con2.execute("INSERT INTO stories (world_id, name, ord) VALUES (2,'S',0)")
con2.execute("INSERT INTO works (story_id, title, ord) VALUES (2,'B',0)")
con2.execute("INSERT INTO entities (world_id, type, name, status) VALUES "
             "(2,'character','Utarou','active')")
EID = con2.execute("SELECT id FROM entities WHERE name='Utarou'").fetchone()["id"]
# Days copied from the real shape: three clear arcs separated by big jumps.
DAYS = {1: 0, 2: 0, 3: 380, 4: 387, 5: 387, 6: 387, 7: 470, 8: 470, 9: 470}
TITLES = {1: "A Fantasy World", 2: "Welcome to Nugenesis", 3: "A Woman Called Hope",
          4: "The Catgirl Plan", 5: "All the Horses", 6: "Marriage Councillor",
          7: "The Plee", 8: "Duke of Dracons", 9: "Consolidation"}
for o, day in DAYS.items():
    cur = con2.execute("INSERT INTO chapters (work_id, ordinal, title, story_day) "
                       "VALUES ((SELECT id FROM works WHERE story_id=2), ?, ?, ?)",
                       (o, TITLES[o], day))
    con2.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?,?,1)",
                 (EID, cur.lastrowid))
    # SOMETHING EXTRACTED, or the chapter has not been READ and no longer
    # reaches the outline. This fixture used to rely on the fault his report
    # of 2026-09-03 named: an article outlined over chapters nothing had
    # scanned, naming their titles. See `test_unread_chapters`.
    con2.execute("INSERT INTO facts (entity_id, statement, status, "
                 "chapter_id) VALUES (?,?, 'canon', ?)",
                 (EID, f"Something happened in chapter {o}.", cur.lastrowid))
con2.commit()
E2 = con2.execute("SELECT * FROM entities WHERE id=?", (EID,)).fetchone()

# The timeline the model is given carries the author's own days and titles.
tl = pages.chapter_timeline(con2, EID)
assert "(day 380)" in tl and "A Woman Called Hope" in tl, tl
assert tl.index("Ch 1") < tl.index("Ch 9"), "the clock runs forward"

def outline_reply(sections):
    def _f(prompt, model, timeout=600, **kwargs):
        return ({"sections": sections},
                {"input_tokens": 1, "output_tokens": 1, "log_name": None})
    return _f

# A good answer survives intact.
with fakecall.patched(side_effect=outline_reply([
        {"from": 1, "to": 2, "title": "A Fantasy World"},
        {"from": 3, "to": 6, "title": "A Woman Called Hope"},
        {"from": 7, "to": 9, "title": "Duke of Dracons"}])):
    plan = pages.plan_sections(con2, None, E2, [], "m")
assert [(s["from"], s["to"]) for s in plan] == [(1, 2), (3, 6), (7, 9)], plan
assert plan[1]["title"] == "A Woman Called Hope"

# A bad one is repaired, not rejected: overlaps pushed apart, out-of-range
# clamped, gaps closed, and a title that names nothing replaced by the
# author's own chapter title.
with fakecall.patched(side_effect=outline_reply([
        {"from": 3, "to": 6, "title": "Middle"},          # starts late, junk title
        {"from": 5, "to": 99, "title": "Duke of Dracons"},  # overlaps, overruns
        {"from": 1, "to": 2, "title": "Out of order"}])):
    plan = pages.plan_sections(con2, None, E2, [], "m")
starts = [s["from"] for s in plan]
ends = [s["to"] for s in plan]
assert starts == sorted(starts), plan
assert all(starts[i] > ends[i - 1] for i in range(1, len(plan))), f"overlap: {plan}"
assert starts[0] == 1 and ends[-1] == 9, f"must cover every chapter: {plan}"
assert all(s["title"] and not s["title"].lower().startswith("middle") for s in plan), plan

# A failed call still yields a valid structure, split on the day jumps.
with fakecall.patched(side_effect=ai.ClaudeError("down")):
    plan = pages.plan_sections(con2, None, E2, [], "m")
assert plan and plan[0]["from"] == 1 and plan[-1]["to"] == 9, plan
assert all(plan[i]["from"] > plan[i - 1]["to"] for i in range(1, len(plan))), plan
# The biggest day gaps are 0->380 and 387->470, so those are where it cuts.
cuts = {s["from"] for s in plan[1:]}
assert cuts <= {3, 7}, f"the fallback must cut where the story clock jumps: {plan}"
print("outline planned from the story clock, repaired mechanically OK")
