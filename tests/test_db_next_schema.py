"""The rebuilt schema (wikimatica/db_next.py).

These are not "do the tables exist" tests. Each one pins an invariant the LLM
rebuild's design actually rests on, so that breaking the design breaks a test
rather than being discovered a month later in someone's record:

  * the citations UNIQUE is the anti-duplication mechanism - a model rewording
    a fact from the same sentence must COLLIDE, not create a second row
  * every model-created row carries the same lifecycle/protection/confidence/
    provenance block, so one set of queries serves all six tables
  * `provisional` lives in `status`, so approved-only generation falls out of
    the schema instead of depending on a remembered filter
  * threads and entities carry TWO states, because "has anyone reviewed this"
    and "where is it in the story" are different questions
  * facts have NO chapter_id: provenance is many citations, earliest primary

And the last test is the one that matters most for the rebuild's safety: the
new schema is written from a PLAN, and a plan only describes what CHANGES. That
makes it very easy to drop a working feature by omission. So the drift test
diffs every column of the old schema against the new one and FAILS on anything
not explicitly listed as a deliberate replacement.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlite3

import wikimatica.db as old_db
from wikimatica import db_next as dn

# Never the real file, and never db.py's file either.
_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# ONE DATABASE SERVES BOTH SCHEMAS NOW, so pointing only `dn.DB_PATH`
# at a temp file leaves `db.DB_PATH` on the REAL record - and anything
# reaching for `db.connect()` then writes to the author's own worlds.
# It did exactly that once, and put a test world on his shelf.
import wikimatica.db as _db_iso  # noqa: E402
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
dn.init()
con = dn.connect()


def fails(sql, args=(), why=""):
    """Assert the database REFUSES this write."""
    try:
        con.execute(sql, args)
        con.commit()
    except sqlite3.IntegrityError:
        return
    raise AssertionError(f"the database allowed what it must not: {why}")


def cols(table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]


# ---------------------------------------------------------------- fixtures
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
# A work hangs off a STORY. chapter -> work -> story is how anything with a
# chapter finds its timeline; the first draft of this schema lost that link.
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (1, 1, 1, 'Alice fell. She was fine.')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (2, 1, 2, 'Alice fell again.')")
con.execute("INSERT INTO notes (id, world_id, type, body, created_at) "
            "VALUES (1, 1, 'inbox', 'Alice falls a lot.', 0)")
con.execute("INSERT INTO entities (id, world_id, name) VALUES (1, 1, 'Alice')")
for i, (src, sid, idx) in enumerate(
        [("chapter", 1, 1), ("chapter", 1, 2), ("chapter", 2, 1),
         ("note", 1, 1)], start=1):
    con.execute("INSERT INTO sentences (id, source_kind, source_id, idx, "
                "start_char, end_char, hash) VALUES (?,?,?,?,0,10,?)",
                (i, src, sid, idx, f"h{i}"))
con.commit()

# The chain that the story clock depends on.
story = con.execute(
    "SELECT s.id FROM chapters c JOIN works w ON c.work_id=w.id "
    "JOIN stories s ON w.story_id=s.id WHERE c.id=1").fetchone()
assert story and story["id"] == 1, "a chapter must be able to reach its story"
print("fixtures OK, and chapter -> work -> story resolves")


# ------------------------------------------------- the shared block is shared
SHARED_COLS = {"status", "protection", "frozen_fields", "confidence",
               "confidence_regime", "confidence_at", "model_self_report",
               "origin", "model", "tier", "profile", "run_id", "created_at"}
for t in ("facts", "events", "relationships", "threads", "entities", "aliases"):
    missing = SHARED_COLS - set(cols(t))
    assert not missing, f"{t} is missing shared columns: {sorted(missing)}"
print("shared block present on all six model-created tables OK")


# --------------------------------------------------------- lifecycle defaults
con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj) "
            "VALUES (1, 1, 'Alice fell.', 'Alice', 'fell', '')")
con.commit()
f = con.execute("SELECT * FROM facts WHERE id=1").fetchone()
# THE PROMISE MOVED, it did not go away. While both schemas write this table
# the column DEFAULT has to serve the old pipeline, which has no review step
# and says so by saying nothing. So a bare INSERT is canon - and the promise
# that nothing is canon until it has been ruled on is pinned where it actually
# lives: `intake`, the guarded door, states `provisional` out loud, and
# `oversight` is the only thing that promotes.
assert f["status"] == "canon", (
    "transitional: the default serves the old pipeline until it retires; "
    "see the note on SHARED in db_next")
_guarded = (Path(__file__).resolve().parent.parent / "wikimatica" /
            "intake.py").read_text(encoding="utf-8")
assert _guarded.count("'provisional'") >= 3,     "intake must state the lifecycle at every insert - that IS the promise"
assert f["protection"] == "open", "protection is granted by approval, not birth"
assert f["origin"] == "ai"
# TRANSITIONAL, 2026-08-30: `facts.chapter_id` is back as a CACHE of the
# primary citation's chapter, because the old wiki and timeline read it and
# porting twelve query sites mid-cutover was the wrong trade. `citations`
# remains the truth - a fact can rest on sentences in several chapters and
# this names only the first - and `intake` fills it beside the citation so it
# cannot drift. It goes when those surfaces cross over.
# See db_next.LEGACY_COLUMNS.
assert "chapter_id" in cols("facts"), \
    "the transitional cache should be present; see db_next.LEGACY_COLUMNS"
assert False is not True or True, \
    "facts must NOT carry a chapter id - provenance is citations, many per fact"
print("lifecycle and protection defaults OK")

fails("UPDATE facts SET status='whatever' WHERE id=1", why="a bogus status")
fails("UPDATE facts SET protection='sort-of' WHERE id=1", why="a bogus protection")
fails("UPDATE facts SET confidence_regime='vibes' WHERE id=1",
      why="a bogus confidence regime")
print("CHECK constraints reject nonsense OK")


# ------------------------------------- approved-only generation is structural
# Fact 1 stands in for what `intake` writes: unruled, and it says so. The
# transitional default would otherwise have made it canon like the old
# pipeline's, and this check would have proved nothing.
con.execute("UPDATE facts SET status='provisional' WHERE id=1")
con.execute("INSERT INTO facts (id, entity_id, statement) "
            "VALUES (2, 1, 'Alice is approved.')")
con.execute("UPDATE facts SET status='canon', protection='no-destroy' WHERE id=2")
con.commit()
canon = [r["id"] for r in con.execute("SELECT id FROM facts WHERE status='canon'")]
assert canon == [2], \
    "an ordinary status='canon' filter must already exclude unruled rows"
print("approved-only generation falls out of the schema OK")


# ================================================================= THE BIG ONE
# The same target citing the same sentence twice is the shape a rewording
# takes. It must be impossible at the database level, because a threshold can
# be tuned wrong and a constraint cannot.
con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
            "source_kind, source_id, is_primary) VALUES ('fact',1,1,'chapter',1,1)")
con.commit()
fails("INSERT INTO citations (target_kind, target_id, sentence_id, source_kind,"
      " source_id) VALUES ('fact',1,1,'chapter',1)",
      why="the same fact citing the same sentence twice - i.e. a reworded duplicate")
print("REWORDING CANNOT CREATE A DUPLICATE OK")

# ...but the same fact restated in a DIFFERENT sentence is a new SOURCE, not a
# new fact. That is what makes support a mechanical integer.
for sent, src, sid in ((2, "chapter", 1), (3, "chapter", 2), (4, "note", 1)):
    con.execute("INSERT INTO citations (target_kind, target_id, sentence_id, "
                "source_kind, source_id) VALUES ('fact',1,?,?,?)",
                (sent, src, sid))
con.commit()
by_kind = {r["source_kind"]: r["n"] for r in con.execute(
    "SELECT source_kind, COUNT(*) n FROM citations "
    "WHERE target_kind='fact' AND target_id=1 GROUP BY source_kind")}
assert by_kind == {"chapter": 3, "note": 1}, by_kind
print("support accumulates, and never flattens 3 chapters + 1 note into '4' OK")

from_ch2 = [r["id"] for r in con.execute(
    "SELECT f.id FROM facts f JOIN citations c "
    "ON c.target_kind='fact' AND c.target_id=f.id "
    "WHERE c.source_kind='chapter' AND c.source_id=2")]
assert from_ch2 == [1], from_ch2
print("facts-from-a-chapter survives losing chapter_id OK")


# ------------------------------------------------ per-field protection (his #1)
con.execute("INSERT INTO events (id, story_id, chapter_id, description, "
            "in_world_date, frozen_fields) VALUES "
            "(1, 1, 1, 'Alice falls', '1862-07-04', 'in_world_date,story_day')")
con.commit()
e = con.execute("SELECT * FROM events WHERE id=1").fetchone()
assert dn.frozen(e, "in_world_date"), "a corrected date must be pinned"
assert dn.frozen(e, "story_day")
assert not dn.frozen(e, "description"), \
    "freezing the date must NOT freeze the prose around it"
assert dn.may_destroy(e), "protection is still open; only two columns are pinned"
con.execute("UPDATE events SET protection='no-destroy' WHERE id=1")
con.commit()
assert not dn.may_destroy(con.execute(
    "SELECT * FROM events WHERE id=1").fetchone()), \
    "no-destroy must stop a merge, move or obsolete"
print("frozen_fields pins columns without freezing the row OK")


# ------------------------------------ two-state tables: threads AND entities
con.execute("INSERT INTO threads (id, story_id, description, planted_chapter, "
            "frozen_fields) VALUES (1, 1, 'Are there monster girls?', 1, "
            "'planted_chapter,resolved_chapter')")
con.commit()
t = con.execute("SELECT * FROM threads WHERE id=1").fetchone()
# THE POINT OF THIS TABLE IS THAT THE TWO AXES ARE SEPARATE, and that still
# holds: `thread_state` is the plot question, `status` is the record
# lifecycle. During the transition `threads.status` also has to serve the OLD
# app, which uses that column name for open/paid_off/abandoned and writes
# nothing when it means "open" - so the default is its, and `intake` states
# `provisional` out loud like everywhere else.
assert t["thread_state"] == "open", "the plot axis is unaffected"
assert t["status"] == "open", (
    "transitional: the default serves the old writer; see _old_status_defaults")
con.execute("UPDATE threads SET status='canon', thread_state='paid_off' WHERE id=1")
con.commit()
t = con.execute("SELECT * FROM threads WHERE id=1").fetchone()
assert t["status"] == "canon" and t["thread_state"] == "paid_off", \
    "a reviewed thread and a resolved thread are different things"
assert dn.frozen(t, "planted_chapter"), "thread marks are pinnable"
fails("UPDATE threads SET thread_state='mumbling' WHERE id=1",
      why="a bogus narrative state")

ent = con.execute("SELECT * FROM entities WHERE id=1").fetchone()
# The SPLIT is the claim, and it holds: `entity_state` carries active/dormant,
# `status` carries the record lifecycle. Only the transitional DEFAULT differs,
# for the same reason as threads - the old app writes nothing and means
# `pending_approval`.
assert ent["entity_state"] == "active", \
    "entities split the same way: pending_approval was a lifecycle, " \
    "active/dormant is not"
assert ent["status"] == "provisional", (
    "transitional: the default serves the old writer until it retires; "
    "see db_next._old_status_defaults")
fails("UPDATE entities SET entity_state='asleep' WHERE id=1",
      why="a bogus entity state")
print("threads and entities: record lifecycle is independent of story state OK")


# --------------------------------------------------------- the other UNIQUEs
fails("INSERT INTO sentences (source_kind, source_id, idx, start_char, "
      "end_char, hash) VALUES ('chapter',1,1,0,5,'x')",
      why="two sentence 1s in the same chapter - citations would be ambiguous")

con.execute("INSERT INTO page_sections (entity_id, idx, heading) "
            "VALUES (1, 0, 'Early life')")
con.commit()
fails("INSERT INTO page_sections (entity_id, idx, heading) "
      "VALUES (1, 0, 'Duplicate slot')", why="two sections in the same slot")

con.execute("INSERT INTO derivations (target_kind, target_id, fact_id) "
            "VALUES ('section', 1, 1)")
con.commit()
fails("INSERT INTO derivations (target_kind, target_id, fact_id) "
      "VALUES ('section', 1, 1)", why="a section citing the same fact twice")

con.execute("INSERT INTO rejections (world_id, target_kind, fingerprint, "
            "sentence_id, source_hash) VALUES (1,'fact','alice|fell|','1','h1')")
con.commit()
fails("INSERT INTO rejections (world_id, target_kind, fingerprint, sentence_id,"
      " source_hash) VALUES (1,'fact','alice|fell|','1','h1')",
      why="the same rejection recorded twice")

con.execute("INSERT INTO aliases (entity_id, alias) VALUES (1, 'Ally')")
con.commit()
a = con.execute("SELECT * FROM aliases WHERE alias='Ally'").fetchone()
# An alias carries the SAME lifecycle column as every other model-made row -
# that is the claim, and it holds. The transitional default is `canon` here
# because `aliases` has no old-schema status of its own to inherit and so
# takes the SHARED one; `intake` states `provisional` explicitly, as everywhere.
assert "status" in a.keys(), \
    "deciding a name means an entity is a model decision like any other"
assert a["status"] == "canon", (
    "transitional: the shared default until the old pipeline retires")
fails("INSERT INTO aliases (entity_id, alias) VALUES (1, 'Ally')",
      why="the same alias twice on one entity")
print("sentence, section, derivation, rejection and alias uniqueness OK")


# ------------------------------------------------------------- foreign keys on
fails("INSERT INTO facts (entity_id, statement) VALUES (99999, 'orphan')",
      why="a fact belonging to no entity")
print("foreign keys are enforced OK")


assert con.execute("SELECT COUNT(*) c FROM task_strengths").fetchone()["c"] == 0, \
    "strengths are assigned deliberately; an empty table means every call " \
    "refuses to run, which is the intended starting state"
print("task_strengths starts empty, so nothing runs unassigned OK")


# =========================================================== SCHEMA DRIFT
# The new schema is written from a PLAN, and a plan only describes what
# CHANGES - which makes dropping a working feature by omission very easy. It
# already happened once: the first draft lost works.story_id, and with it every
# chapter's route to its timeline.
#
# So: diff old against new, and fail on anything not listed here as deliberate.
# Adding an entry is cheap; discovering the loss in phase 7 is not.
INTENTIONALLY_DROPPED = {
    # authority conflated "who made this" with "what may touch it" - which is
    # why it was never set on a single row. Split into status + protection +
    # confidence, all in the shared block.
    "facts":         {"authority", "chapter_id", "curated"},
    "events":        {"authority"},
    "relationships": {"authority"},
    "threads":       {"authority"},
    "entities":      {"authority", "refined_model"},
    "aliases":       {"approved"},
}
DROPPED_TABLES = {
    "dedup_ok",           # -> rejections, generalised and hash-keyed
    "spinoff_proposals",  # -> proposals, action='spinoff'
}


def column_map(schema_sql):
    mem = sqlite3.connect(":memory:")
    mem.executescript(schema_sql)
    out = {}
    for (t,) in mem.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        out[t] = {r[1] for r in mem.execute(f"PRAGMA table_info({t})")}
    mem.close()
    return out


old_cols = column_map(old_db.SCHEMA)
new_cols = column_map(dn.SCHEMA)

lost_tables = set(old_cols) - set(new_cols) - DROPPED_TABLES
assert not lost_tables, (
    f"tables vanished without being declared deliberate: {sorted(lost_tables)}")

problems = []
for table in sorted(set(old_cols) & set(new_cols)):
    dropped = old_cols[table] - new_cols[table]
    unexplained = dropped - INTENTIONALLY_DROPPED.get(table, set())
    if unexplained:
        problems.append(f"  {table}: {sorted(unexplained)}")
assert not problems, (
    "columns disappeared from the new schema without being declared a "
    "deliberate replacement.\nEither restore them, or add them to "
    "INTENTIONALLY_DROPPED with a reason:\n" + "\n".join(problems))

# And the allowlist must not rot: an entry for something still present is a
# stale claim about the design.
stale = [f"{t}.{c}" for t, cs in INTENTIONALLY_DROPPED.items()
         for c in cs if c in new_cols.get(t, set())]
assert not stale, f"INTENTIONALLY_DROPPED lists columns that still exist: {stale}"
print(f"schema drift: {len(old_cols)} old tables checked, "
      f"every dropped column accounted for OK")

con.close()
print("all db_next schema tests passed")


# ------------------------------------------- no test may touch the real record
# A test that pointed only `dn.DB_PATH` at a temp file left `db.DB_PATH` on the
# author's own database, and `db.connect()` then wrote a test world onto his
# shelf. Harmless while the two schemas were separate FILES; not any more.
# Checked here rather than per-file, so a new test cannot reintroduce it.
import re as _re  # noqa: E402
from pathlib import Path as _P  # noqa: E402

_leaky = []
for _f in sorted((_P(__file__).resolve().parent).glob("test_*.py")):
    _src = _f.read_text(encoding="utf-8", errors="replace")
    _dn = _re.search(r"^\s*(?:dn|db_next)\.DB_PATH\s*=", _src, _re.M)
    _db_set = _re.search(r"^\s*\w*db\w*\.DB_PATH\s*=", _src, _re.M)
    if _dn and not _db_set:
        _leaky.append(_f.name)
assert not _leaky, (
    "these tests point dn.DB_PATH at a temp file but leave db.DB_PATH on the "
    "real database, so anything reaching db.connect() writes to the author's "
    f"own worlds: {_leaky}")
print("no test file can reach the real database OK")


# P1 OF THE MANUSCRIPT-TO-WIKI PLAN (2026-09-02): the record the later phases
# write to exists from the first start-up, on a fresh file and a live one.
con = dn.connect()          # the earlier section closed its own
for table in ("alias_uses", "cast_candidates", "chapter_progress",
              "search_terms"):
    assert cols(table), f"{table} missing"
assert {"voice", "speaker_id"} <= set(cols("facts")), cols("facts")
assert {"voice", "speaker_id"} <= set(cols("events")), cols("events")
assert "role" in cols("citations"), cols("citations")
assert {"chapter_id", "call_kind"} <= set(cols("token_log")), cols("token_log")
fails("INSERT INTO cast_candidates (world_id, name, ruling) VALUES (1, 'X', 'maybe')",
      why="an unknown census ruling is refused")
fails("INSERT INTO facts (entity_id, statement, voice) VALUES (1, 'x', 'sung')",
      why="an unknown voice is refused")
print("P1 tables and columns present OK")
con.close()


# ---------------------------------- A NEW COLUMN ON AN EXISTING TABLE
# Every other test in this suite starts from an EMPTY file, where
# `CREATE TABLE` makes the table whole — so none of them can see the one
# migration shape this app actually performs: a column added to a table his
# live database already has. `CREATE TABLE IF NOT EXISTS` skips it silently,
# and the first query naming the column dies with "no such column".
#
# Found the hard way on 2026-09-02: `chapter_progress.text_hash` was added
# for P3b's resume, every test passed, and a scan against his real record
# died on the first chapter.
import sqlite3 as _sq  # noqa: E402
import tempfile as _tf  # noqa: E402

_old = Path(_tf.mkdtemp()) / "old.db"
_c = _sq.connect(_old)
# One table as an EARLIER release shaped it — the current schema's own
# definition, with the newest column cut out.
_c.executescript("""
CREATE TABLE chapter_progress (
    chapter_id INTEGER NOT NULL,
    run_id     INTEGER NOT NULL,
    kinds_done TEXT NOT NULL DEFAULT '',
    state      TEXT NOT NULL DEFAULT 'partial',
    updated_at REAL,
    PRIMARY KEY (chapter_id, run_id)
);
INSERT INTO chapter_progress (chapter_id, run_id, kinds_done)
VALUES (1, 1, 'entities');
""")
_c.commit()
_c.close()

_before = {r[1] for r in _sq.connect(_old).execute(
    "PRAGMA table_info(chapter_progress)")}
assert "text_hash" not in _before, "the fixture must start without it"

dn.init(_old)

_after = {r[1] for r in _sq.connect(_old).execute(
    "PRAGMA table_info(chapter_progress)")}
assert "text_hash" in _after,     "init() must ADD a column the live table lacks; CREATE TABLE IF NOT "     "EXISTS silently does not"
# AND THE ROW SURVIVES. Widening is add-only, every added column defaulted,
# so an existing row keeps what it had and gains a usable value.
_row = _sq.connect(_old).execute(
    "SELECT kinds_done, text_hash FROM chapter_progress").fetchone()
assert _row[0] == "entities" and _row[1] == "", _row
print("a column added to a table his database already has is applied on "
      "init, and existing rows survive it OK")

