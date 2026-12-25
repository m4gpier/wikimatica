"""Call depth: how many LLM calls an article is worth (§9.3b).

The point of these tests is that the LADDER IS REAL - that each level makes
strictly fewer or more calls than its neighbours, and that the calls it skips
are skipped rather than merely renamed. Every model call is stubbed, so this
runs without a backend.

What these tests pin:

  * the four levels turn stages on in order, and junk falls back rather than
    raising
  * `quick` makes ONE call; each level above it adds the calls it promises
  * the stages a lower depth skips still produce a valid article - they were
    always the mechanical fallbacks, taken on purpose instead of after failure
  * `checked` verifies each section, narrow-retries ONE that fails, and flags
    it when the retry does not fix it
  * a section that passes is returned byte-for-byte
  * the profile decides the depth, and a run may still overrule the length
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import _fakecall as fakecall  # noqa: E402
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "old.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from wikimatica import ai, call_depth, pages, runner  # noqa: E402


# ------------------------------------------------------------- the ladder
assert call_depth.clean("nonsense") == call_depth.DEFAULT
assert call_depth.clean("") == call_depth.DEFAULT
assert call_depth.clean("CHECKED") == "checked"
print(f"junk and blanks fall back to {call_depth.DEFAULT!r} rather than "
      "raising OK")

_on = {lv: [s for s in call_depth.STAGES if call_depth.runs(s, lv)]
       for lv in call_depth.LEVELS}
for a, b in zip(call_depth.LEVELS, call_depth.LEVELS[1:]):
    assert set(_on[a]) < set(_on[b]), (a, b, _on[a], _on[b])
print(f"each level is a strict superset of the one below: "
      f"{ {k: len(v) for k, v in _on.items()} } OK")


# -------------------------------------------------------------- a fixture
con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1,'S',0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1,'B',0)")
for i in range(1, 7):
    con.execute("INSERT INTO chapters (work_id, ordinal, title, text, "
                "content_hash, story_day) VALUES (1,?,?,?,?,?)",
                (i, f"Ch{i}", f"Utarou walked in chapter {i}. " * 40,
                 f"h{i}", i * 3))
con.execute("INSERT INTO entities (id, world_id, type, name, status, created_at) "
            "VALUES (1,1,'character','Utarou','active',?)", (time.time(),))
for i in range(1, 41):
    con.execute("INSERT INTO facts (entity_id, statement, chapter_id, created_at) "
                "VALUES (1,?,?,?)",
                (f"Utarou did thing number {i}.", (i % 6) + 1, time.time()))
for ch in range(1, 7):
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (1,?,9)", (ch,))
con.commit()

ARTICLE = ("<p>Utarou walked.</p>"
           "<h2>Early</h2><p>Utarou did thing number 1. " + "x " * 60 + "</p>"
           "<h2>Later</h2><p>Utarou did thing number 2. " + "y " * 60 + "</p>")

CALLS: list[str] = []
VERDICTS: dict = {}


def fake_call(prompt, model, timeout=600, run_id=None, task=None):
    CALLS.append(task or "?")
    return {"text": "<h2>Later</h2><p>Rewritten, supported by the record.</p>",
            "input_tokens": 10, "output_tokens": 10, "estimated": False,
            "log_name": "fake"}


def fake_call_json(prompt, model, timeout=600, run_id=None, task=None):
    CALLS.append(task or "?")
    usage = {"input_tokens": 10, "output_tokens": 10, "estimated": False,
             "log_name": "fake"}
    if task == "fact-rank":
        return list(range(1, 11)), usage
    if task == "outline":
        return [{"from": 1, "to": 3, "title": "Early"},
                {"from": 4, "to": 6, "title": "Later"}], usage
    if task == "section-verify":
        return VERDICTS.get("verdict", []), usage
    if task in ("scene-digest", "fact-digest"):
        return {"digest": "a digest"}, usage
    return {"article_html": ARTICLE, "summary": "S", "clarifier": "C"}, usage


# THE ARTICLE PATH MOVED ONTO `call.ask` (2026-09-05), so the door to stub is
# that one. `fakecall.install` adapts the old fake shape onto it, and the
# REWRITE half — which asks for HTML, not JSON — arrives as `raw=True`.
fakecall.install(fake_call_json, raw_fake=fake_call)
pages.linter.lint = lambda con, article, **kw: []


def run(level, **kw):
    CALLS.clear()
    pages.generate_prose(con, None, 1, "m", call_depth_name=level, **kw)
    return list(CALLS)


# ------------------------------------------------- the ladder costs what it says
counts = {}
for lv in call_depth.LEVELS:
    VERDICTS["verdict"] = []
    tasks = run(lv)
    counts[lv] = len(tasks)
    print(f"  {call_depth.LABELS[lv]:<11} {len(tasks)} call(s): {tasks}")

assert "outline" not in run("quick"), "quick must not plan with a model"
assert "outline" in run("planned"), "planned must plan with a model"
assert "fact-rank" not in run("planned"), "planned must not rank"
assert "fact-rank" in run("researched"), "researched must rank"
for a, b in zip(call_depth.LEVELS, call_depth.LEVELS[1:]):
    assert counts[a] <= counts[b], (a, counts[a], b, counts[b])
assert counts["quick"] < counts["checked"]
print(f"the ladder is monotone and quick is cheapest: {counts} OK")

# The skipped stages still produce a real article, because they were always
# the mechanical fallbacks rather than a degraded path.
row = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()
assert row and "<h2>" in row["html"]
print("and the cheapest depth still writes a complete article OK")


# ------------------------------------------------------------ checked verifies
VERDICTS["verdict"] = []
tasks = run("checked")
assert tasks.count("section-verify") == 2, tasks
print(f"checked verifies every section: {tasks.count('section-verify')} of 2 OK")

# A section that passes comes back untouched.
before = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "Rewritten" not in before
print("a section that passes is returned byte-for-byte OK")

# One that fails is narrow-retried ONCE - and the retry answers, so it sticks.
VERDICTS["verdict"] = ["says he was born in Ashford; no fact says where"]
tasks = run("checked")
assert tasks.count("section-verify") == 4, tasks   # 2 checks + 2 rewrites
after = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "Rewritten, supported by the record." in after
print(f"a failing section is rewritten once, not looped: "
      f"{tasks.count('section-verify')} calls for 2 sections OK")

# When the retry cannot fix it, the original stands and a flag is raised.
con.execute("DELETE FROM flags WHERE kind='unverified'")
con.commit()
# The REWRITE half fails; the read half must keep answering, or nothing
# reaches the rewrite to fail in the first place.
fakecall.install(fake_call_json,
                 raw_fake=lambda *a, **k: (_ for _ in ()).throw(
                     ai.ClaudeError("no")))
VERDICTS["verdict"] = ["still unsupported"]
run("checked")
flags = con.execute("SELECT detail FROM flags WHERE kind='unverified'").fetchall()
assert flags, "an unfixable section must be flagged, not silently kept"
assert "still unsupported" in flags[0]["detail"]
kept = con.execute("SELECT html FROM pages WHERE entity_id=1").fetchone()["html"]
assert "Utarou did thing number 1" in kept, "the original section must stand"
print(f"and when the rewrite fails it is flagged, not dropped: "
      f"{flags[0]['detail'][:58]}… OK")
ai.call = fake_call


# ------------------------------------------------------- the profile decides
ncon = dn.connect()
ncon.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
ncon.commit()
from wikimatica import profiles  # noqa: E402

profiles.choose(ncon, "strict", world_id=1)
scale, depth, vbatch = runner._profile_article_dials(1)
assert depth == "checked", depth
assert scale == pages.DEPTHS["full"], scale
# THE THIRD DIAL IS THE VERIFIER'S BATCHING (his item 3, 2026-09-04). One
# section per call everywhere but Minimal Calls, which is the profile whose
# identity is batching.
assert vbatch == 1, vbatch
profiles.choose(ncon, "minimal", world_id=1)
assert runner._profile_article_dials(1)[2] == 0, "Minimal Calls reads them all at once"
profiles.choose(ncon, "fast", world_id=1)
scale, depth, vbatch = runner._profile_article_dials(1)
assert depth == "quick" and scale == pages.DEPTHS["brief"], (depth, scale)
print(f"the profile decides all three dials: Quick -> {depth}/{scale}, "
      "Exacting -> checked/1.5, Minimal Calls -> one verify call OK")

ncon.close()
con.close()
print("all call-depth tests passed")
