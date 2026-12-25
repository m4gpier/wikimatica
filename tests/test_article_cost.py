"""What an article COSTS, and what it is allowed to know.

Measured on his two real generates, 2026-09-03:

    run 8   18 calls  269s   section-verify x14  = 62% of output tokens
    run 9   10 calls  192s   section-verify x6   = 45%

Three things came out of that, and this pins them.

1. THE LINT RETRY FIRED ON EVERY ARTICLE AND FIXED NOTHING. It rewrites the
   WHOLE article, and on both runs it fired for one advisory rule — a History
   subheading that named no stretch — spent as much output as the article
   itself (1,543 and 2,604 tokens), and FAILED: the flag reads "page failed
   lint after retry" on each. His ruling on that rule the same day was that
   named headings are "encouraged" and not enforced, so the prompt asks, the
   linter notes it, and nobody pays a rewrite for it.

2. EVENTS WERE GATHERED AND NEVER SENT. `_entity_context` has fetched them
   since it was written and `PROSE_PROMPT` had no slot: 137 recorded events in
   Henrek's chapters reached the gatherer and stopped. Facts say what is TRUE;
   events say what HAPPENED, which is the spine an article about a life hangs
   on.

3. THE DEPTH LADDER WAS UNREACHABLE. `call_depth` — quick/planned/researched/
   checked, 1/2/3/3+N calls — resolved from the PROFILE alone, so the entity
   page could ask for a longer article and never a cheaper one.
"""
import inspect
import re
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

import wikimatica.web as web  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import call_depth, linter, pages, runner  # noqa: E402

con = db.connect()


# ------------------------------- 1. ONLY PAY FOR WHAT A REWRITE CAN FIX
NAMELESS = ("<h2>History</h2><h3>Ch 3-4</h3><p>He did a thing in Ch 3.</p>"
            "<h3>Ch 5-6</h3><p>He did another in Ch 5.</p>")
found = linter.lint(con, NAMELESS)
assert any("only a chapter range" in v for v in found), found
# IT IS STILL REPORTED — the author should see it.
assert linter.needs_rewrite(found) == [], (
    "a nameless heading must not buy a whole-article rewrite: it did on both "
    "his runs and failed both times")

# ...while a rule a rewrite CAN fix still buys one.
PROSE = "<h2>Overview</h2><p>It is not a sword, but a plough.</p>"
prose_found = linter.lint(con, PROSE)
assert any("not A, but B" in v for v in prose_found), prose_found
assert linter.needs_rewrite(prose_found), \
    "a prose-style violation is exactly what the retry is for"
print("a nameless heading is reported and not charged for; a prose violation "
      "still buys the rewrite OK")

# AND THE MESSAGES CARRY NO HEADING TO COPY. They are quoted back to the model
# in the retry prompt, and both used to end with a heading from his own book —
# the same trap that put an invented section in his Henrek article.
# CHECKED ON THE MESSAGES THEMSELVES, not the source: the comment explaining
# why the example was removed necessarily quotes it, and a check that fires on
# its own documentation is one nobody keeps.
for probe in (NAMELESS,
              "<h2>History</h2><h3>Early days</h3><p>A thing happened.</p>"):
    for msg in linter.lint(con, probe):
        assert "A Woman Called Hope" not in msg, msg
        assert not re.search(r"'[^']*\(Ch [^']*'", msg), (
            "a worked heading inside a message the model is shown during the "
            f"retry is a heading it writes: {msg}")
gen = inspect.getsource(pages.generate_prose)
assert "needs_rewrite(violations)" in gen
assert "_lint_fix_prompt(article, worth_it)" in gen, \
    "the retry must be sent only the violations worth its cost"
print("no lint message shows a heading the model could copy, and the retry is "
      "sent only what it can fix OK")


# ------------------------------------------- 2. EVENTS REACH THE ARTICLE
assert "{events_block}" in pages.PROSE_PROMPT, \
    "the prompt must have somewhere to put what happened"
assert "events_block=" in gen, "and generate_prose must fill it"
# FROM THE ONES ALREADY GATHERED — this is a wiring fix, not a new query.
ctx_src = inspect.getsource(pages._entity_context)
assert '"events"' in ctx_src or "'events'" in ctx_src
assert 'ctx["events"]' in gen, "it sends what the gatherer already had"
# AND A ZERO-EVENT ENTITY SENDS NOTHING RATHER THAN AN EMPTY HEADING.
assert 'if ctx.get("events") else ""' in gen
print("the events the gatherer already had now reach the prompt, and an "
      "entity with none sends no empty section OK")


# --------------------------------------- 3. THE DEPTH LADDER IS REACHABLE
levels = call_depth.offered()
assert [k for k, _c, _b in levels] == list(call_depth.LEVELS)
assert dict((k, c) for k, c, _b in levels)["quick"] == "1 call"
assert "per section" in dict((k, c) for k, c, _b in levels)["checked"], \
    "checked is per SECTION, so its cost is a formula and not a number"

# THE FORM OFFERS IT, and blank still means the profile decides.
tpl = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
       / "entity.html").read_text(encoding="utf-8")
assert 'name="depth"' in tpl and 'name="length"' in tpl, \
    "length and work are two dials and both belong on the screen"
assert 'value=""' in tpl.split('name="depth"')[1][:400], \
    "blank must remain an option: it is how the profile keeps answering"

# THE ROUTE AND THE RUNNER CARRY IT.
from wikimatica.routers import entities as ents  # noqa: E402

route = inspect.getsource(ents.generate_page) if hasattr(
    ents, "generate_page") else ""
if not route:
    route = (Path(__file__).resolve().parent.parent / "wikimatica" / "routers"
             / "entities.py").read_text(encoding="utf-8")
assert "call_depth=depth" in route, "the route must pass his pick on"
assert "call_depth" in inspect.signature(runner.start_generate).parameters
run_src = inspect.getsource(runner._execute_generate)
assert "if call_depth:" in run_src and "_cd.clean(call_depth)" in run_src, \
    "a named level overrides the profile; empty leaves it alone"
print(f"all {len(levels)} depths are offered with their cost, and a pick "
      "overrides the profile while blank leaves it OK")

con.close()
print("all article-cost tests passed")
