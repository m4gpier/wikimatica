"""Refine's screen (plan §18.6 R3), at the route.

  * the four selectors are on the page and drive the quote
  * previewing spends NOTHING — no model is reached by a GET
  * an empty selection refuses to run, rather than falling back to the world
  * the skip is stated on the page, never silent
  * the legacy Refine screen keeps its URL and its function, as the classic
    queue did — retiring a screen by dropping its function is the one thing
    he ruled against
"""
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(errors="replace")

_TMP = Path(tempfile.mkdtemp())
import wikimatica.db as db  # noqa: E402
import _fakecall as fakecall  # noqa: E402
db.DB_PATH = _TMP / "next.db"
import wikimatica.db_next as dn  # noqa: E402
dn.DB_PATH = db.DB_PATH
import wikimatica.web as web  # noqa: E402
web.PORTRAITS_DIR = _TMP / "portraits"
import wikimatica.routers.library as lib_routes  # noqa: E402
lib_routes.MANUSCRIPTS_DIR = _TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)

from starlette.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402

dn.init()
con = dn.connect()
con.executescript("""
INSERT INTO worlds (id, name) VALUES (1, 'Wonderland');
INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Alice');
INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'Book One', 1);
INSERT INTO entities (id, world_id, type, name, entity_state) VALUES
  (1, 1, 'character', 'Anne Liddell', 'active'),
  (2, 1, 'character', 'Bartholomew Hare', 'active');
""")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash, "
            "last_extracted_hash) VALUES (1, 1, 1, 'Anne fell.', 'h', 'h')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text, content_hash, "
            "last_extracted_hash) VALUES (2, 1, 2, 'The hare.', 'NEW', 'old')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES "
            "(1, 1, 9), (1, 2, 4)")
con.execute("INSERT INTO facts (id, entity_id, statement, status, confidence) "
            "VALUES (1, 1, 'Anne is unsure.', 'provisional', 0.2)")
con.commit()
con.close()

c = TestClient(app)

# ------------------------------------------------- the page, and its quote
page = c.get("/world/1/refine/next").text
for control in ('name="doubtful"', 'name="flagged"', 'name="first"',
                'name="entity_ids"', 'name="reread"', 'name="judge"',
                'name="audit"', 'name="authority"', 'name="force"'):
    assert control in page, "the screen is missing %s" % control
print("screen: all four selectors, three modes and the authority are on it OK")

# Nothing selected -> no quote, and it says why rather than quoting the world.
assert "Nothing selected yet" in page
assert "never quietly falls back to the whole world" in page
print("screen: an empty selection is explained, not silently widened OK")

# A selection produces a quote WITHOUT reaching a model.
with fakecall.patched(
           side_effect=AssertionError("previewing must spend nothing")):
    quoted = c.get("/world/1/refine/next",
                   params={"entity_ids": 1, "reread": 1}).text
assert "call" in quoted and "Run refine" in quoted
assert "to re-read the source" in quoted
print("screen: previewing quotes the run and spends nothing OK")

# THE SKIP IS STATED. Ch1 is unchanged and already yielding nothing for Anne...
# it has no facts cited from it, so it is asked; Ch2 has moved, so it is asked.
# Force it and the wording must still be honest either way.
assert "skipped" in quoted or "read unchanged chapters anyway" in quoted
print("screen: what a run will skip is on the page OK")


# ----------------------------------------------------- running it refuses
# An empty selection must not start a run, whatever was posted.
started = []
with patch("wikimatica.runner.start_refine",
           side_effect=lambda *a, **k: started.append(k) or 7):
    r = c.post("/world/1/refine/next", data={"model": "m", "reread": 1})
    assert not started, "an empty selection must never start a run"
    assert r.status_code == 200 and "Nothing was selected" in r.text
    # ...and a real one does, carrying the selection and the mode.
    r = c.post("/world/1/refine/next",
               data={"model": "m", "entity_ids": [1], "judge": 1,
                     "authority": "reversible"})
assert started, "a real selection must start a run"
assert started[0]["selection"]["entities"] == [1]
assert started[0]["mode"] == ("judge",)
assert started[0]["authority"] == "reversible"
print("run: refuses an empty selection, and carries the real one through OK")


# ------------------------------------------- a blank box is not an error
# HIS REPORT: `?first=&last=` returned 422 before the handler ever ran. The
# range fields are OPTIONAL, so a blank one is the normal case, and FastAPI
# cannot coerce "" to an int. Every numeric control on this form is submitted
# blank at some point; each one is checked.
for blanks in ({"first": "", "last": ""},
               {"max_chapters": "", "first": "", "last": "", "authority": ""},
               {"doubtful": "", "flagged": "", "force": "", "reread": "1"},
               {"first": "", "last": "", "judge": "", "audit": ""}):
    r = c.get("/world/1/refine/next", params={**blanks, "entity_ids": 1})
    assert r.status_code == 200, (blanks, r.status_code)
# ...and a nonsense number is a number, not a crash.
assert c.get("/world/1/refine/next",
             params={"first": "abc", "entity_ids": 1}).status_code == 200
print("form: a blank or nonsense number box answers instead of 422ing OK")


# ------------------------------------ THE CAP, THROUGH THE RUNNER
# HIS RUN 9 read 15 chapters where Utarou appears in 47. Complete Recheck
# promises "every chapter, nothing skipped", and `cap or REREAD_CAP` in the
# LAUNCHER turned its 0 back into 15 -- a falsy-zero bug the earlier test
# could not see, because it called `refine.plan` directly and never went
# through `runner.start_refine`. So this goes through the launcher.
import wikimatica.refine as refine_mod  # noqa: E402
import wikimatica.runner as runner_mod  # noqa: E402

capped = {}


def _spy_plan(con_, wid, sel_, **kw):
    capped.update(kw)
    return {"modes": ["reread"], "authority": "queue", "force": kw.get("force"),
            "chapters": [], "pairs": [], "calls": 1, "reread_calls": 1,
            "judge_calls": 0, "skipped": 0,
            "selection": {"entities": 1, "chapters": 0, "threads": 0,
                          "facts": 0, "selectors": [], "empty": False}}


with patch("wikimatica.refine.plan", side_effect=_spy_plan), \
        patch("threading.Thread"):
    runner_mod.start_refine(1, "m", selection={"entities": [1], "chapters": [],
                                               "threads": []},
                            mode=("reread",), cap=0, force=True,
                            confirmed=True)
assert capped["cap"] == 0, \
    "cap=0 means NO CAP; the launcher turned it back into the default"

with patch("wikimatica.refine.plan", side_effect=_spy_plan), \
        patch("threading.Thread"):
    runner_mod.start_refine(1, "m", selection={"entities": [1], "chapters": [],
                                               "threads": []},
                            mode=("reread",), confirmed=True)
assert capped["cap"] == refine_mod.REREAD_CAP, \
    "not asking for a cap must still get the default"
print("cap: 0 means uncapped and None means the default, through the launcher OK")


# ------------------------------------------------- the legacy screen lives
# His ruling on the classic queue, applied here: a screen is retired by having
# its function ported, never by having its URL taken and its function dropped.
old = c.get("/world/1/refine")
assert old.status_code == 200, "the legacy Refine screen must still answer"
assert "Refine pass" in old.text
print("legacy: the old Refine screen keeps its URL and its function OK")

print("\ntest_refine_screen OK")
