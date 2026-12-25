"""Build wiki: one workflow, and the trust setting that decides where it waits.

The build owns no pipeline: it launches the ordinary scan and generate runs
and decides what comes next. These tests hand it stand-in launchers, so they
check the ORDER and the PAUSES, not the scan.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles                 # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402
from wikimatica import build, publish                        # noqa: E402

c = TestClient(app)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'Ashfall')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
TEXT = ("Mira walked to Dryholm. Mira met Bram at the gate. "
        "Bram greeted Mira. Mira and Bram went in.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (1, 1, 1, 'One', ?, 'h1')", (TEXT,))
for eid, name, kind in ((1, "Mira", "character"), (2, "Bram", "character"),
                        (3, "Dryholm", "location")):
    con.execute("INSERT INTO entities (id, world_id, type, name, status, "
                "entity_state) VALUES (?, 1, ?, ?, 'canon', 'active')",
                (eid, kind, name))
con.commit()


class Stand(build.Hooks):
    """Records what the build launched; every run 'completes' at once."""

    def __init__(self, ends=None):
        self.calls, self.ends = [], dict(ends or {})

    def scan(self, world_id, deltas, model):
        self.calls.append(("scan", len(deltas), model))
        # What a real scan leaves behind: the chapter no longer needs reading.
        k = db.connect()
        k.execute("UPDATE chapters SET last_extracted_hash=content_hash")
        k.commit()
        k.close()
        return 101

    def generate(self, world_id, ids, model):
        self.calls.append(("generate", tuple(ids), model))
        k = db.connect()
        for e in ids:
            k.execute("UPDATE pages SET kind='prose', html=? WHERE entity_id=?",
                      ("<p>" + "A written article with real text. " * 3 + "</p>", e))
        k.commit()
        k.close()
        return 102

    def wait(self, run_id):
        return self.ends.get(run_id, "done")

    def allowed(self, con, model, tokens):
        return True, ""


# ------------------------------------------------------------ the settings
st = build.state(con, 1)
assert st["trust"] == "automatic" and st["status"] == "idle"
assert [k for k, _, _ in build.TRUST] == ["automatic", "exceptions", "stage"]
build.save(con, 1, trust="nonsense", cutoff="x")
st = build.state(con, 1)
assert st["trust"] == "automatic" and st["cutoff"] == build.DEFAULT_CUTOFF
print("three trust settings, Automatic by default, and a bad value is a default OK")

# ------------------------------------------------ AUTOMATIC: start to end
build.save(con, 1, trust="automatic", cutoff=3, model="m")
p = build.plan(con, 1, 3)
assert p["read"] == 1 and p["entities"] == 3 and not p["publish"], p
h = Stand()
out = build.run(1, hooks=h)
assert out["status"] == "done", out
assert [x[0] for x in h.calls] == ["scan", "generate"], h.calls
assert all(x[2] == "m" for x in h.calls), "one model does the whole build"
# Mira is named four times, Bram three, Dryholm once: the cutoff of 3 writes
# two articles and leaves the third as its mechanical article.
assert set(h.calls[1][1]) == {1, 2}, h.calls
kinds = {r["entity_id"]: r["kind"] for r in con.execute(
    "SELECT entity_id, kind FROM pages")}
assert kinds == {1: "prose", 2: "prose", 3: "stub"}, kinds
assert out["runs"] == {"read": 101, "write": 102}
assert "Website off" in out["done"]["publish"]
print("automatic: read, a mechanical article for every entity, then prose "
      "above the cutoff, with one model OK")

# INCREMENTAL: only a written article whose facts moved is rewritten. Three
# new facts on Mira make hers out of date; Bram's is left alone.
import time                                                  # noqa: E402
for i in range(build.UPDATE_AT):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, "
                "created_at) VALUES (1, 1, ?, 'canon', ?)",
                (f"Mira did thing {i}.", time.time() + 60))
con.commit()
if build.article_updates(con, 1) == [1]:
    h = Stand()
    out = build.run(1, hooks=h)
    assert h.calls == [("generate", (1,), "m")], h.calls
    assert "0 written · 1 updated" in out["done"]["write"], out["done"]
    print("a rebuild rewrites the one article whose facts changed OK")
else:
    raise AssertionError(("the outdated article was not found",
                          build.article_updates(con, 1)))
con.execute("DELETE FROM facts WHERE statement LIKE 'Mira did thing%'")
con.commit()

# A second build has nothing to read and nothing to write, and spends nothing.
h = Stand()
out = build.run(1, hooks=h)
assert out["status"] == "done" and h.calls == [], h.calls
print("a build with nothing to do launches nothing OK")

# ------------------------------------------------ BY STAGE: two pauses
con.execute("UPDATE pages SET kind='stub'")
con.execute("UPDATE chapters SET last_extracted_hash=NULL")
con.commit()
publish.save(con, 1, {"enabled": True})
build.save(con, 1, trust="stage")
h = Stand()
out = build.run(1, hooks=h)
assert out["status"] == "paused" and out["resume"] == "write", out
assert [x[0] for x in h.calls] == ["scan"], "nothing is written before the review"
assert con.execute("SELECT COUNT(*) n FROM pages WHERE kind='stub'"
                   ).fetchone()["n"] == 3, "the wiki is whole at the pause"
out = build.run(1, resume=out["resume"], hooks=h)
assert out["status"] == "paused" and out["resume"] == "publish", out
assert out["stage"] == "preview" and out["done"]["verify"] == "Nothing found."
# PREVIEW builds the site beside the published folder, never in it.
assert not (web.EXPORT_DIR / "Ashfall").exists(), "published before the review"
assert (web.EXPORT_DIR / "Ashfall.preview" / "index.html").exists()
assert not (web.EXPORT_DIR / "Ashfall.preview.previous").exists()
out = build.run(1, resume=out["resume"], hooks=h)
assert out["status"] == "done", out
assert (web.EXPORT_DIR / "Ashfall" / "index.html").exists()

# VERIFY always runs; trust decides whether the build waits on what it found.
con.execute("INSERT INTO flags (world_id, kind, detail, entity_id, status) "
            "VALUES (1, 'unverified', 'x', NULL, 'open')")
con.commit()
assert build.problems(con, 1) == [{"label": "Unsupported sections", "n": 1,
                                   "href": "/world/1/health"}]
out = build.run(1, resume="verify", hooks=Stand())
assert out["status"] == "paused" and out["resume"] == "preview", out
assert out["note"] == "Unsupported sections 1"
build.save(con, 1, trust="automatic")
out = build.run(1, resume="verify", hooks=Stand())
assert out["status"] == "done" and out["done"]["verify"] == "Unsupported sections 1"
build.save(con, 1, trust="stage")
con.execute("DELETE FROM flags")
con.commit()
print("verify reports what it finds and preview builds beside the site OK")
print("by stage: pauses after organising and after writing, and publishes "
      "only once continued OK")

# ------------------------------------------------ EXCEPTIONS
con.execute("UPDATE pages SET kind='stub'")
con.commit()
build.save(con, 1, trust="exceptions")
h = Stand()
out = build.run(1, hooks=h)
assert out["status"] == "done", "an empty Queue is no reason to pause"
con.execute("UPDATE pages SET kind='stub'")
con.execute("INSERT INTO entities (id, world_id, type, name, status, "
            "entity_state) VALUES (9, 1, 'character', 'Quill', 'provisional', "
            "'active')")
con.commit()
if build.waiting(con, 1):
    out = build.run(1, hooks=Stand())
    assert out["status"] == "paused" and out["resume"] == "write", out
    assert "Queue" in out["note"]
    print("exceptions: pauses only when the Queue holds something OK")
con.execute("DELETE FROM entities WHERE id=9")
con.execute("DELETE FROM pages WHERE entity_id=9")
con.commit()

# ------------------------------------------------ a stopped run stops it
con.execute("UPDATE pages SET kind='stub'")
con.execute("UPDATE chapters SET last_extracted_hash=NULL")
con.commit()
build.save(con, 1, trust="automatic")
h = Stand(ends={101: "stopped"})
out = build.run(1, hooks=h)
assert out["status"] == "stopped" and out["resume"] == "read", out
assert [x[0] for x in h.calls] == ["scan"], "a stopped scan must not go on to write"
print("a stopped scan ends the build where it stood OK")

# ------------------------------------------------ a real run's own ending
# The stand-in once answered "completed", a word `runs.status` cannot hold, so
# every real build failed on a scan that had finished. This one reads the
# status back from the run's own row.
class Booked(Stand):
    def _book(self, run_id, kind):
        k = db.connect()
        k.execute("INSERT INTO runs (id, kind, model, world_id, status, "
                  "created_at) VALUES (?, ?, 'm', 1, 'done', 0)", (run_id, kind))
        k.commit()
        k.close()
        return run_id

    def scan(self, *a):
        return self._book(super().scan(*a), "scan")

    def generate(self, *a):
        return self._book(super().generate(*a), "generate")

    wait = build.Hooks.wait


con.execute("UPDATE pages SET kind='stub'")
con.execute("UPDATE chapters SET last_extracted_hash=NULL")
con.commit()
h = Booked()
out = build.run(1, hooks=h)
assert out["status"] == "done" and out["note"] == "", out
assert [x[0] for x in h.calls] == ["scan", "generate"], h.calls
print("a build goes on after a run that ended done OK")

# ------------------------------------------------ the screen
r = c.get("/world/1/build")
assert r.status_code == 200, r.status_code
for word in ("Build wiki", "Automatic", "Exceptions", "By stage", "Read",
             "Organise", "Write", "Publish"):
    assert word in r.text, word
r = c.post("/world/1/build/settings", data={"trust": "stage", "cutoff": "7"},
           follow_redirects=False)
assert r.status_code == 303
st = build.state(db.connect(), 1)
assert st["trust"] == "stage" and st["cutoff"] == 7
# `plan.update` in a template is the dict's own method, not the count: the
# screen printed "<built-in method update of dict object>".
assert "built-in method" not in c.get("/world/1/build").text
print("the Build wiki screen renders and saves the trust setting OK")
print("all build tests passed")
