"""Finding 1's two unprotected paths, finally gated (the 2026-08-31 incident).

A merge in the queue mid-scan left the door holding a dangling entity id, and
the crashed connection then held the WAL writer so the run could not even mark
itself failed. Both fixes shipped that day; neither had a test — CLAUDE.md's
own words were "the honest gate, and it is not written". These are the gates:

  * an id resolved at payload build and merged away before the door refuses
    ONE row and the batch lives — never an IntegrityError up the stack
  * a run that dies inside a write transaction still marks itself `failed`,
    because the dead connection is rolled back BEFORE the fresh one writes
"""
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, db_next as dn, intake, matrix, mentions

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# BOTH paths, before anything connects. One database serves both schemas.
import wikimatica.db as _db  # noqa: E402
_db.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
_db.init()            # the runs table and the rest of the old schema
dn.init()
con = dn.connect()
matrix.seed_calls(con)

CH1 = ("Utarou carried a sword into the hall. Barney trained the young "
       "knights. The tower gate stood open.")
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH1,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (2,1,'Barney','character')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,1,1)")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (2,1,1)")
con.commit()
anchors.build(con, "chapter", 1)
s1 = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=1"
                 ).fetchone()["id"]
s2 = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=2"
                 ).fetchone()["id"]

med = matrix.resolve(con, "summaries", run={"tier": "medium"})


# ===================================== a merge in the queue, mid-citation-check
# The payload is built — ids resolved — and only THEN does the chapter spend
# minutes on the citation check. He is working the queue throughout, and
# merging is what the queue is for. These items are that payload.
items = [
    {"entity_id": 1, "statement": "Utarou owns a sword.",
     "sentence_id": s1},
    {"entity_id": 2, "statement": "Barney trains knights.",
     "sentence_id": s2},
]
rels = [{"entity_a": 1, "entity_b": 2, "type": "ally", "note": "",
         "sentence_id": s2, "chapter_id": 1}]

# ...and while the model reads, Barney is absorbed. The real path, not a
# hand-rolled DELETE: `merge_entities` is what the queue's merge runs, and
# deleting the absorbed row is the step that leaves the payload dangling.
mentions.merge_entities(con, 1, 2, 1)
con.commit()
assert con.execute("SELECT 1 FROM entities WHERE id=2").fetchone() is None, \
    "the merge must have deleted the absorbed row for this test to mean anything"

out = intake.take_facts(con, items, res=med)
assert len(out.created) == 1, \
    f"the surviving entity's row must land: {out.counts()}"
assert any("merged or deleted" in why for _, why in out.refused), \
    f"the dangling id must refuse with the merge named: {out.refused}"
logged = con.execute(
    "SELECT COUNT(*) c FROM instrument_events WHERE kind='rejected' "
    "AND detail LIKE '%merged or deleted%'").fetchone()["c"]
assert logged >= 1, "a refusal nobody can see is finding 1 again"
print("a merged-away id refuses ONE row and the batch lives OK")

rel_out = intake.take_relationships(con, rels, res=med)
assert not rel_out.created and any(
    "merged or deleted" in why for _, why in rel_out.refused), \
    f"a dangling relationship end must refuse, never raise: {rel_out.counts()}"
print("a dangling relationship end refuses, never raises OK")


# =========================================== the run marks its own death
# The second half of the incident: the crash left `book` inside an aborted
# write transaction still holding the WAL writer, so the recovery write waited
# out busy_timeout (10 s) and raised — crash at 09:56:18, "could not mark the
# run failed" at 09:56:29. The fix rolls the dead connection back before the
# fresh one writes. Without the rollback, this test's fresh `_update` times
# out, the status stays 'running', and both assertions below go red.
from wikimatica import runner, scan as scanmod  # noqa: E402

book = _db.connect()
book.execute("INSERT INTO runs (id, kind, model, world_id, status, detail, "
             "created_at) VALUES (77, 'scan', 'm', 1, 'running', '', ?)",
             (time.time(),))
book.commit()
book.close()


def _dying_scan(rcon, world_id, chapter_ids, **kw):
    # Open a real write transaction and die inside it — the WAL writer is
    # now held by the run's own connection, exactly the incident's state.
    rcon.execute("INSERT INTO worlds (id, name) VALUES (999, 'ghost')")
    raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")


_backend, _run = scanmod.backend, scanmod.run
scanmod.backend = lambda model: (None, "test", "m")
scanmod.run = _dying_scan
try:
    t0 = time.time()
    runner._execute_scan_next(77, 1, [1], "m", False, "", {})
    elapsed = time.time() - t0
finally:
    scanmod.backend, scanmod.run = _backend, _run

check = _db.connect()
row = check.execute("SELECT status, detail FROM runs WHERE id=77").fetchone()
ghost = check.execute("SELECT 1 FROM worlds WHERE id=999").fetchone()
check.close()
assert row["status"] == "failed", \
    f"a dead run must mark itself failed, not stay a ghost: {dict(row)}"
assert "IntegrityError" in (row["detail"] or ""), \
    "the row must carry what killed it"
assert ghost is None, "the aborted transaction must have been rolled back"
assert elapsed < 8, \
    f"marking the run failed took {elapsed:.1f}s — the dead connection " \
    "was still holding the writer"
print(f"a run that dies mid-transaction marks itself failed in "
      f"{elapsed:.1f}s, transaction rolled back OK")


con.close()
print("all scan-survival tests passed")
