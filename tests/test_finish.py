"""P3b: stopping, partial chapters, and Finish (plan 5.3).

THE MEASURED FAULT. Every end-of-run pass — the book sweep, the thread
reread, the payoff question, the scoring, the oversight sweep, the mechanical
cleanups — was gated on `not out["stopped"]`, and runs 1, 2 and 4 on his
record were all stopped by hand. So **the payoff pass had never executed
once**: twenty-three threads open, one closed, and the pass that closes them
unreachable by construction.

And a stop threw the chapter's remaining work away AND re-asked the kinds it
had already answered next time, so stopping cost twice — once in what was
lost, once in what was paid for again. `chapter_progress` was created in P1
and written by nothing.
"""
import sys
import tempfile
import time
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

from wikimatica import anchors, extract, matrix, runner, scan  # noqa: E402

con = db.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (1,1,1,'Ch 1','Julia crossed the bridge. "
            "She saw the tower at dawn.','hash-one')")
con.commit()
anchors.build(con, "chapter", 1)


# ------------------------------------------- FINISH IS ONE JOB, NOT SIX GATES
assert callable(scan.finish), "the end-of-run passes are a function now"
assert callable(runner.start_finish), "and bookable as a run"
# THE GATES ARE GONE FROM INSIDE IT. A pass reached from Finish runs BECAUSE
# he asked for it; leaving `not stopped` in there would make the button a
# button that does nothing, which is worse than no button.
import inspect  # noqa: E402
_src = inspect.getsource(scan.finish)
assert 'out["stopped"]' not in _src, \
    "a gate on `stopped` inside Finish makes the button do nothing"
for pass_name in ("book_pass", "thread_check", "thread_close", "cleanup",
                  "refresh_derived", "oversight.sweep"):
    assert pass_name in _src, f"{pass_name} did not come across into Finish"
print("the six end-of-run passes are one job, with no gate on being stopped "
      "OK")

# AND `run` STILL CHAINS IT when the scan completes, but not when stopped.
_run_src = inspect.getsource(scan.run)
assert "finish(con, world_id" in _run_src
assert 'if not out["stopped"]:' in _run_src, \
    "a completed scan chains Finish; a stopped one offers it"
print("a completed scan chains Finish and a stopped one does not OK")


# ------------------------------------------------ WHERE A STOPPED CHAPTER GOT TO
extract._mark_done(con, 1, 7, "entities")
extract._mark_done(con, 1, 7, "events")
row = con.execute("SELECT * FROM chapter_progress WHERE chapter_id=1").fetchone()
assert row["kinds_done"] == "entities,events", dict(row)
assert row["state"] == "partial" and row["text_hash"] == "hash-one", dict(row)
assert extract._resume_from(con, 1) == {"entities", "events"}
print("a chapter records each kind as it lands, not at an end a stop never "
      "reaches OK")

# THE TEXT IS THE KEY, NOT THE RUN. A chapter he edited since the stop is a
# different chapter, and resuming into it would file fresh answers against
# prose that has moved.
con.execute("UPDATE chapters SET content_hash='hash-two' WHERE id=1")
con.commit()
assert extract._resume_from(con, 1) == set(), \
    "an edited chapter starts over rather than resuming into moved prose"
con.execute("UPDATE chapters SET content_hash='hash-one' WHERE id=1")
con.commit()
assert extract._resume_from(con, 1) == {"entities", "events"}
print("an edited chapter starts over; an untouched one resumes OK")

# A FINISHED CHAPTER IS NOT RESUMED FROM — there is nothing left to resume,
# and the row is what says it was read whole rather than abandoned.
extract._mark_chapter_done(con, 1, 7)
assert con.execute("SELECT state FROM chapter_progress WHERE chapter_id=1"
                   ).fetchone()["state"] == "done"
assert extract._resume_from(con, 1) == set()
print("a chapter read whole is marked done and never resumed from OK")


