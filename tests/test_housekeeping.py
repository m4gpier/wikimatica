"""A cleanup prunes machinery and never the record (item 7).

**"we need some general backup and data management, prevent databases from
bloating and requiring manual cleanup"** — so this is a policy that can be
seen, adjusted and run, rather than a chore anyone has to remember.

Most of this file is about what a cleanup CANNOT do. The record is what the
author spent months building and what the LLM spent money extracting; the
guarantee is an allowlist rather than a promise, so a future edit that adds
`facts` to a query fails here rather than in someone's world.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

TMP = Path(tempfile.mkdtemp())
db.DB_PATH = TMP / "t.db"
db.init()

from wikimatica import housekeeping as hk

OLD = time.time() - 400 * 86400          # comfortably past every window
NEW = time.time()

con = db.connect()
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1, 1, 'S', 0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1, 1, 'B', 0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 1, 'Ch1', 'text', 'h1')")
con.execute("INSERT INTO entities (id, world_id, name, type, status, created_at) "
            "VALUES (1, 1, 'Kaeli', 'character', 'active', ?)", (NEW,))
for i in range(40):
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement, status, "
                "created_at) VALUES (1, 1, ?, 'canon', ?)", (f"fact {i}", NEW))
con.execute("INSERT INTO relationships (entity_a, entity_b, type) VALUES (1, 1, 'x')")
con.execute("INSERT INTO pages (entity_id, kind, html, generated_at) "
            "VALUES (1, 'prose', '<p>an article</p>', ?)", (NEW,))

# --- machinery, aged past every window -----------------------------------
for i in range(60):
    con.execute("INSERT INTO runs (id, kind, model, world_id, status, created_at) "
                "VALUES (?, 'scan', 'haiku', 1, 'done', ?)", (i + 1, OLD))
    con.execute("INSERT INTO run_events (run_id, label, status, created_at) "
                "VALUES (?, 'x', 'ok', ?)", (i + 1, OLD))
    con.execute("INSERT INTO token_log (run_id, task, model, input_tokens, "
                "output_tokens, created_at) VALUES (?, 'scan', 'haiku', 1, 1, ?)",
                (i + 1, OLD))
# A run still going, and a recent one: neither may be touched.
con.execute("INSERT INTO runs (id, kind, model, world_id, status, created_at) "
            "VALUES (900, 'scan', 'haiku', 1, 'running', ?)", (OLD,))
con.execute("INSERT INTO runs (id, kind, model, world_id, status, created_at) "
            "VALUES (901, 'scan', 'haiku', 1, 'done', ?)", (NEW,))
# Orphans left by past deletions. Foreign keys off to CREATE them, because
# that is exactly what they are: rows the constraint would not allow today,
# left behind by a delete that predates the constraint or bypassed it.
# The pragma is IGNORED inside a transaction, and the inserts above opened
# one — so commit first or the constraint is still live.
con.commit()
con.execute("PRAGMA foreign_keys = OFF")
con.execute("INSERT INTO scene_digests (entity_id, chapter_id, scene_ix, "
            "source_hash, digest) VALUES (999, 1, 0, 'h', 'gone')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (999, 1, 3)")
con.commit()
con.execute("PRAGMA foreign_keys = ON")
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "status, created_at) VALUES (1, 'fact', 1, 'obsolete', 'accepted', ?)",
            (OLD,))
con.execute("INSERT INTO proposals (world_id, target_kind, target_id, action, "
            "status, created_at) VALUES (1, 'fact', 1, 'obsolete', 'pending', ?)",
            (OLD,))
con.commit()


def count(t):
    return con.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]


record_before = {t: count(t) for t in
                 ("facts", "entities", "pages", "chapters", "relationships",
                  "aliases", "worlds", "stories", "works")}

# --- the survey counts without touching ----------------------------------
s = hk.survey(con)
assert s["total"] > 0, "there is stale machinery to find"
by = {i["key"]: i["n"] for i in s["items"]}
assert by["runs"] > 0 and by["token_log"] > 0
assert by["digests"] == 1 and by["mentions"] == 1
assert by["proposals"] == 1, "the settled one only; pending is never counted"
assert count("runs") == 62, "surveying must not delete anything"
# Every item explains itself, or the author cannot judge the policy.
assert all(i["why"] for i in s["items"])
print(f"the survey finds {s['total']} prunable rows and removes nothing OK")

# --- the guard is the guarantee ------------------------------------------
for t in sorted(hk.PROTECTED):
    try:
        hk._guard(t)
        raise SystemExit(f"{t} passed the guard — the record is prunable!")
    except ValueError:
        pass
assert not (hk.PRUNABLE & hk.PROTECTED), \
    "no table may be both prunable and protected"
for t in ("facts", "entities", "pages", "relationships", "chapters", "events"):
    assert t not in hk.PRUNABLE, f"{t} must never be prunable"
try:
    hk._guard("some_table_nobody_declared")
    raise SystemExit("an undeclared table passed the guard")
except ValueError:
    pass
print("the record cannot reach the delete path, by allowlist OK")

# --- the cleanup ----------------------------------------------------------
r = hk.prune(con)
assert r["safety"], "a cleanup takes a snapshot first, claim or no claim"
assert r["removed"].get("runs", 0) > 0
assert r["removed"].get("run_events", 0) > 0
assert r["removed"].get("token_log", 0) > 0

# THE RECORD IS EXACTLY AS IT WAS.
for t, n in record_before.items():
    assert count(t) == n, f"a cleanup changed {t}: {n} -> {count(t)}"
print("every record table is byte-for-byte untouched OK")

# The floor and the exclusions held.
assert count("runs") >= hk.POLICY["prune_runs_min"], \
    "the most recent runs survive however old they are"
assert con.execute("SELECT 1 FROM runs WHERE id = 900").fetchone(), \
    "a RUNNING run must never be pruned"
assert con.execute("SELECT 1 FROM runs WHERE id = 901").fetchone(), \
    "nor a recent one"
assert con.execute(
    "SELECT COUNT(*) c FROM proposals WHERE status = 'pending'").fetchone()["c"] == 1, \
    "a pending proposal is still waiting on the author and must survive"
assert count("scene_digests") == 0 and count("mentions") == 0, "orphans go"
print("running, recent and pending things all survive OK")

# --- a second run finds nothing left --------------------------------------
again = hk.prune(con)
assert not again["removed"].get("runs"), "a cleanup is idempotent"
print("running it twice removes nothing further OK")

# --- the policy is a real, adjustable setting ----------------------------
for key in hk.POLICY:
    assert key in db.DEFAULT_SETTINGS, \
        f"{key} must be a real setting, or it cannot be seen or adjusted"
db.set_setting(con, "prune_runs_days", "1")
con.commit()
assert hk.policy(con)["prune_runs_days"] == 1, "a changed policy must apply"
db.set_setting(con, "prune_runs_days", "not a number")
con.commit()
assert hk.policy(con)["prune_runs_days"] == hk.POLICY["prune_runs_days"], \
    "a nonsense value falls back to the default rather than crashing"
print("the policy is visible, adjustable, and safe against nonsense OK")

print("test_housekeeping OK")
