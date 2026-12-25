"""The second look: a pass that judges what a scan produced.

His ask, 2026-08-31: *"a sort of second pass that can go through a set of
chapters or entities, basically the refine behaviour but instead of just adding
it's judging, cutting, removing, considering... a cheap max run using this pre
existing max run as a basis"* — with a dedicated button for the thread arcs.

And his ruling on the shape of it, which is what most of this file pins:
*"various depending on the profile, with overrides available but profiles
setting the default. Max should apply the reversible and queue the destructive.
Quick should destroy everything."*

THE ONE THING THAT MATTERS MOST HERE is that the mechanics NOMINATE and the
model RULES. The first version of `job_entities` retired anything whose name
the manuscript never capitalises, and its own fixture caught it: `The Gate` is
a real place in a book that writes "the gate", so a mechanical retirement
would have taken it. A cue is not a verdict, on the record exactly as at the
door.
"""
import json
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "next.db"
_db_iso.DB_PATH = _TMP
dn.DB_PATH = _TMP
_db_iso.init()
dn.init()

from wikimatica import (anchors, authority, consolidate, matrix,  # noqa: E402
                        profiles, secondlook)

con = dn.connect()
matrix.seed_calls(con)

# Consolidation resolves its own provider from the model selector. Keep that
# path offline too, including when the Claude executable is on PATH.
@contextmanager
def offline_consolidation():
    with patch.object(consolidate, "call_mod") as calls, patch(
            "subprocess.Popen", side_effect=AssertionError("unexpected CLI call")) as process:
        calls.ask.return_value = ({}, None, {})
        yield
        process.assert_not_called()


# THREE CHAPTERS, not two: the payoff check now refuses to ask about a thread
# with less than `PAYOFF_MIN_LATER` chapters after it, because one later
# chapter can almost never settle a question and the call is spent proving it.
# Chapter 3 is filler that shares nothing with the thread, so the answer still
# comes from chapter 2.
CH = {1: ("Beatrice found a sealed letter under the gate. She could not read "
          "it. The ritual was performed at dawn by the guard."),
      2: "Beatrice broke the seal at last. The letter was from her brother.",
      3: "Rain fell on the courtyard all morning."}
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
for i, t in CH.items():
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
                "VALUES (?,1,?,?)", (i, i, t))
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(1,1,'Beatrice','character','canon'),"
            "(2,1,'ritual','concept','canon'),"
            "(3,1,'The Gate','concept','canon')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
            "VALUES (2,1,3),(3,1,2)")
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "thread_state, status) VALUES "
            "(1,1,'Who left the sealed letter?',1,'open','canon')")
con.commit()
for i in CH:
    anchors.build(con, "chapter", i)


class Fake:
    """A model that keeps `The Gate`, drops `ritual`, and reads the payoff."""

    supports_schema = True

    def __init__(self):
        self.calls = 0

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.calls += 1

        def out(t):
            return {"text": t, "input_tokens": 1, "output_tokens": 1,
                    "estimated": False}
        if "answer keep or drop" in prompt:
            return out(json.dumps({"keep": ["The Gate"], "drop": ["ritual"]}))
        if "what KIND of thing" in prompt:
            return out(json.dumps({"types": {"The Gate": "location"}}))
        # THE READER FRAMING, since 2026-09-04. The payoff asks "you are
        # the READER who asked it - reading on, do you now know the
        # answer?" rather than "has the story ANSWERED this question",
        # because a question about what happens to someone is answered
        # by the story showing it, not by a line that proves it.
        if "READER who asked it" in prompt:
            return out(json.dumps({"answered": True, "by": [1],
                                   "answer": "Beatrice's brother left it",
                                   "why": "the letter is opened"}))
        # THE SECOND READING (`payoff_verify`, on for Everything since
        # 2026-09-04): given only the line and the answer, does the line
        # state it and does it settle the question. A yes lets the close
        # land; the refusal path has its own test in `test_thread_shape`.
        if "Read ONLY the line" in prompt:
            return out(json.dumps({"stated": True, "answers": True}))
        if "plot threads someone recorded" in prompt:
            return out(json.dumps({"threads": []}))
        return out("{}")