# ------------------------------------------------- THE SCAN SKIPS WHAT IS DONE
con.execute("DELETE FROM chapter_progress")
con.execute("INSERT INTO chapter_progress (chapter_id, run_id, kinds_done, "
            "state, text_hash) VALUES (1, 7, 'entities,facts', 'partial', "
            "'hash-one')")
con.commit()

asked: list = []


class _Fake:
    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        # Which kinds this call was asked for, read off the prompt's own
        # lead-in rather than guessed.
        import json as _json
        mine = []
        for line in prompt.splitlines():
            if line.startswith("Now report, from the chapter above:"):
                mine = [k.strip(" .") for k in
                        line.split(":", 1)[1].split(",")]
        asked.extend(mine)
        # An empty but VALID answer for exactly the kinds asked about, so the
        # shape check passes and the door has nothing to admit.
        return {"text": _json.dumps({k: [] for k in mine}),
                "input_tokens": 1, "output_tokens": 1, "estimated": False}


res = matrix.resolve(con, "extract", model="m", profile="max")
# `instrument_events.run_id` references `runs(id)`, so the run has to exist
# before anything logs against it.
con.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
            "created_at) VALUES (8,'scan','m',1,'running','{}',?)",
            (time.time(),))
con.commit()
extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                     provider=_Fake(), run_id=8, profile="max")
assert "entities" not in asked, asked
assert "facts" not in asked, asked
assert "events" in asked, "and the kinds NOT done are still asked for"
print("a rescan resumes at the first kind not done, and re-asks nothing OK")


# --------------------------------------------------- THE BUTTON IS OFFERED
from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)
now = time.time()
for rid, kind, status in ((1, "scan", "stopped"), (2, "scan", "done"),
                          (3, "scan", "failed"), (4, "finish", "done")):
    con.execute("INSERT INTO runs (id, kind, model, world_id, status, "
                "detail, created_at) VALUES (?,?,'m',1,?,'{}',?)",
                (rid, kind, status, now))
con.commit()
offered = {}
for rid in (1, 2, 3, 4):
    page = c.get(f"/world/1/runs/{rid}")
    assert page.status_code == 200, (rid, page.status_code)
    offered[rid] = "FINISH THE BOOK PASSES" in page.text
# A STOPPED OR FAILED SCAN is exactly the run that never reached them.
assert offered[1] and offered[3], offered
# A COMPLETED SCAN ALREADY RAN THEM, so offering again is offering a repeat.
assert not offered[2], offered
# And a Finish run is not itself finishable.
assert not offered[4], offered
print("Finish is offered on a stopped or failed scan and on nothing else OK")

# The route exists and books a run rather than doing the work in the request.
# `app.routes` does not flatten an included router, so the router itself is
# what to ask.
from wikimatica.routers import runs as _runs  # noqa: E402
_names = {r.path for r in _runs.router.routes}
assert "/world/{world_id}/runs/finish" in _names, sorted(_names)
# NOTHING SHADOWS IT, and the reason is worth stating rather than asserting
# vacuously: FastAPI matches in registration order and `{run_id}` is typed, so
# a literal path declared after a parameterised sibling of the SAME shape is a
# 422 rather than a fallthrough. There is no such sibling here —
# `/runs/{run_id}` is a GET and `/runs/{run_id}/stop` has one more segment —
# which is what this check confirms, by shape.
_posts = {r.path for r in _runs.router.routes
          if "POST" in getattr(r, "methods", set())}
_clash = {p for p in _posts
          if p != "/world/{world_id}/runs/finish"
          and len(p.split("/")) == len("/world/{world_id}/runs/finish".split("/"))
          and "{" in p.split("/")[-1]}
assert not _clash, f"a parameterised POST of the same shape would shadow it: {_clash}"
_route_src = inspect.getsource(_runs.finish_run)
assert "start_finish" in _route_src, "it books a run, like everything that spends"
print("the Finish route books a run rather than working inside the request OK")

con.close()
print("all finish tests passed")
