"""Model Lab: each model's recorded work, read back without a call."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db                                   # noqa: E402

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"

from wikimatica import web, themes, profiles, lab            # noqa: E402
import wikimatica.routers.library as lib_routes              # noqa: E402

web.PORTRAITS_DIR = TMP / "portraits"
web.EXPORT_DIR = TMP / "export"
lib_routes.MANUSCRIPTS_DIR = TMP / "manuscripts"
lib_routes.MANUSCRIPTS_DIR.mkdir()
themes.USER_DIR = TMP / "themes"
profiles.USER_DIR = TMP / "profiles"

from fastapi.testclient import TestClient                    # noqa: E402
from wikimatica.app import app                               # noqa: E402

c = TestClient(app)
c.get("/")
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord, sub, timeline) "
            "VALUES (1, 1, 'Main', 1, '', 'main')")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 1)")
for k in range(1, 5):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?,1,?,?,?,?)", (k, k, "c", "t", f"h{k}"))
con.commit()
assert lab.models(con, 1) == []
assert "No model has worked on this world yet." in c.get("/world/1/lab").text

now = time.time()


def call(model, task, chapter, out, secs, attempt=1):
    con.execute(
        "INSERT INTO token_log (task, model, world_id, chapter_id, "
        "input_tokens, output_tokens, attempt, seconds, created_at) "
        "VALUES (?,?,1,?,?,?,?,?,?)",
        (task, model, chapter, 1000, out, attempt, secs, now))


# `fast` reads two chapters in 20s each; one call was asked again.
call("fast", "extract", 1, 100, 20)
call("fast", "extract", 2, 100, 20)
call("fast", "citation-check", 2, 50, 10, attempt=2)
# `slow` reads one chapter in 100s.
call("slow", "extract", 1, 100, 100)
con.execute("INSERT INTO entities (id, world_id, type, name, status, origin, "
            "model) VALUES (1, 1, 'character', 'Ada', 'canon', 'ai', 'fast')")
for fid, status, conf in ((1, "canon", 0.8), (2, "provisional", 0.4),
                          (3, "obsolete", 0.2)):
    con.execute("INSERT INTO facts (id, entity_id, statement, status, origin, "
                "model, confidence) VALUES (?,1,?,?,'ai','fast',?)",
                (fid, f"fact {fid}", status, conf))
# His own fact is nobody's output.
con.execute("INSERT INTO facts (id, entity_id, statement, status, origin, "
            "model) VALUES (4, 1, 'mine', 'canon', 'author', 'fast')")
con.execute("INSERT INTO instrument_events (kind, target_kind, target_id, "
            "created_at) VALUES ('corrected', 'fact', 2, ?)", (now,))
con.commit()

rows = {m["model"]: m for m in lab.models(con, 1)}
f, s = rows["fast"], rows["slow"]
assert (f["calls"], f["reasks"], f["reask_pct"]) == (3, 1, 33), f
assert f["chapters"] == 2 and f["per_chapter"] == "20s", f
assert f["whole_book"] == "80s", f["whole_book"]     # 20s x 4 chapters
assert f["speed"] == 5.0, f["speed"]                 # 250 tokens in 50s
facts = next(k for k in f["kinds"] if k["key"] == "facts")
assert (facts["total"], facts["canon"], facts["provisional"],
        facts["obsolete"]) == (3, 1, 1, 1), facts
assert f["made"] == 4 and f["kept"] == 2 and f["removed"] == 1, f
assert f["corrected"] == 1
assert s["per_chapter"] == "2 min" and s["made"] == 0, s
assert list(rows) == ["fast", "slow"], "busiest model first"
print("the lab reads speed, re-asks and outcomes per model OK")

page = c.get("/world/1/lab").text
for said in ("Model Lab", "2 models", "1 · 33%", "Whole book", "80s",
             "1 kept · 1 waiting · 1 removed", "Corrected by hand"):
    assert said in page, said
print("and every figure it computes is on the screen OK")
print("all lab tests passed")