# --------------------------------- THE PROFILE SETS IT; THE LAUNCH OVERRIDES
for prof, jobs, apply_mode, scope in (
        ("max", set(secondlook.JOBS), "reversible", "world"),
        ("fast", {"entities"}, "all", "chapters"),
        ("strict", set(secondlook.JOBS), "queue", "world")):
    d = secondlook.dials(con, 1, profile=prof)
    assert set(d["jobs"]) == jobs, (prof, d)
    assert d["apply"] == apply_mode, (prof, d)
    assert d["scope"] == scope, (prof, d)
print("every profile answers all three questions for itself OK")

# HIS RULING IN ONE LINE: max applies the reversible, Quick destroys.
assert profiles.get("max")["dials"]["second_look_apply"] == "reversible"
assert profiles.get("fast")["dials"]["second_look_apply"] == "all"

# And a launch override beats the profile, like everything else.
d = secondlook.dials(con, 1, profile="max",
                     overrides={"second_look_apply": "queue",
                                "second_look_jobs": "threads"})
assert d["apply"] == "queue" and d["jobs"] == ["threads"], d
# Junk in an override falls back rather than raising - a stale profile must
# degrade, never crash.
assert secondlook.dials(con, 1, profile="max",
                        overrides={"second_look_apply": "nonsense"}
                        )["apply"] == "queue"
print("a launch override beats the profile, and nonsense degrades OK")


# ------------------------------------------- WHAT EACH LEVEL MAY DO
assert not secondlook.may("queue", "retype")
assert secondlook.may("reversible", "retype")
assert secondlook.may("reversible", "close")
assert not secondlook.may("reversible", "delete"), \
    "a deletion cannot be put back, so `reversible` must not perform one"
assert not secondlook.may("reversible", "merge"), \
    "a merge moves facts and drops a row"
assert secondlook.may("all", "delete") and secondlook.may("all", "merge")
print("`reversible` covers what can be put back, and nothing else OK")


# ------------------------------------------------- THE PASS, END TO END
f = Fake()
with offline_consolidation():
    out = secondlook.run(con, 1, model="m", provider=f, profile="max")
assert set(out["jobs"]) == set(secondlook.JOBS), out["jobs"]

# THE MODEL RULED, and the mechanics only nominated. `ritual` is never
# capitalised and the model agreed it is not a name; `The Gate` is never
# capitalised EITHER - the book writes "the gate" - and the model kept it.
rows = {r["name"]: dict(r) for r in con.execute(
    "SELECT name, type, status FROM entities")}
assert rows["ritual"]["status"] == "obsolete", rows["ritual"]
assert rows["The Gate"]["status"] == "canon", \
    "a real place whose text is lower case must survive the mechanical cue"
assert rows["The Gate"]["type"] == "location", rows["The Gate"]
assert rows["Beatrice"]["status"] == "canon"
# RETIRED, NEVER DELETED: the evidence stays and the row can come back.
assert con.execute("SELECT COUNT(*) c FROM entities").fetchone()["c"] == 3
print("the mechanics nominate and the model rules; a retirement keeps the "
      "row OK")

# The threads job closed the one the book answered.
t = con.execute("SELECT thread_state, resolved_chapter FROM threads "
                "WHERE id=1").fetchone()
assert (t["thread_state"], t["resolved_chapter"]) == ("paid_off", 2), dict(t)
print("the threads job closes what the story answered OK")


# ----------------------------- QUEUE MODE PERFORMS NOTHING AT ALL
con.execute("UPDATE entities SET status='canon', type='concept' WHERE id=2")
con.execute("UPDATE threads SET thread_state='open', resolved_chapter=NULL")
con.execute("DELETE FROM proposals")
con.commit()
with offline_consolidation():
    secondlook.run(con, 1, model="m", provider=Fake(), profile="max",
                   overrides={"second_look_apply": "queue"})
assert con.execute("SELECT status FROM entities WHERE id=2").fetchone()[
    "status"] == "canon", "queue mode must not retire anything"
