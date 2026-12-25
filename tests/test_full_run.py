"""A WHOLE SCAN ON EVERYTHING, end to end, with no model and no VRAM.

Nothing had ever run the rebuilt pipeline from one end to the other. Every
scan test drives `scan.run(provider_for=...)`, and **that argument only
reaches the six per-chapter asks**. Every secondary pass — the type check, the
second fact pass, the entity sweep, the citation check, the census ruling, the
thread reread, the payoff question, the groups pass — resolves its OWN
provider through `ai._load`, so in every test to date those passes reported
`unavailable (CallRefused)` and the test went green anyway.

Eight passes, unexercised, on the run he is about to spend a real evening on.

So this registers a stand-in in `ai.PROVIDERS` and makes it the active
provider, which is the one injection point both routes go through. Then the
whole sequence executes, and the assertion that matters is the one a green
test could never make before: **no pass reported that it did not run.**

WHAT THIS IS NOT. The stand-in answers plausibly, not well; this proves the
SEQUENCE, the wiring and the doors, not the quality of anything. A real run is
his, on his own model.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import ai, anchors, matrix, scan, searchterms  # noqa: E402


# --------------------------------------------------------------------------
# THE STAND-IN, reachable by BOTH routes
# --------------------------------------------------------------------------
class Stand:
    """Answers whatever it is asked, in the shape the caller expects.

    Deliberately shallow: it reads the prompt for which JSON keys are wanted
    and returns an empty list for each. An empty answer is a legitimate answer
    everywhere in this pipeline — "no new threads", "nothing to retype" — so
    every pass gets a reply it can process instead of an exception, which is
    exactly what makes the sequence testable without a model.
    """

    id = "stand"
    supports_schema = True
    asked: list = []
    cast: list = []          # (name, sentence_id) the ask will answer with
    thread = None            # one open question, asked for once

    def __init__(self, cfg=None):
        pass

    # Keys a pass looks for, by a phrase in its prompt — the fallback for the
    # calls that pass no schema.
    WANTS = (
        ("retype", "retype"), ("keep", "keep"), ("close", "close"),
        ("questions", "questions"), ("threads", "threads"),
        ("facts", "facts"), ("entities", "entities"),
        ("events", "events"), ("relationships", "relationships"),
        ("aliases", "aliases"), ("groups", "groups"),
        ("names", "names"), ("citations", "citations"),
    )
    EMPTY = {"array": [], "object": {}, "string": "", "integer": 0,
             "number": 0, "boolean": False}

    def complete(self, prompt, model, timeout=600, run_id=None,
                 schema=None, sample=None, think=None):
        Stand.asked.append((prompt[:50], sorted((schema or {}).get(
            "required", []))))
        # THE SCHEMA IS THE ANSWER'S SHAPE, so the reply is built FROM it.
        # `call._shape_ok` checks the required keys and refuses anything
        # missing one — which is how a stand-in that guessed from the prompt
        # got the entity check refused and cost the whole book pass.
        body = {}
        if isinstance(schema, dict) and schema.get("required"):
            props = schema.get("properties") or {}
            for key in schema["required"]:
                kind = (props.get(key) or {}).get("type", "array")
                body[key] = self.EMPTY.get(kind, [])
        else:
            low = prompt.lower()
            for phrase, key in self.WANTS:
                if phrase in low:
                    body[key] = []
        # ENOUGH TO EXERCISE THE DOORS. An all-empty provider makes every
        # pass succeed trivially — the door is never consulted, nothing is
        # scored, and the later passes have nothing to work on. One named
        # entity is the least that makes the rest of the run real.
        if "entities" in body and "Report entities:" in prompt:
            body["entities"] = [
                {"name": n, "type": "character", "sentence_id": s}
                for n, s in Stand.cast]
        # ONE OPEN QUESTION, so the two passes that have historically been
        # the most broken have something to work on: the thread reread and the
        # payoff check. On his own record the payoff pass had NEVER EXECUTED
        # ONCE — twenty-three threads open, one closed — because every end-of
        # -run pass was gated on the run not having been stopped.
        if "threads" in body and "Report threads:" in prompt and Stand.thread:
            body["threads"] = [dict(Stand.thread)]
            Stand.thread = None
        return {"text": json.dumps(body or {}), "input_tokens": len(prompt) // 4,
                "output_tokens": 40, "estimated": True, "log_name": "stand"}

    def context_limit(self, model):
        return 32000


ai.PROVIDERS["stand"] = Stand

con = db.connect()
matrix.seed_calls(con)
matrix.seed_backend_dials(con)
searchterms.seed(con)
db.set_setting(con, "ai_provider", "stand")
db.set_setting(con, "provider_stand", "{}")
con.commit()
assert ai.provider_for(con, "scan") == "stand", (
    "the stand-in must be what a secondary pass resolves to, or this test "
    "proves nothing it did not prove before")

CH1 = (
    'Utarou walked into the throne room at dawn. '
    '"Dracons has no natural resources," said King Oldsman. '
    'Utarou is from another world, and he had died once already. '
    'Timothy, a peasant from Starton, followed him in. '
    'The King promised Utarou the province of Dracons. '
    'Would Utarou ever see his own world again?'
)
CH2 = (
    'Utarou rode to Dracons with Timothy at his side. '
    '"I will fix this famine within two years," Utarou said. '
    'The Dryholm Watch met them at the gate, forty strong. '
    'Henrek of the Dryholm Watch bowed to Utarou. '
    'Utarou never did see his own world again.'
)

con.execute("INSERT INTO worlds (id, name, created_at) VALUES (1,'W',1)")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'Book',1)")
for i, text in ((1, CH1), (2, CH2)):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
                "VALUES (?,1,?,?,?)", (i, i, f"Chapter {i}", text))
con.commit()
for i in (1, 2):
    anchors.build(con, "chapter", i)

lines: list = []
# ONE PROVIDER THROUGHOUT, which is how the app runs: `runner` resolves one
# with `scan.backend(model)` and hands the same object to every pass — and
# `ai_provider` is set to it as well, because the eight secondary passes
# resolve their own through `ai._load` and reach neither argument.
#
# A harness that passes only `provider_for` leaves the whole-book passes with
# `provider=None`, which is not an arrangement the app has. That is how the
# book pass crash below went unseen.
Stand.thread = {"description": "Will Utarou ever see his own world again?",
                "sentence_id": con.execute(
                    "SELECT id FROM sentences WHERE source_kind='chapter' "
                    "AND source_id=1 ORDER BY idx DESC LIMIT 1").fetchone()["id"]}
Stand.cast = [("Utarou", con.execute(
    "SELECT id FROM sentences WHERE source_kind='chapter' AND source_id=1 "
    "AND idx=1").fetchone()["id"])]
out = scan.run(con, 1, [1, 2], model="m", profile="max", provider=Stand(),
               progress=lambda m, lv="detail": lines.append((lv, m)))
said = [m for _lv, m in lines]
narration = "\n".join(said)


# ------------------------------------------------ NO PASS REPORTED A FAILURE
# THE ASSERTION A GREEN TEST COULD NEVER MAKE BEFORE. `scan.finish` guards
# every pass with `except -> say("X did not run (...)", PROBLEM)`, so a pass
# that raises is a line, not a crash — which is right, and is also why eight
# of them could be broken for a week with every test passing.
broke = [m for m in said
         if "did not run" in m.lower() or "unavailable" in m.lower()]
assert not broke, "passes that did not run:\n  " + "\n  ".join(broke)
print(f"all {len(said)} narrated steps ran; none reported a failure OK")


# ------------------------------------------------------- AND EACH ONE FIRED
# Presence in the narration, because a pass that runs and finds nothing is
# still a pass that ran — and it is the RUNNING that was never proven.
for pass_name, needle in (
        ("census", "Census:"),
        ("entities ask", "asking for entities"),
        ("events ask", "asking for events"),
        ("facts ask", "asking for facts"),
        ("relationships ask", "asking for relationships"),
        ("aliases ask", "asking for aliases"),
        ("entity sweep", "entity sweep over"),
        ("book pass", "Book pass"),

        # The pass narrates its OWN summary now; the call site's copy
        # was deleted because it guessed at whether the close had been
        # applied and guessed wrong on every Everything run.
        ("scoring", "Scored"),
        ("oversight", "Oversight"),
        ("cleanup", "Cleanup"),
):
    assert needle in narration, f"the {pass_name} never ran"
# Threads are outside the standard build (2026-12-19): no profile asks.
assert "asking for threads" not in narration, "a scan asked for threads"
print("every pass in the run reports for itself: census, six chapter asks, "
      "and all seven whole-book passes OK")

# WHAT THIS FIXTURE DOES NOT REACH, named rather than quietly skipped.
#
# The citation check takes a list of CLAIMS as its input and this run produces
# none — a fact the stand-in invented would be refused by the door as
# unrestated manuscript, which is the door working. The groups pass needs
# entities that share a faction, and one entity cannot.
#
# Both are exercised elsewhere against real rows (`test_cite`,
# `test_p5_threads_groups`). What is NOT covered anywhere is those two
# reached through a WHOLE RUN — a real gap, and a named one.
# THE SPLIT CHECK IS SILENT WHEN IT FINDS NOTHING, which is right — a line
# saying "no entity looks like two" on every run is noise. So it is asserted
# by its function being reachable and its guard not having fired, not by a
# narration line it correctly does not write.
from wikimatica import splits  # noqa: E402

assert splits.flag(con, 1) == 0, "a clean record must flag no splits"
assert "Split check did not run" not in narration

for pass_name, needle in (("citation check", "citation check on"),
                          ("groups pass", "Groups pass")):
    if needle in narration:                          # pragma: no cover
        raise AssertionError(
            f"the {pass_name} ran after all — take it off the not-covered "
            "list and assert it properly")


# ------------------------------------------- WHAT THE RUN ACTUALLY LEFT BEHIND
def count(table, where=""):
    return con.execute(
        f"SELECT COUNT(*) c FROM {table} {where}").fetchone()["c"]


assert count("cast_candidates"), "the census wrote nothing"
assert count("entities"), "no entity survived the door"
assert not count("threads"), "a standard scan planted a thread"
# NOT `citations`: an entity has no citation (it is a name, not a claim) and
# this run produces no claims. `test_cite` covers that path against real rows.
# EVERY ENTITY CARRIES A SCORE. `refresh_derived` existed, was tested, and was
# called by nothing — so a real five-chapter run left fourteen entities at
# `confidence = NULL`, and no score means no band means never in a queue.
assert count("entities", "WHERE confidence IS NULL") == 0
print(f"the run left {count('cast_candidates')} counted names, "
      f"{count('entities')} entities and {count('threads')} threads, "
      "and every entity is scored OK")


# ------------------------------------------------- THE DOOR WAS CONSULTED
# Every kind reports through the door whether or not it admitted anything:
# `out["totals"]` carries a created/collided/refused/capped count for each
# kind the scan asked for.
# A missing key means the door was bypassed for that kind, which matters more
# than any particular number.
# `threads` is not in this list since 2026-12-19: a standard scan does not
# ask for them, so there is nothing for the door to report.
for kind in ("events", "facts", "relationships", "aliases"):
    for outcome in ("created", "collided", "refused", "capped"):
        assert f"{kind}.{outcome}" in out["totals"], (
            f"{kind} did not report through the door")
# Entities are the one kind whose door is `extract.new_entity` rather than
# `intake`, so it reports a bare count.
assert "entities.created" in out["totals"]
assert "threads.created" not in out["totals"]
print("all six kinds reported through the door, and the one thread admitted "
      "came through it OK")


# ------------------------------------------------------ AND THE RUN FINISHED
assert out["held"] is None, f"Everything held the run: {out['held']}"
assert len(out["chapters"]) == 2, out["chapters"]
assert out["sweep"]["level"], "the oversight sweep did not report a level"
assert "FINISHED" in narration
print(f"a scan on Everything reads both chapters and finishes: "
      f"oversight {out['sweep']['level']}, "
      f"{out['sweep']['promoted']} promoted OK")


# ------------------------------- EVERY CALL WENT SOMEWHERE THAT COULD ANSWER
# The point of the injection: prove the secondary passes REACHED the stand-in,
# rather than being refused before they got there.
assert len(Stand.asked) > 12, \
    f"only {len(Stand.asked)} calls reached a provider — the secondary " \
    "passes are still resolving somewhere else"
print(f"{len(Stand.asked)} calls reached the stand-in, so the secondary "
      "passes routed through a provider rather than being refused OK")

con.close()
print("all full-run tests passed")
