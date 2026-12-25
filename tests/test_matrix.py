"""The selection matrix (wikimatica/matrix.py).

Phase 6 of the LLM rebuild. What these tests pin:

  * precedence is run > entity > model > task > backend > profile, literally
  * a task's tier floor CANNOT be lowered by a profile, only raised by a more
    specific layer - so a mood cannot loosen a destructive call
  * rule settings resolve through a tier; direct settings do not
  * an unassigned task REFUSES, names itself, and does not take the run down
  * every resolution records which layer won each dial, so "why did this call
    behave that way" is a lookup
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import db_next as dn, matrix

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
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO entities (id, world_id, name) VALUES (7,1,'Alice')")
con.commit()

n = matrix.seed_calls(con)
# 24 since `census` joined (P2b, 2026-09-02): what a name IS, twenty at a
# time, from a count Python already did. Same shape and floor as
# `entity-check`, which asks the same question one name at a time and later
# in the run.
# 25 since `durability-check` (2026-09-04, his ruling): lasting truth or a
# moment, asked only about claims the cues nominate. Same shape and floor
# as the two reads above it.
# 29 since the four Search tasks were registered (2026-09-05):
# `pick-facts`, `find-chapters`, `judge-passages` and `headline` all
# reached a model through the legacy door and were in no table, so
# they could not go through `call.ask` at all.
assert n == len(matrix.CALLS) == 29, (n, len(matrix.CALLS))
print(f"seeded {n} calls, all {n} accounted for OK")


# ------------------------------------------- AND EVERY ONE OF THEM ROUTES
# `ai.provider_for` looks a task up in `task_providers`, which is keyed on
# scan | prose | utility. A task with no entry in `TASK_CATEGORY` therefore
# matches nothing and falls through to the ACTIVE backend - so the routing he
# set is ignored for it, and `budget.record` files its spend under the wrong
# provider. Twelve of the twenty-five were in that state until 2026-09-05,
# including every check the rebuild added.
from wikimatica import ai as _ai  # noqa: E402
_uncategorised = [t for t, _b, _f, _n in matrix.CALLS
                  if t not in _ai.TASK_CATEGORY]
assert not _uncategorised, (
    "a registered call with no routing category falls through to the active "
    f"backend and is billed to it: {sorted(_uncategorised)}")
assert set(_ai.TASK_CATEGORY.values()) <= {"scan", "prose", "utility"}, \
    "a category no `task_providers` key names routes nowhere"
print(f"all {len(matrix.CALLS)} calls carry a routing category OK")


# ---------------------------------------------------------------- refusal
try:
    matrix.resolve(con, "some-new-call")
    raise AssertionError("an unregistered task must refuse to run")
except matrix.UnassignedTask as e:
    assert "some-new-call" in str(e), "the refusal must NAME the task"
print("an unassigned task refuses, and names itself OK")

# ...and it does not take the rest of the run with it.
got = matrix.preview(con, ["extract", "some-new-call", "page"])
assert isinstance(got[0], matrix.Resolution)
assert isinstance(got[1], matrix.UnassignedTask)
assert isinstance(got[2], matrix.Resolution), \
    "one unregistered call must not stop the calls after it"
print("preview surfaces the refusal and carries on OK")


# ------------------------------------- a DECLARED task seeds itself if it must
# The refusal is about DECLARATION, not about a row. `app.py` seeds at startup
# inside a try/except, and once every call in the app came through `call.ask`
# (2026-09-05) a failed seed would have cost article generation, consolidation
# and the story clock rather than the rebuild's six calls. A task declared in
# `CALLS` materialises itself; an undeclared one still refuses.
con.execute("DELETE FROM task_strengths")
con.commit()
r = matrix.resolve(con, "page", profile="fast")
assert r.task == "page", r.task
assert con.execute("SELECT COUNT(*) FROM task_strengths").fetchone()[0] \
    == len(matrix.CALLS)
try:
    matrix.resolve(con, "still-not-a-call")
    raise AssertionError("an UNdeclared task must still refuse")
except matrix.UnassignedTask:
    pass
print("a declared task seeds itself; an undeclared one still refuses OK")


# ------------------------------------------------------------- the floor
# `summaries` floors at freeform, so a profile can set anything.
matrix.set_dial(con, "profile", "fast", "tier", "freeform")
r = matrix.resolve(con, "summaries", profile="fast")
assert r.tier == "freeform" and r.won["tier"] == "profile"
print("a low-blast call takes the profile's tier OK")

# `dedup-judge` floors at STRICT. The same Fast profile cannot lower it.
r = matrix.resolve(con, "dedup-judge", profile="fast")
assert r.tier == "strict", f"a destructive call must not be loosened: {r.tier}"
assert "floor" in r.won["tier"], r.won["tier"]
assert r.blast == "destroys"
print("a destructive call keeps its floor against a Fast profile OK")

# A MORE specific layer may still RAISE it. Nothing may lower it.
r = matrix.resolve(con, "summaries", profile="fast", run={"tier": "strict"})
assert r.tier == "strict" and r.won["tier"] == "run"
r = matrix.resolve(con, "dedup-judge", profile="fast", run={"tier": "freeform"})
assert r.tier == "strict", \
    "even a run cannot go below a destructive call's floor"
print("a run raises the tier but cannot go below a floor OK")


# --------------------------------------------------------- precedence walk
# One dial, set at every stored layer, peeled back one at a time.
for layer, scope in (("profile", "fast"), ("backend", "ollama"),
                     ("task", "page"), ("model", "24b"), ("entity", "7")):
    matrix.set_dial(con, layer, scope, "length", f"{layer}-len")

kw = dict(profile="fast", backend="ollama", model="24b", entity_id=7)
r = matrix.resolve(con, "page", run={"length": "run-len"}, **kw)
assert r["length"] == "run-len" and r.won["length"] == "run"

order = ["entity", "model", "task", "backend", "profile"]
for i, expect in enumerate(order):
    r = matrix.resolve(con, "page", **kw)
    assert r.won["length"] == expect, (expect, r.won["length"])
    assert r["length"] == f"{expect}-len"
    con.execute("DELETE FROM dials WHERE layer=? AND name='length'", (expect,))
    con.commit()
# THE SEVENTH LAYER. With every stored dial peeled away, the PROFILE'S OWN FILE
# answers - which is what makes "clear the override" hand a dial back to the
# profile rather than to nothing.
from wikimatica import profiles  # noqa: E402

r = matrix.resolve(con, "page", **kw)
assert r.won["length"] == "profile_file", r.won["length"]
assert r["length"] == profiles.get("fast")["dials"]["length"], r["length"]
print(f"precedence: run > entity > model > task > backend > profile > "
      f"profile file ({r['length']}) OK")

# And with no profile named at all, the shipped default.
r = matrix.resolve(con, "page", backend="ollama", model="24b", entity_id=7)
assert r.won["length"] == "default" and r["length"] == "standard"
print("with no profile in play, the shipped default OK")


# --------------------------------------------- rules vs direct settings
r = matrix.resolve(con, "page", profile="fast")
assert r.won["quote_gate"].startswith("tier:"), \
    "a RULE comes from the profile's table for the resolved tier"
assert r["quote_gate"] == matrix.TIER_TABLE[r.tier]["quote_gate"]
# GRANULARITY LEFT THE TIER TABLE on 2026-08-30. It was welded to tier,
# and `extract` floors at strict, so every profile ran extraction one
# output kind per call - which made the record WORSE, not stricter: a call
# asked only for relationships has nowhere to put a fact but there. It is
# a DIRECT dial now - the shape of a call, not a posture.
#
# THE CLAIM IS THAT IT DOES NOT COME FROM THE TIER, which is what "direct"
# means. It used to also come from `default`, because no profile stated it;
# since plan 11.1 every profile states every dial it may set, so the profile
# file wins — and asserting `default` here would have been asserting that
# the profiles are incomplete.
assert not r.won["granularity"].startswith("tier:"), r.won["granularity"]
assert r["granularity"] == profiles.dials_of("fast")["granularity"]
assert r.won["model"] == "default", \
    "a DIRECT setting does not come from the tier - a tier is a posture, a " \
    "model is a choice, and mixing them is how hardcoded model drift starts"

# A rule can still be overridden by a specific layer.
matrix.set_dial(con, "task", "page", "granularity", 2)
r = matrix.resolve(con, "page", profile="fast")
assert r["granularity"] == 2 and r.won["granularity"] == "task"
assert isinstance(r["granularity"], int), "granularity coerces to a number"
print("rules come from the tier; direct settings do not; both overridable OK")


# ------------------------------------------------------------ the trail
matrix.set_dial(con, "profile", "fast", "oversight", "low")
r = matrix.resolve(con, "extract", profile="fast", run={"tier": "strict"})
matrix.record(con, r, run_id=None, model="24b", profile="fast",
              guards="quote,dedup")
row = con.execute("SELECT * FROM call_resolutions ORDER BY id DESC").fetchone()
assert row["task"] == "extract" and row["tier"] == "strict"
assert "tier=run" in row["winning_layer"], row["winning_layer"]
assert "granularity" in row["dials_json"]
assert row["guards_fired"] == "quote,dedup"
print("a call records what it resolved to, and which layer won each dial OK")

text = r.explain()
assert "tier" in text and "<-" in text
print()
print(r.explain())
print()


# ------------------------------------------------------- the SIBLING trail
# Nine call sites thread the scan's `extract` resolution into a citation
# read, an entity check, a thread check or a durability check — that is where
# the profile and the run are in scope. `call.ask` corrects it rather than
# filing the call under the wrong task, which is what it did until
# 2026-09-05: 1,600 `call_resolutions` rows on his record, every one saying
# `extract`, beside a ledger showing 1,049 citation reads.
matrix.set_dial(con, "task", "citation-check", "granularity", "3")
base = matrix.resolve(con, "extract", profile="fast")
sib = base.sibling(con, "citation-check")
assert sib.task == "citation-check", sib.task
assert sib is not base
# The SAME scopes: a sibling is the same run seen from another task, so a
# profile-layer dial still answers.
assert sib.scopes["profile"] == "fast" == base.scopes["profile"]
# ...and the `task` LAYER now reaches it, which is the half that was dead.
assert sib.get("granularity") == 3, sib.get("granularity")
assert sib.won["granularity"] == "task", sib.won["granularity"]
assert base.get("granularity") != 3, "the task layer leaked across tasks"
# Cached: one resolve per task per run, not one per call.
assert base.sibling(con, "citation-check") is sib
assert base.sibling(con, "extract") is base
# An unregistered task must not kill the call it was correcting.
assert base.sibling(con, "no-such-task") is base
matrix.set_dial(con, "task", "citation-check", "granularity", "")
print("a resolution can be asked for its sibling, and the task layer "
      "reaches it OK")

# AND `call.ask` ACTUALLY DOES IT. Read off the recorded trail rather than
# asserted about in the abstract, because the trail is the thing that was
# wrong.
import wikimatica.call as callmod  # noqa: E402


class _Stub:
    supports_schema = False

    def complete(self, prompt, model, **kw):
        return {"text": '{"pick": 1}', "input_tokens": 1,
                "output_tokens": 1, "log_name": ""}


callmod.ask(con, "citation-check", "which sentence", schema=None,
            provider=_Stub(), res=matrix.resolve(con, "extract",
                                                 profile="fast"))
row = con.execute("SELECT * FROM call_resolutions ORDER BY id DESC").fetchone()
assert row["task"] == "citation-check", \
    f"a citation read was filed as {row['task']!r}"
print("and a call handed the wrong resolution is filed under its OWN task OK")

con.close()
print("all matrix tests passed")