assert con.execute("SELECT thread_state FROM threads WHERE id=1").fetchone()[
    "thread_state"] == "open"
cards = [dict(r) for r in con.execute(
    "SELECT target_kind, action FROM proposals WHERE status='pending'")]
assert any(c["action"] == "retire" for c in cards), cards
assert any(c["action"] == "update" for c in cards), \
    "the thread payoff must still reach him as a card"
print(f"queue mode writes nothing and files {len(cards)} card(s) instead OK")


# ------------------------------------------------ SCOPE PICKS THE TARGETS
t_all = secondlook.targets(con, 1, "world")
assert len(t_all["entities"]) >= 2 and t_all["chapters"] == [1, 2, 3]
t_ch = secondlook.targets(con, 1, "chapters", chapter_ids=[2])
assert t_ch["chapters"] == [2]
t_ent = secondlook.targets(con, 1, "entities", entity_ids=[1])
assert t_ent["entities"] == [1]
# An empty selection falls back to the world rather than doing nothing
# silently - a run that quietly touched nothing would read as a bug.
assert secondlook.targets(con, 1, "chapters", chapter_ids=[])["chapters"]
print("scope picks the targets, and an empty one falls back to the world OK")


# ----------------------------------------- THE DEDICATED THREADS BUTTON
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app)
page = c.get("/world/1/threads").text
# READ FROM THE DECLARATION, not written out again. The screen used to
# say "REREAD THE THREADS" while the Timeline said "CLOSE ANSWERED
# THREADS" for the same POST (his report, 2026-09-04) - a test that
# spells the label itself is a third place for it to drift.
from wikimatica import secondlook as _sl  # noqa: E402

_threads = _sl.PRESETS["threads"]
assert _threads["label"] in page
assert 'action="/world/1/secondlook/threads"' in page
assert _threads["modal"] in page, "it must run through the shared run modal"
# ...and the address it used to post to still answers, so a bookmark and
# a cached page keep working.
from wikimatica.routers import threads_notes as _tn  # noqa: E402

assert any(getattr(r, "path", "") == "/world/{world_id}/threads/reread"
           for r in _tn.router.routes), (
    "the original address must not simply vanish")
# The screen for the whole pass offers all three choices.
screen = c.get("/world/1/secondlook").text
for probe in ("TAKE A SECOND LOOK", "What it may do without asking",
              "Everything under the bar", "reversible"):
    assert probe in screen, probe
# EVERY PASS IS ONE PRESS ON THIS SCREEN (his ask, 2026-09-04; plan §15
# q.15). Walked off the declaration, not a list written here, so a ninth
# preset cannot quietly miss the page — and each button must go through
# the preset route, which is where the settings live.
for _key, _spec in _sl.PRESETS.items():
    assert _spec["label"] in screen, f"preset {_key!r} is not on the screen"
    assert f'action="/world/1/secondlook/{_key}"' in screen, (
        f"preset {_key!r} does not post to its own route")
    assert _spec["modal"] in screen, (
        f"preset {_key!r} skips the shared run modal")
print("the threads button and the second-look screen are both there OK")

# =====================================================================
# WHAT THE RECORD ALREADY KNEW AND NOTHING READ (2026-08-31, his ask:
# *"consider the when structure and information flow, what could we leverage
# more"*). Four things, measured on his 48-chapter run before they were built.
# =====================================================================

# --------- 1. THE BLIND SPOTS: a chapter read before it could know a name
# The scan reads FORWARD. Chapter 1 was read knowing three entities of the
# eventual 119, chapters 1-5 produced 100 facts against the last five's 70,
# and 104 entity-mentions happened in chapters read before that entity
# existed. The book's heaviest extraction ran under its worst conditions, and
# nothing ever went back.
con.execute("INSERT INTO entities (id, world_id, name, type, status, "
            "created_at) VALUES (4,1,'Templar Adam','character','canon',?)",
            (dn.now() + 1000,))          # learned LONG after chapter 1 was read
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (4,1,7)")
con.commit()
spots = secondlook.blind_spots(con, 1, [1, 2])
assert ("Templar Adam" in [n for _c, _e, n in spots]), spots
# AND NOT ONE THE CHAPTER ALREADY YIELDED A FACT ABOUT: the question would be
# asked and answered with what is already on the record.
assert "Beatrice" not in [n for _c, _e, n in spots], spots
print(f"the blind-spot list finds {len(spots)} (chapter, name) pair(s) a "
      f"chapter could not have known OK")

