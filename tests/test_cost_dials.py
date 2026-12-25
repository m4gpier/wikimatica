"""The cost axis (2026-09-04, his rulings): the six cost dials are settable
by a profile, Minimal Calls composes "few calls, full checks", the cheap
budget answer pins batching and the other answers hand it back, the book pass
batches names sharing a chapter, the payoff pass batches questions, and the
reset's `review_skips` sweep respects the kind axis (finding 20's leftover).
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

tmp = Path(tempfile.mkdtemp())
db.DB_PATH = tmp / "t.db"
db.BACKUP_DIR = tmp / "backups"
db.init()

import wikimatica.db_next as db_next

db_next.init()

from wikimatica import call as call_mod
from wikimatica import extract, matrix, profiles, threadcheck

profiles.USER_DIR = Path(tempfile.mkdtemp())

COST_DIALS = ("citation_batch", "sweep_batch", "payoff_batch", "think",
              "empty_reask", "words_per_thread")

# ------------------------------------------- the six dials reach a profile
for name in COST_DIALS:
    assert name in profiles.SETTABLE, f"{name} is not profile-settable"
    assert name in matrix.DIRECT, f"{name} is not a DIRECT dial"
    assert name in matrix.DEFAULTS, f"{name} has no shipped default"
for p in profiles.all_profiles():
    stated = profiles.dials_of(p["key"])
    for name in COST_DIALS:
        assert name in stated, f"{p['key']} says nothing about {name}"
assert profiles.dials_of("max")["think"] == "judgements", \
    "Everything buys thinking on judgements (his ruling, 2026-09-04)"
assert matrix._coerce("payoff_batch", "all") == 0
print("the six cost dials are settable, stated by every profile, and "
      "Everything thinks on judgements OK")

# ------------------------------------------------ Minimal Calls, composed
m = profiles.get("minimal")
assert m and m["name"] == "Minimal Calls" and m["category"] == "focused"
assert m["shape"] == "cross" and "cross" in profiles.SHAPES
d = m["dials"]
# Few calls...
assert d["citation_batch"] == 0 and d["sweep_batch"] == 0 \
    and d["payoff_batch"] == 0, d
assert d["second_pass"] == "off" and d["entity_sweep"] == "off" \
    and d["book_pass"] == "off", "coverage passes are what a call budget " \
    "does without"
# ...full checks.
assert d["entity_check"] == "on" and d["merge_check"] == "evidence"
assert d["citation_check"] == "full" and d["type_check"] == "on"
assert d["weak_facts"] == "hold" and d["census_rule"] == "on"
print("Minimal Calls: batches everything, keeps every check OK")

# ------------------------------------- the budget answer sets batch dials
con = db.connect()
matrix.seed_calls(con)
profiles.answer_first_run(con, "strict", "low")
r = matrix.resolve(con, "extract", profile="medium")
assert r["citation_batch"] == 0 and r["sweep_batch"] == 0 \
    and r["payoff_batch"] == 0, "Keep it cheap pins batching on every profile"
assert r.won["citation_batch"] == "profile", r.won["citation_batch"]
profiles.answer_first_run(con, "strict", "high")
r = matrix.resolve(con, "extract", profile="medium")
assert r["citation_batch"] == 1 and r.won["citation_batch"] == "profile_file", \
    "a later answer CLEARS the pin rather than writing a number"
r = matrix.resolve(con, "extract", profile="minimal")
assert r["citation_batch"] == 0, \
    "clearing hands the dial back to the profile - Minimal Calls stays 0"
left = con.execute("SELECT COUNT(*) n FROM dials WHERE layer='profile' AND "
                   "name IN ('citation_batch','sweep_batch','payoff_batch')"
                   ).fetchone()["n"]
assert left == 0, f"{left} stale batch pins survive a non-cheap answer"
print("the cheap budget pins the batch dials; the other answer clears "
      "the pin OK")

# TWO ANSWERS, TWO OUTCOMES (his ruling, 2026-09-09). Deleting `token` left
# the old middle answer and the fullest one doing the same thing, so the
# middle answer went rather than the fullest being handed an invented spend.
assert {b["key"] for b in profiles.BUDGETS} == {"low", "high"}, \
    "the budget question is two answers with two distinct outcomes"
# The retired "medium" still arrives from an old bookmark or a stale form,
# and lands as the CLEAR it always was rather than being silently ignored.
profiles.answer_first_run(con, "strict", "low")
profiles.answer_first_run(con, "strict", "medium")
r = matrix.resolve(con, "extract", profile="medium")
assert r["citation_batch"] == 1 and r.won["citation_batch"] == "profile_file", \
    "a legacy 'medium' answer must clear the pin, not skip past it"
print("two budget answers; the retired key still clears OK")

# --------------------------------- the book pass batches names by chapter
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',0)")
TEXT = ("The city of Nugenesis stood tall. Men spoke of Nugenesis often. "
        "They loved Nugenesis dearly. A knight named Karvos rode out. "
        "People followed Karvos closely. They cheered for Karvos loudly.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (1,1,1,'C1',?, 'h1')", (TEXT,))
con.commit()

calls = []
real_ask = call_mod.ask


def fake_ask(con2, task, prompt, **kw):
    calls.append({"task": task, "prompt": prompt,
                  "kind": kw.get("call_kind", task)})
    schema = kw.get("schema") or {}
    props = schema.get("properties") or {}
    if "facts" in props:
        return ({"facts": [
            {"entity": "Nugenesis", "statement": "Nugenesis is the world."},
            {"entity": "Karvos", "statement": "Karvos is a knight."},
        ]}, None, {})
    return ({k: [] for k in props} or {}, None, {})


call_mod.ask = fake_ask
try:
    res = matrix.resolve(con, "extract",
                         run={"entity_check": "off", "sweep_batch": 0})
    got = extract.book_sweep(con, 1, model="m", provider=None, res=res,
                             say=None)
    sweeps = [c for c in calls if c["kind"] == "book-sweep"]
    assert len(sweeps) == 1, [c["kind"] for c in calls]
    assert "The names:" in sweeps[0]["prompt"]
    assert "Nugenesis" in sweeps[0]["prompt"] and "Karvos" in sweeps[0]["prompt"]
    assert got["asked"] == 2 and got["created"] == 2, got

    # At 1 the pass is exactly the old one-name-one-call shape.
    con.execute("DELETE FROM entities")
    con.execute("DELETE FROM cast_candidates")
    con.commit()
    calls.clear()
    res = matrix.resolve(con, "extract",
                         run={"entity_check": "off", "sweep_batch": 1})
    extract.book_sweep(con, 1, model="m", provider=None, res=res, say=None)
    sweeps = [c for c in calls if c["kind"] == "book-sweep"]
    assert len(sweeps) == 2, [c["kind"] for c in calls]
    assert all("The names:" not in c["prompt"] for c in sweeps)
finally:
    call_mod.ask = real_ask
print("the book pass shares one call across names whose best chapter is "
      "the same chapter, and sweep_batch 1 keeps the old shape OK")

# ---------------------------------------- the payoff pass batches questions
con.execute("INSERT INTO threads (id, story_id, description, thread_state) "
            "VALUES (11, 1, 'Where did Karvos go?', 'open')")
con.execute("INSERT INTO threads (id, story_id, description, thread_state) "
            "VALUES (12, 1, 'Who rules Nugenesis?', 'open')")
con.commit()

real_cands = threadcheck.payoff_candidates
real_later = threadcheck._later_chapters
threadcheck.payoff_candidates = lambda con2, tid, soon=None, before=False: [
    {"ordinal": 5, "chapter_id": 1, "sentence_id": None,
     "text": "He returned home.", "kind": "event"}]
threadcheck._later_chapters = lambda con2, tid: threadcheck.PAYOFF_MIN_LATER


def payoff_ask(con2, task, prompt, **kw):
    calls.append({"task": task, "prompt": prompt,
                  "kind": kw.get("call_kind", task)})
    props = (kw.get("schema") or {}).get("properties") or {}
    if "answers" in props:
        # Question 2's line number belongs to nobody: dropped, not misfiled.
        return ({"answers": [
            {"question": 1, "answered": True, "by": [1],
             "answer": "Karvos returned home."},
            {"question": 2, "answered": True, "by": [9], "answer": "bad"},
        ]}, None, {})
    return ({"answered": True, "by": [1], "answer": "single."}, None, {})


calls.clear()
call_mod.ask = payoff_ask
try:
    out = threadcheck.check_payoff(con, [11, 12], world_id=1,
                                   run={"payoff_batch": 0})
    payoffs = [c for c in calls if c["kind"] == "payoff"]
    assert len(payoffs) == 1, [c["kind"] for c in calls]
    assert "--- QUESTION 1" in payoffs[0]["prompt"] \
        and "--- QUESTION 2" in payoffs[0]["prompt"]
    assert out["asked"] == 2 and out["proposed"] == 1, out
    made = con.execute("SELECT target_id, proposed FROM proposals WHERE "
                       "target_kind='thread'").fetchall()
    assert len(made) == 1 and made[0]["target_id"] == 11, \
        [dict(r) for r in made]
    assert json.loads(made[0]["proposed"])["thread_state"] == "paid_off"

    # At 1, one question per call - the shape the pass was built with.
    con.execute("DELETE FROM proposals")
    con.commit()
    calls.clear()
    out = threadcheck.check_payoff(con, [11, 12], world_id=1,
                                   run={"payoff_batch": 1})
    payoffs = [c for c in calls if c["kind"] == "payoff"]
    assert len(payoffs) == 2, [c["kind"] for c in calls]
    assert all("--- QUESTION" not in c["prompt"] for c in payoffs)
    assert out["asked"] == 2 and out["proposed"] == 2, out
finally:
    call_mod.ask = real_ask
    threadcheck.payoff_candidates = real_cands
    threadcheck._later_chapters = real_later
print("the payoff pass batches questions on payoff_batch 0, checks each "
      "answer against its own lines, and keeps the single shape at 1 OK")

# ------------------------- the reset's review_skips sweep respects the kind
from wikimatica.routers import library as lib_routes

con.execute("DELETE FROM proposals")
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Other')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (2,2,'S2',0)")
con.execute("INSERT INTO entities (id, world_id, type, name, status) VALUES "
            "(21, 2, 'character', 'Vex', 'active')")
con.execute("INSERT INTO facts (id, entity_id, statement, created_at) VALUES "
            "(500, 21, 'Vex is a scout.', 0)")
con.execute("INSERT INTO events (id, story_id, description, created_at) "
            "VALUES (600, 2, 'Vex left.', 0)")
con.execute("INSERT INTO proposals (id, world_id, target_kind, target_id, "
            "action, proposed, reason, status, created_at) VALUES "
            "(999, 2, 'thread', 1, 'update', '{}', 'r', 'pending', 0)")
# A skip per kind: a live fact, a live event, a live proposal whose id
# matches NO fact, and an orphaned fact skip.
for kind, tid in (("fact", 500), ("event", 600), ("proposal", 999),
                  ("fact", 998)):
    con.execute("INSERT INTO review_skips (target_kind, target_id, "
                "skipped_at) VALUES (?,?,0)", (kind, tid))
con.execute("INSERT INTO entities (id, world_id, type, name, status) VALUES "
            "(31, 1, 'character', 'Karv', 'active')")
con.commit()
lib_routes._wipe_wiki_data(con, 1)
con.commit()
skips = {(r["target_kind"], r["target_id"]) for r in
         con.execute("SELECT target_kind, target_id FROM review_skips")}
assert ("proposal", 999) in skips, \
    "a proposal's skip died because its id was not a FACT id - the " \
    "kind-blind sweep (finding 20's leftover)"
assert ("event", 600) in skips and ("fact", 500) in skips, skips
assert ("fact", 998) not in skips, "the true orphan is the one to sweep"
print("the reset sweeps review_skips per kind: live targets keep their "
      "skips, only true orphans go OK")

print("ALL OK")
