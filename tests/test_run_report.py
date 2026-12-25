"""A run says what it was FOR and what it actually DID (his note 2026-09-03).

*"Make sure each run clearly states WHAT it achieves and actually DID in its
own dedicated box. Expanding that box: links to articles made, entities made,
etc."*

THE SCREEN WAS SPEAKING ONE RUN KIND'S LANGUAGE FOR ALL OF THEM. His census
run #3 showed `1/1 chapters · 0 in / 0 out · 0 new entities · 0 facts` while
its own log, four lines below, said it had counted 102 names and ruled 4. Four
of those five numbers mean nothing to a census — they are counted off the
per-chapter events a SCAN produces — so the summary read as a run that
achieved nothing, on a run that did exactly what it was asked.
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

from wikimatica import matrix, runner, web  # noqa: E402
from wikimatica.routers import library as lib_routes  # noqa: E402

web.PORTRAITS_DIR = Path(tempfile.mkdtemp())
lib_routes.MANUSCRIPTS_DIR = Path(tempfile.mkdtemp())

con = db.connect()
matrix.seed_calls(con)
NOW = time.time()
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (1,1,1,'x')")
# HIS RUN #3, reconstructed: a census that ruled four names and made nothing
# else at all.
con.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
            "created_at) VALUES (3,'census','haiku',1,'done','{}',?)", (NOW,))
for i, (name, ruling) in enumerate((("Duke", "title"), ("Hmm", "word"),
                                    ("Governer", "title"),
                                    ("Urgh", "word")), 1):
    con.execute(
        "INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
        "ruling, ruled_by, run_id) VALUES (1,?,?,0.9,?, 'model',3)",
        (name, 90 - i, ruling))
# A SCAN beside it, so the box has to say something different.
con.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
            "created_at) VALUES (4,'scan','qwen',1,'done',"
            "'{\"done\":1,\"total\":1}',?)", (NOW,))
con.execute("INSERT INTO entities (id, world_id, name, type, status, run_id) "
            "VALUES (1,1,'Pinklia','character','provisional',4)")
for i in range(12):
    con.execute("INSERT INTO facts (entity_id, statement, status, origin, "
                "run_id) VALUES (1,?,'provisional','ai',4)",
                (f"Pinklia does thing {i}.",))
# A row from ANOTHER run, which must never be credited to this one.
con.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
            "created_at) VALUES (5,'scan','qwen',1,'done','{}',?)", (NOW,))
con.execute("INSERT INTO facts (entity_id, statement, status, origin, run_id) "
            "VALUES (1,'Somebody else did this.','provisional','ai',5)")
con.commit()


# ------------------------------------------------- EVERY KIND SAYS WHAT IT IS
for kind in ("scan", "census", "finish", "generate", "refine", "refine-next",
             "second-look", "rebuild"):
    assert kind in runner.PURPOSE, kind
    line = runner.PURPOSE[kind]
    assert line.endswith(".") and line[0].isupper(), kind
    # IT SAYS WHAT IT DOES FOR HIM, not which module runs it.
    assert "runner" not in line and "_" not in line, kind
print(f"all {len(runner.PURPOSE)} run kinds say what they are for OK")


# ------------------------------------ AND WHAT THIS ONE ACTUALLY PRODUCED
did = runner.achieved(con, 3, 1)
assert "Counts every name" in did["purpose"]
kinds = {k["key"]: k for k in did["kinds"]}
assert set(kinds) == {"cast"}, \
    ("a census makes names ruled and nothing else", kinds)
assert kinds["cast"]["count"] == 4 and did["total"] == 4
assert kinds["cast"]["label"] == "names ruled", kinds["cast"]["label"]
# THE ONES IT RULED, TO CLICK, commonest first.
assert kinds["cast"]["sample"][0]["label"].startswith("Duke")
assert "/cast?q=Duke" in kinds["cast"]["sample"][0]["href"]
print("his census run says it ruled 4 names, and which OK")

did = runner.achieved(con, 4, 1)
assert "Reads your chapters" in did["purpose"]
kinds = {k["key"]: k for k in did["kinds"]}
assert kinds["entities"]["count"] == 1 and kinds["facts"]["count"] == 12
# READ BACK OFF `run_id`, EXACTLY. A report built on "rows created while the
# run happened" would credit this run with the fact run #5 made a moment
# later, which is the whole reason the stamp exists.
assert kinds["facts"]["count"] == 12, "another run's row is not this one's"
assert runner.achieved(con, 5, 1)["kinds"][0]["count"] == 1
# ONE FORM FOR ONE, ANOTHER FOR MANY. "3 entitys" and "4 name ruleds" are
# what appending an s gets you.
assert kinds["entities"]["label"] == "entity"
assert kinds["facts"]["label"] == "facts"
# A COUNT OF EVERYTHING, A HANDFUL TO CLICK. A scan that made 400 facts says
# 400 and shows a few; rendering all of them is a page nobody reads.
assert len(kinds["facts"]["sample"]) == runner.SAMPLE
assert kinds["facts"]["more"] == 12 - runner.SAMPLE
assert kinds["entities"]["sample"][0]["href"] == "/world/1/entity/1"
print("a scan run says what it made, by kind, with a few to open OK")


# --------------------------------------------- AND IT IS ON THE SCREEN
from fastapi.testclient import TestClient  # noqa: E402

from wikimatica.app import app  # noqa: E402

c = TestClient(app)
page = c.get("/world/1/runs/3")
assert page.status_code == 200
body = page.text
assert "Counts every name" in body, "the purpose is on the page"
assert "4 names ruled" in body
assert "More info" in body, "and expanding it is offered"
assert "Duke" in body
# THE SCAN'S OWN TWO NUMBERS ARE NOT SHOWN ON A RUN THAT HAS NONE. They are
# counted off per-chapter events, so on a census they were always going to
# read zero — which is not the same sentence as "this run achieved nothing"
# and was being read as one.
assert "new entities" not in body, \
    "a census must not be summarised in the scan's vocabulary"
#
# SCOPED TO THE SUMMARY ROW, because "chapters" appears in the nav on every
# page in the app and asserting on the whole document would be asserting that
# the sidebar is missing.
_tiles = body.split('<div class="row mono"')[1].split("</div>")[0]
assert "chapters" not in _tiles, \
    "a run with no chapters must not claim a chapter count"
assert "s total" in _tiles, "the time it took is true of every run"
scan_page = c.get("/world/1/runs/4").text
assert "Reads your chapters" in scan_page and "12 facts" in scan_page
assert "Queue →" in scan_page, \
    "a scan PROPOSES; the run page is where he is when he wants to go and rule"
print("the box is on the run page, and a census is not summarised as a scan "
      "OK")


# ------------------------------------------------ A RUN THAT MADE NOTHING
con.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
            "created_at) VALUES (6,'scan','qwen',1,'done','{}',?)", (NOW,))
con.commit()
assert runner.achieved(con, 6, 1)["total"] == 0
empty = c.get("/world/1/runs/6").text
assert "Created" in empty and "0" in empty, \
    "silence is the one thing this box must not answer with"
print("a run that made nothing says so in words OK")

con.close()
print("all run-report tests passed")