# ------------------------------- 2. SCOPE: WHAT THE LAST RUN WROTE
# Every row carries `run_id` and `created_at`; nothing used either to scope
# work, though "a cheap max run using this pre existing max run as a basis" is
# his own description of this pass.
con.execute("UPDATE entities SET run_id=77 WHERE id IN (1,2)")
con.execute("UPDATE threads SET run_id=77 WHERE id=1")
con.commit()
t = secondlook.targets(con, 1, "since_last_run")
assert set(t["entities"]) == {1, 2}, t
assert t["threads"] == [1], t
assert "since_last_run" in secondlook.SCOPES
print("the second look can be scoped to what the last run wrote OK")

# --------------------------- 3. THE INSTRUMENT AS A TARGETING MAP
# 312 held, 150 composite, 138 refused, 45 collisions and 12 misfiled on his
# run, each naming the row it happened to - and every pass re-derived its own
# shortlist instead of reading them.
from wikimatica import instrument  # noqa: E402

instrument.log(con, "held", task="extract", target_kind="fact", target_id=41)
instrument.log(con, "composite", task="extract", target_kind="fact", target_id=42)
instrument.log(con, "collision", task="extract", target_kind="entity",
               target_id=2)
con.commit()
assert set(secondlook.troubled(con, 1, "fact")) == {41, 42}
assert secondlook.troubled(con, 1, "entity") == [2]
# A kind nothing went wrong with names nobody.
assert secondlook.troubled(con, 1, "thread") == []
print("the instrument's own record of trouble is a candidate list OK")

# ------------------------- 4. WINDOWS, FROM WHERE THE BOOK MENTIONS THINGS
# His record carried ZERO windows, so `intake.out_of_window`, the roster's
# "not yet in the story" label and the disambiguation cues that read a debut
# were all idle - machinery written, tested, and with nothing to act on.
for ch in range(3, 26):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text, "
                "content_hash, last_extracted_hash) VALUES (?,1,?,'x','h','h')",
                (100 + ch, ch))
con.execute("UPDATE chapters SET content_hash='h', last_extracted_hash='h' "
            "WHERE id IN (1,2)")
# Someone the book only starts naming late, and someone it stops naming early.
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(5,1,'Latecomer','character','canon'),"
            "(6,1,'Earlybird','character','canon')")
for ch in (16, 17, 18):
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (5,?,4)", (100 + ch,))
for ch in (3, 4, 5):
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (6,?,4)", (100 + ch,))
con.commit()

out = secondlook.job_windows(con, 1, [5, 6], apply_mode="queue")
assert out["debut"] == 1 and out["retired"] == 1, out
kinds = {r["action"]: r["target_id"] for r in con.execute(
    "SELECT action, target_id FROM proposals WHERE action IN "
    "('debut','retire_after') AND status='pending'")}
assert kinds.get("debut") == 5 and kinds.get("retire_after") == 6, kinds
# NOTHING APPLIED in queue mode.
assert con.execute("SELECT debut_chapter FROM entities WHERE id=5").fetchone()[
    "debut_chapter"] is None

# Accepting one sets the column, through the same path a click takes.
pid = con.execute("SELECT id FROM proposals WHERE action='debut'").fetchone()["id"]
authority.resolve(con, pid, "accept")
assert con.execute("SELECT debut_chapter FROM entities WHERE id=5").fetchone()[
    "debut_chapter"] == 116
print("a debut and a retirement are proposed from the mention index alone, "
      "and accepting one lands OK")

