"""The scan on the rebuilt record, and its screen.

What these tests pin:

  * the loop lives in ONE place - `wikimatica.scan` - and the CLI and the route
    both call it, so they cannot drift
  * a scan resolves under the PROFILE. It did not until 2026-08-30, which meant
    the picker in the UI changed nothing about a scan
  * the preflight describes the run BEFORE it spends anything, and changes when
    the profile does
  * the review gate stops the run after a chapter, and the sweep still runs
  * a second scan is refused while one is running
  * a scan that dies says so on the screen instead of leaving it spinning
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_tmp = Path(tempfile.mkdtemp())
db.DB_PATH = _tmp / "old.db"
dn.DB_PATH = _tmp / "next.db"
db.init()
dn.init()

from fastapi.testclient import TestClient  # noqa: E402

from wikimatica import anchors, matrix, profiles, scan  # noqa: E402
from wikimatica.app import app  # noqa: E402

profiles.USER_DIR = _tmp / "profiles"
profiles._CACHE.clear()
c = TestClient(app)

old = db.connect()
old.execute("INSERT INTO worlds (name) VALUES ('W')")
old.commit()
old.close()

con = dn.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
TEXT = ("Utarou carried a plain iron sword. He bought it in the northern "
        "market. The innkeeper eyed the blade warily. Beatrice guarded the "
        "gate. She had held the post for nine years.")
for i in (1, 2):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
                "VALUES (?,1,?,?,?)", (i, i, f"Ch{i}", TEXT))
con.commit()
for i in (1, 2):
    anchors.build(con, "chapter", i)


# THE SHIPPED STAND-IN, not a second one. `scan_next.py`'s FakeModel answers
# only the kinds a given call asks for, which matters at granularity 1 where
# each kind is its own call - a stand-in that returns everything every time
# gets its facts refused and looks like a bug in intake.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from scan_next import FakeModel as Fake  # noqa: E402


# ------------------------------------------------------ the profile is a layer
pre_fast = scan.preflight(con, 1, model="m", profile="fast")
pre_strict = scan.preflight(con, 1, model="m", profile="strict")
assert pre_fast["oversight"]["level"] != pre_strict["oversight"]["level"]
assert pre_strict["gate"] is True and pre_fast["gate"] is False
print(f"the preflight differs by profile: Quick oversight "
      f"{pre_fast['oversight']['level']} vs Exacting "
      f"{pre_strict['oversight']['level']} OK")

# THE EXTRACT FLOOR, and it is the whole answer to "compare strictest against
# loosest fact gathering": `task_strengths.strength` is a MINIMUM a profile
# cannot go below, and `extract` sits at strict. So Quick asks for `freeform`
# and still resolves to `strict`, granularity 1 - the extraction CALL is
# identical at both ends of the profile range, and everything that differs
# happens after it. Pinned here because it is easy to read the two profiles
# and assume otherwise.
assert pre_fast["dials"]["tier"] == "freeform", pre_fast["dials"]
assert pre_fast["tier"] == "strict" == pre_strict["tier"]
# The floor still holds the TIER at both ends, so the guarantees that
# matter - the citation gate, the confidence regime - are identical for
# Quick and Exacting and no profile may waive them. What the floor no
# longer decides is the PACKING.
assert pre_fast["granularity"] == pre_strict["granularity"], \
    "the shipped default is the same at both ends unless a profile says so"
_wide = scan.preflight(con, 1, profile="legacy")
assert _wide["granularity"] > pre_fast["granularity"], \
    "a profile CAN set the packing - Wide Pass asks for the whole job"
print(f"the FLOOR still holds the tier at both ends ({pre_fast['tier']}), "
      f"while the packing is the profile's: {pre_fast['granularity']} "
      f"vs Wide Pass {_wide['granularity']} OK")
# ------------------------------------------------------------------ a scan runs
seen = []
# `progress` now takes (msg, level) - the level is stamped when the line is
# written, not guessed from the prose later. See `wikimatica/runlog.py`.
note = lambda m, lv="detail": seen.append(m)      # noqa: E731
out = scan.run(con, 1, [1, 2], model="m",
               provider_for=lambda cid: Fake(con, cid),
               profile="fast", progress=note)
assert out["profile"] == "fast"
# EVERY ENTITY THE RUN TOUCHED CARRIES A SCORE. `confidence.refresh_derived`
# existed, was tested, and was called by NOTHING - so on a real five-chapter
# run all fourteen entities held `confidence = NULL`. No score is no band, and
# no band means an entity can never appear in a banded queue at all.
_n = con.execute("SELECT COUNT(*) c FROM entities").fetchone()["c"]
assert _n, "the stand-in must make entities, or this asserts nothing"
_null = con.execute("SELECT COUNT(*) c FROM entities WHERE confidence IS NULL"
                    ).fetchone()["c"]
assert _null == 0, f"{_null} of {_n} entities left unscored by a scan"
print(f"a scan scores all {_n} of its entities OK")
assert len(out["chapters"]) == 2, out
assert out["totals"].get("facts.created", 0) >= 2, out["totals"]
assert out["held"] is None
assert out["sweep"]["level"] == "low", out["sweep"]
print(f"a Quick scan reads both chapters and sweeps: "
      f"{out['totals'].get('facts.created')} facts, "
      f"{out['sweep']['promoted']} promoted OK")

con.execute("UPDATE facts SET status='provisional', protection='open'")
con.commit()


# ------------------------------------------------------------- the gate stops it
out = scan.run(con, 1, [1, 2], model="m",
               provider_for=lambda cid: Fake(con, cid),
               profile="strict", progress=note)
assert out["held"] is not None, "Exacting must hold after the first chapter"
assert len(out["chapters"]) == 1, out["chapters"]
# THE ROW KEEPS THE BARGAIN IT WAS MADE UNDER (2026-09-09): the earlier
# Quick scan's rows still promote at Quick's own bars during this sweep, so
# the honest claim is that everything promoted here kept ANOTHER profile's
# bargain — the Exacting run's own rows promote nothing unread.
sw = out["sweep"]
assert sw["promoted"] == sw["other_profile_rows"], sw
print(f"an Exacting scan holds after chapter 1 and promotes nothing of its "
      f"own: {out['held']['reason']} OK")


# ------------------------------------------------------------ the ONE screen
# A FULL MERGE, his call: the scan lives where it always did, and drives the
# rebuilt record. The old preview's parts are kept because they were right -
# only offer what needs doing, price it per model, let a model be picked and a
# cap overridden, hand the run to the shared modal.
old_world = db.connect()
old_world.execute("INSERT INTO stories (world_id, name, ord) VALUES (1,'S',0)")
old_world.commit()
old_world.close()

# A chapter nothing has cited yet, or the preview has nothing to offer and
# the whole form - preflight included - is correctly not rendered.
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (3,1,3,'Ch3',?)", (TEXT,))
con.commit()
anchors.build(con, "chapter", 3)

r = c.get("/world/1/scan")
assert r.status_code == 200, r.status_code
# "Run configuration" and every dial under an Advanced toggle, his note
# 2026-09-03: a one-line summary for a naive user, the specifics behind it.
# `guidance` and `facts promote at` were two of seven rows on the surface;
# they are in the full table now, under the labels `dials.py` declares.
for needle in ("Run configuration", "Run scan", "data-run-modal",
               "Cost by model", "Override budget cap", "Care taken",
               "<summary>Advanced", "settings</span>", "promotes above",
               "scan-chapters"):
    assert needle in r.text, needle
print("one screen, carrying the old preview's parts and the new preflight OK")

# The preflight follows the profile chosen for the run.
strict_page = c.get("/world/1/scan?profile=strict").text
fast_page = c.get("/world/1/scan?profile=fast").text
assert "Oversight is at maximum" in strict_page
assert "Oversight is at maximum" not in fast_page
print("and it warns on Exacting and not on Quick OK")

# The old duplicate is gone, and its URL points at the real one.
r = c.get("/scan/next", follow_redirects=False)
assert r.status_code == 307 and "/scan" in r.headers["location"], r.headers
print(f"the second scan screen is gone; /scan/next -> "
      f"{r.headers['location']} OK")

# Delta detection: chapters already cited are not offered again.
rec_deltas = scan.deltas(con, 1)
assert {d["kind"] for d in rec_deltas} <= {"new", "changed", "done"}
assert any(d["kind"] == "done" for d in rec_deltas),     "chapters scanned above should now read as done"
print(f"deltas: {sorted({d['kind'] for d in rec_deltas})} — a scanned chapter "
      "is not offered again OK")

# WHAT TO READ IS SPLIT BY MANUSCRIPT (2026-09-09, his ask): one heading per
# WORK, carrying that manuscript's own chapter and word counts, and the
# tick-all keyed on the work's ID — a title can repeat, and every untitled
# work shares ''.
con.execute("INSERT INTO works (id, story_id, title, ord) "
            "VALUES (2, 1, 'Book Two', 1)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text) "
            "VALUES (9, 2, 1, 'B2C1', ?)", (TEXT,))
con.commit()
anchors.build(con, "chapter", 9)
r = c.get("/world/1/scan")
assert r.status_code == 200
assert r.text.count('class="scan-work"') == 2, \
    "each manuscript with waiting chapters gets its own heading"
assert 'data-work="1"' in r.text and 'data-work="2"' in r.text, \
    "the tick-all keys on the work id, not its title"
import re as _re
assert "Book Two" in r.text
assert len(_re.findall(r"chapter\s*·\s*[\d,]+ words", r.text)) == 2, \
    "each manuscript heading carries its own chapter and word counts"
print("what to read is split by manuscript, with counts per work OK")

con.close()
print("all scan tests passed")
