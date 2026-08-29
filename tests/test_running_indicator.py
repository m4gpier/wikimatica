"""What is running, and what just finished, visible from anywhere (item 4c).

A run outlives the page that launched it. The run modal only exists while you
are standing on that page with it open, so navigating away lost sight of a scan
completely — and NOTHING announced completion, so a finished run was exactly as
silent as a running one.

/running.json is deliberately world-agnostic: the whole point is that it
answers the same from any page, including one belonging to a different world or
to no world at all.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica.app import app

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Monster Girls')")
con.execute("INSERT INTO worlds (id, name) VALUES (2, 'Other World')")
con.commit()

c = TestClient(app)


def add_run(rid, kind, world_id, status, detail=None, started=None,
            finished=None):
    con.execute(
        "INSERT INTO runs (id, kind, model, world_id, status, detail, "
        "created_at, finished_at) VALUES (?, ?, 'haiku', ?, ?, ?, ?, ?)",
        (rid, kind, world_id, status, json.dumps(detail or {}),
         started if started is not None else time.time(), finished))
    con.commit()


def get():
    return c.get("/running.json").json()


# --- nothing happening says so, rather than erroring ----------------------
assert get() == {"runs": [], "finished": []}
print("idle returns empty lists OK")

# --- a running scan is reported, in plain words ---------------------------
add_run(1, "scan", 1, "running", {"done": 3, "total": 14})
r = get()["runs"]
assert len(r) == 1, r
assert r[0]["verb"] == "Scanning", "the author sees a verb, not the table's word"
assert r[0]["world"] == "Monster Girls"
assert (r[0]["done"], r[0]["total"]) == (3, 14)
assert r[0]["href"] == "/world/1/runs/1"
print("a running scan reports verb, world, progress and a way to it OK")

# --- finished runs leave the live list ------------------------------------
for i, status in enumerate(("done", "failed", "stopped", "blocked"), start=2):
    add_run(i, "generate", 1, status)   # no finished_at: pre-column history
assert len(get()["runs"]) == 1, "only status='running' is a live run"
assert get()["finished"] == [], \
    "a run with no finish time is history, not news — announcing it would " \
    "greet every page load with runs that ended weeks ago"
print("finished runs leave the live list OK")

# --- ...and a RECENT finish is announced, at an honest severity -----------
now = time.time()
add_run(20, "scan", 1, "done", {"done": 14, "total": 14}, finished=now - 5)
add_run(21, "generate", 1, "done", {"done": 9, "total": 12, "failed": 3},
        finished=now - 5)
add_run(22, "refine", 1, "failed", {"done": 0, "total": 4}, finished=now - 5)
add_run(23, "scan", 1, "stopped", {"done": 2, "total": 9}, finished=now - 5)
add_run(24, "scan", 1, "done", {"done": 1, "total": 1}, finished=now - 9999)
fin = {x["id"]: x for x in get()["finished"]}
assert set(fin) == {20, 21, 22, 23}, f"only recent finishes are news: {set(fin)}"
assert fin[20]["sev"] == "success"
assert fin[21]["sev"] == "warning", \
    "a partial failure must not hide behind a clean 'done'"
assert fin[22]["sev"] == "error"
assert fin[23]["sev"] == "info", "stopping is a choice, not a failure"
print("a recent finish is announced, at an honest severity OK")

# --- it is world-agnostic, which is the entire point ----------------------
add_run(10, "generate", 2, "running", {"done": 1, "total": 2})
runs = get()["runs"]
assert len(runs) == 2, "a run in another world must still be visible"
assert {x["world"] for x in runs} == {"Monster Girls", "Other World"}
print("runs from every world are reported OK")

# --- a run that has not counted its work yet must not claim "0 of 0" ------
add_run(11, "refine", 1, "running", {"stage": "reading chapters"})
got = [x for x in get()["runs"] if x["id"] == 11][0]
assert got["total"] == 0 and got["stage"] == "reading chapters"
print("a run with no total yet reports its stage instead OK")

# --- a corrupt detail blob must not take the indicator down ---------------
con.execute("UPDATE runs SET detail='{not json' WHERE id=1")
con.commit()
assert c.get("/running.json").status_code == 200, \
    "one bad row must not break the indicator on every page"
print("a corrupt detail blob degrades quietly OK")

# --- the ETA comes from the run's own pace, not the launch guess ----------
add_run(30, "generate", 1, "running", {"done": 10, "total": 50},
        started=time.time() - 100)
got = [x for x in get()["runs"] if x["id"] == 30][0]
# 10 items in 100s with 40 to go is about 400s. Self-correcting, so a run
# that turns out slower than its launch estimate stops repeating a dead
# number at the author.
assert 380 <= got["eta"] <= 420, got["eta"]
assert 95 <= got["elapsed"] <= 115, got["elapsed"]
# Nothing finished yet means nothing can honestly be claimed.
add_run(31, "generate", 1, "running", {"done": 0, "total": 50},
        started=time.time() - 100)
got = [x for x in get()["runs"] if x["id"] == 31][0]
assert "eta" not in got, "an ETA with no completed item is a guess, not a figure"
print("the ETA derives from the run's own pace OK")

# --- what it is working on right now, carried out of the run modal --------
add_run(32, "refine", 1, "running",
        {"done": 1, "total": 47,
         "current": ["A Woman Called Hope", "A Fantasy World", "a third"]})
got = [x for x in get()["runs"] if x["id"] == 32][0]
assert got["current"][:1] == ["A Woman Called Hope"]
assert len(got["current"]) <= 2, "a corner chip shows a couple, not a whole log"
print("the current item is carried onto the indicator OK")

# --- STACKING: several at once, each reported separately ------------------
live = get()["runs"]
assert len(live) >= 4, "concurrent runs must all be reported, not just one"
assert len({x["id"] for x in live}) == len(live), "no duplicates"
print("concurrent runs all report, ready to stack OK")

# --- the indicator ships on every page, and knows item 4's vocabulary ----
page = c.get("/settings").text
assert 'id="wm-running"' in page, "the indicator must exist on every page"
assert "/running.json" in page, "...and know where to poll"
assert "wmRunningPoke" in page, "...and be wakeable when a run launches"
assert '"blocked"' in page and '"tone"' in page, \
    "severities are handed down from notify.py, not re-typed in JS"
print("the indicator ships on every page OK")

# --- ONE flash renderer, not two -----------------------------------------
# base.html carried two: 4a migrated the first to the shared component and
# left the second, so every message rendered twice — once as a notice and
# once as a bespoke card with a hardcoded tick that lied about severity.
marked = c.get("/world/1/queue?msg=ZZUNIQUEZZ").text
assert marked.count("ZZUNIQUEZZ") == 1, \
    f"the message renders {marked.count('ZZUNIQUEZZ')} times, not once"
print("a flash renders exactly once OK")

# --- JS can put a notice in the same stack (his ask, 2026-08-29) ----------
# Async actions never navigate, so they cannot carry a `?msg=` flash. They
# used to report by overwriting a button's own label, which vanished on the
# next reload and was invisible if the button had scrolled away — which is why
# starting Ollama successfully said nothing at all.
page = c.get("/settings").text
assert 'id="wm-stack"' in page, "one stack holds every notification"
assert 'id="wm-toasts"' in page and 'id="wm-running"' in page, \
    "two lanes: the poller re-renders its own wholesale and must not wipe a toast"
assert "window.wmNotify" in page, "JS needs a way into the stack"
for tmpl in ("/settings", "/setup"):
    assert "wmNotify(" in c.get(tmpl).text, f"{tmpl} should use it"
print("the shared stack accepts notices from JS OK")


# --- an install-wide run list, reachable without picking a world first ----
# The all-worlds list already existed behind ?all=1 on a world's own runs
# page, which meant you could only look across worlds by first being inside
# one of them. Runs belong to the INSTALL, not to a world — the indicator
# above is world-agnostic for the same reason.
r = c.get("/runs")
assert r.status_code == 200
assert "every world" in r.text, "the system list is not scoped to a world"
assert "<th>World</th>" in r.text, "so each row has to say which world"
assert "this world only" not in r.text, \
    "there is no 'this world' to go back to from the system list"
# Both worlds' runs appear, which a world-scoped list could not show.
assert "Monster Girls" in r.text and "Other World" in r.text
# It is in the System menu, beside the call logs.
assert 'href="/runs"' in r.text
# Run 1's detail was corrupted above, and this page renders every run: one
# unreadable row must not take down the list an author opens BECAUSE
# something went wrong.
assert "500" not in str(r.status_code)
# The per-world list still works, and a bad world is still a 404.
assert c.get("/world/1/runs").status_code == 200
assert c.get("/world/1/runs?all=1").status_code == 200
assert c.get("/world/99999/runs").status_code == 404
print("an install-wide run list sits in the System menu OK")

print("test_running_indicator OK")