# A DEBUT MUST BE WORTH SAYING. "First mentioned in chapter 2" is true of
# almost everyone - 58 of 64 entities on his book - and a queue full of that
# is noise. It is only proposed when the name was ABSENT from a real stretch.
assert secondlook.WINDOW_SILENCE >= 5
con.execute("DELETE FROM proposals")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (7,1,'Early','character','canon')")
for ch in (3, 4, 5, 16, 17):
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (7,?,2)", (100 + ch,))
con.commit()
assert secondlook.job_windows(con, 1, [7], apply_mode="queue")["debut"] == 0, \
    "a name the book uses from its third chapter has no debut worth recording"
print("a trivial debut is not proposed at all OK")

# `window` is reversible - two nullable columns, and clearing one puts the
# world back exactly as it was.
assert secondlook.may("reversible", "window")
assert not secondlook.may("queue", "window")
print("setting a window counts as reversible OK")

# ===================== INTERROGATING THE ALIASES (his ask, 2026-08-31) =====
# *"I'd also like an aliases interrogation feature, since there's a lot of bad
# aliases."* Every category below is a real row from his 48-chapter record,
# which is where the taxonomy came from rather than from imagination:
#
#     Utarou Nishimura <- "Aunty Julia"      names somebody else entirely
#     Utarou Nishimura <- "Uteabrhlgho"      a character stumbling over it
#     Henrek ← "the first good man I meet"   a description, not a name
#     Ghaeltifts ← "knife ear" (always)      an epithet marked as reliable
#     Twolia ← "Threelia"                    her SISTER
con.execute("INSERT INTO entities (id, world_id, name, type, status) VALUES "
            "(8,1,'Henrek','character','canon'),"
            "(9,1,'Julia','character','canon')")
con.execute("INSERT INTO aliases (id, entity_id, alias, scope, status, "
            "confidence) VALUES "
            "(1,8,'Hendrek','always','canon',0.5),"          # a misspelling
            "(2,8,'the first good man I meet','always','canon',0.01),"  # junk
            "(3,8,'my liege','always','canon',0.4),"          # an address
            "(4,8,'Aunty Julia','always','canon',0.5),"       # someone else
            "(5,8,'Henreks','always','canon',0.5),"           # a plain plural
            "(6,8,'Hank','always','canon',0.5)")              # a real nickname
con.commit()

# THE CUES ARE MECHANICAL AND FREE, and every one is a nomination.
rows = {r["id"]: dict(r) for r in con.execute(
    "SELECT a.id, a.alias, a.scope, a.confidence, a.entity_id, e.name "
    "FROM aliases a JOIN entities e ON e.id=a.entity_id")}
cues, _s = secondlook.alias_cues(con, 1, rows[1])
assert any("spelled" in c for c in cues), cues
cues, _s = secondlook.alias_cues(con, 1, rows[2])
assert any("phrase, not a name" in c for c in cues), cues
assert any("almost never uses it" in c for c in cues), cues
cues, _s = secondlook.alias_cues(con, 1, rows[3])
assert any("article or a possessive" in c for c in cues), cues
_c, suspect = secondlook.alias_cues(con, 1, rows[4])
assert suspect == "Julia", suspect
print("the mechanical scan names a misspelling, a phrase, an address and a "
      "row that looks like somebody else's OK")


class AliasFake:
    """Rules the way a reader would on exactly those rows."""

    supports_schema = True

    def __init__(self):
        self.calls = 0

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.calls += 1
        import re
        verdicts = {"Hendrek": ("misspelling", ""),
                    "the first good man I meet": ("drop", ""),
                    "my liege": ("situational", ""),
                    "Aunty Julia": ("other", "Julia"),
                    "Hank": ("keep", "")}
        out = []
        for m in re.finditer(r'\[(\d+)\] “([^”]+)”', prompt):
            v, to = verdicts.get(m.group(2), ("keep", ""))
            out.append({"id": int(m.group(1)), "verdict": v,
                        "belongs_to": to, "why": "judged"})
        return {"text": json.dumps({"aliases": out}), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


f = AliasFake()
got = secondlook.job_aliases(con, 1, [8, 9], apply_mode="reversible",
                             model="m", provider=f, profile="max")
# A PLURAL NEVER COSTS A CALL - mechanically certain, the same exemption
# `_absorbs` makes at the door.
assert got["asked"] == 5 and got["looked"] == 6, got
assert f.calls == 1, "one batched call, not one per alias"

after = {r["alias"]: dict(r) for r in con.execute(
    "SELECT a.alias, a.scope, a.misspelling, e.name FROM aliases a "
    "JOIN entities e ON e.id=a.entity_id")}
assert after["Hendrek"]["misspelling"] == 1
assert after["my liege"]["scope"] == "situational"
assert after["Aunty Julia"]["name"] == "Julia", after["Aunty Julia"]
assert after["Hank"]["scope"] == "always" and not after["Hank"]["misspelling"], \
    "`keep` must write nothing at all"
# REVERSIBLE STOPS AT THE DELETION: removing a name is destructive here.
assert "the first good man I meet" in after, "a drop must not have applied"
card = con.execute("SELECT action FROM proposals WHERE target_kind='alias' "
                   "AND action='drop'").fetchone()
assert card, "and it must have reached him as a card"
print("scope, misspelling and reassignment land; a removal waits for him OK")

# A REMOVAL IS A DELETION, and that is a finding rather than a choice: not one
# of the queries that read `aliases` filters on `status`, so a retired alias
# would still show on the page, still steer extraction and still count.
assert not secondlook.may("reversible", "delete")
got = secondlook.job_aliases(con, 1, [8], apply_mode="all", model="m",
                             provider=AliasFake(), profile="fast")
assert "the first good man I meet" not in {
    r["alias"] for r in con.execute("SELECT alias FROM aliases")}
print("on a profile that destroys, the junk name is gone OK")

# And the queued verdicts land through the same path a click takes.
con.execute("INSERT INTO aliases (id, entity_id, alias, scope, status) "
            "VALUES (7,8,'Hendrick','always','canon')")
con.commit()
secondlook.job_aliases(con, 1, [8], apply_mode="queue", model="m",
                       provider=AliasFake(), profile="strict")
for r in con.execute("SELECT id, action FROM proposals WHERE target_kind='alias' "
                     "AND status='pending'"):
    authority.resolve(con, r["id"], "accept")
assert con.execute("SELECT scope FROM aliases WHERE alias='my liege'"
                   ).fetchone()["scope"] == "situational"
print("a queued alias verdict applies through `authority.resolve` OK")

# ============ THE MODEL PICKER, AND HOW IT SENT "groups" TO OLLAMA =========
# From his run: `ClaudeError: HTTP 404: model 'groups' not found`. Two faults,
# both mine, both a whole class rather than a typo.
#
# 1. `ai.model_options(con)` returns a DICT - {groups, scan_default,
#    prose_default, utility_default} - and this screen looped over it directly.
#    Iterating a dict yields its KEYS, so the first option's value was the
#    literal string "groups", and submitting the form sent that as the model.
# 2. `ai.resolve` takes a MODEL and returns (provider, bare model); it is the
#    routing half of a call, not a lookup. Both routes passed it a TASK name,
#    so the runner got a TUPLE where a selector belonged and `parse_selector`
#    died on `.strip()`.
import re as _re  # noqa: E402

_tpl = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates")
for name in sorted(p.name for p in _tpl.glob("*.html")):
    body = (_tpl / name).read_text(encoding="utf-8")
    # A template may read `model_options.groups`, `.scan_default` and so on -
    # what it may not do is iterate the mapping itself.
    for m in _re.finditer(r"for\s+\w+\s+in\s+model_options\s*[%}]", body):
        raise AssertionError(
            f"{name}: iterating `model_options` yields its KEYS - use the "
            f"shared `model_select` macro")
print("no template iterates the model_options mapping OK")

_routers = (Path(__file__).resolve().parent.parent / "wikimatica" / "routers")
for path in sorted(_routers.glob("*.py")):
    body = path.read_text(encoding="utf-8")
    for m in _re.finditer(r"ai\.resolve\(\s*[\"']([^\"']+)[\"']", body):
        raise AssertionError(
            f"{path.name}: `ai.resolve` takes a MODEL and returns a tuple; "
            f"{m.group(1)!r} is a task. Use `ai.utility_model(con)` or the "
            f"selector the picker shows")
print("no route hands `ai.resolve` a task name OK")

# And the screen renders real selectors, whatever is configured.
from fastapi.testclient import TestClient as _TC  # noqa: E402

_c = _TC(app)
_page = _c.get("/world/1/secondlook").text
_values = _re.findall(r'<option value="([^"]*)"', _page)
assert "groups" not in _values, _values[:5]
assert all(v == "" or ":" in v or v for v in _values), _values[:5]
print(f"the picker offers {len(_values)} real model selector(s) OK")

# ================== IT SAYS WHERE IT HAS GOT TO (his report, 2026-08-31) ====
# *"Second look needs better logging, 2 minutes and seen nothing"* — and he was
# right twice over. Every job spoke only when it FINISHED, and `job_facts`
# judges one entity at a time with a call apiece, so a world's worth of them is
# minutes of blank screen. The scan learned this already: "0 of 1 done" for two
# minutes tells him nothing about where the time went.
from wikimatica import consolidate as _consolidate, runlog as _runlog  # noqa: E402

_real_ce = _consolidate.consolidate_entity
_consolidate.consolidate_entity = (
    lambda con, run_id, eid, model, over=False, progress=None, ask=True:
    (progress("checking its facts") if progress else None)
    or {"duplicates": 1 if eid % 5 == 0 else 0})
try:
    for i in range(20, 34):
        con.execute("INSERT INTO entities (id, world_id, name, type, status) "
                    "VALUES (?,1,?,'character','canon')", (i, f"Person {i}"))
        con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                    "VALUES (?,1,3)", (i,))
    con.commit()
    said, bar = [], []
    secondlook.run(con, 1, model="m", provider=Fake(), profile="max",
                   overrides={"second_look_apply": "queue"},
                   progress=lambda m, lv=None: said.append((lv or "detail", m)),
                   on_job=lambda n, d, t: bar.append((n, d, t)))
finally:
    _consolidate.consolidate_entity = _real_ce

heads = [m for lv, m in said if lv == _runlog.HEADLINE]
# EVERY JOB ANNOUNCES ITSELF BEFORE IT WORKS, with what it is working on.
for job in secondlook.JOBS:
    assert any(m.startswith(f"{job} (") and "starting on" in m for m in heads), \
        (job, heads)
    assert any(m.startswith(f"{job} — done in") for m in heads), (job, heads)
# AND THE LONG ONE SAYS WHERE IT HAS GOT TO, at a level the SIMPLE view shows -
# a progress marker filed as `detail` is hidden behind "every step" and leaves
# the screen exactly as blank as it was.
assert any(_re.search(r"\d+ of \d+ entities judged", m)
           for m in heads), heads
assert secondlook.PROGRESS_EVERY <= 20
# THE BAR MOVES: one callback before the first job and one after each.
assert bar[0][1] == 0 and bar[-1][1] == len(secondlook.JOBS), bar
assert len({b[0] for b in bar}) == len(secondlook.JOBS)
print(f"the pass says {len(heads)} headline(s) as it works, and the bar moves "
      f"{len(bar)} times OK")

# THE LEGACY JUDGE GETS A SELECTOR, NOT A BARE MODEL. `consolidate` calls
# `ai.call_json`, which routes from the string it is handed - a bare id with no
# provider prefix goes to whichever provider serves the task, which is the
# misrouting `ai.resolve` exists to prevent.
_seen = {}
_consolidate.consolidate_entity = (
    lambda con, run_id, eid, model, over=False, progress=None, ask=True:
    _seen.setdefault("model", model) and {} or {})
try:
    secondlook.job_facts(con, 1, [1], apply_mode="queue", model="bare-id",
                         selector="openai_compat:bare-id", profile="max")
finally:
    _consolidate.consolidate_entity = _real_ce
assert _seen["model"] == "openai_compat:bare-id", _seen
print("the duplicate judge is handed the selector, so it cannot misroute OK")

print("all second-look tests passed")
