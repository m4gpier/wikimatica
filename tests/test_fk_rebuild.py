"""The entities table rebuild must never strand child-table foreign keys.

SQLite rewrites every other table's REFERENCES clause to follow an ALTER
TABLE RENAME. The old migration renamed entities aside as entities_old and
dropped it, leaving facts/aliases/mentions/... referencing a ghost table —
the first INSERT then failed with "no such table: main.entities_old".

Part 1: a legacy database (entities still carrying the type CHECK) migrates
        with the safe recipe and no dangling references.
Part 2: a database already damaged by the old migration is repaired in place
        with rows, indexes, and FK enforcement intact.
"""
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

ENTITIES_BLOCK = re.search(r"CREATE TABLE IF NOT EXISTS entities \(.*?\n\);",
                           db.SCHEMA, re.S).group(0)


def seed(con):
    """World -> story -> work -> chapter chain plus wiki rows on entity 1."""
    con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
    con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
    con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
    con.execute("INSERT INTO chapters (id, work_id, ordinal) VALUES (1, 1, 1)")
    con.execute("INSERT INTO entities (id, world_id, type, name) "
                "VALUES (1, 1, 'character', 'Alice')")
    con.execute("INSERT INTO entities (id, world_id, type, name) "
                "VALUES (2, 1, 'character', 'Rabbit')")
    con.execute("INSERT INTO facts (entity_id, chapter_id, statement) "
                "VALUES (1, 1, 'fell down a hole')")
    con.execute("INSERT INTO aliases (entity_id, alias) VALUES (1, 'Alice P.')")
    con.execute("INSERT INTO mentions (entity_id, chapter_id, count) "
                "VALUES (1, 1, 7)")
    con.execute("INSERT INTO relationships (entity_a, entity_b, type) "
                "VALUES (1, 2, 'follows')")
    con.commit()


def assert_healthy(tag):
    con = db.connect()
    ghosts = con.execute("SELECT name FROM sqlite_master "
                         "WHERE instr(sql, 'entities_old') > 0").fetchall()
    assert not ghosts, f"{tag}: still referencing entities_old: " + \
        ", ".join(r["name"] for r in ghosts)
    assert not con.execute("PRAGMA foreign_key_check").fetchall(), \
        f"{tag}: foreign_key_check found violations"
    # FK enforcement resolves AND enforces against the rebuilt entities.
    con.execute("INSERT INTO facts (entity_id, statement) VALUES (1, 'ok')")
    try:
        con.execute("INSERT INTO facts (entity_id, statement) VALUES (999, 'x')")
        raise AssertionError(f"{tag}: FK not enforced after rebuild")
    except sqlite3.IntegrityError:
        pass
    con.rollback()
    counts = {t: con.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
              for t in ("entities", "facts", "aliases", "mentions",
                        "relationships")}
    assert counts == {"entities": 2, "facts": 1, "aliases": 1,
                      "mentions": 1, "relationships": 1}, f"{tag}: {counts}"
    assert con.execute("SELECT 1 FROM sqlite_master "
                       "WHERE name='idx_mentions_chapter'").fetchone(), \
        f"{tag}: idx_mentions_chapter lost"
    con.close()


# ---- Part 1: legacy CHECK database migrates without stranding children ----
db.DB_PATH = Path(tempfile.mkdtemp()) / "legacy.db"
legacy_block = ENTITIES_BLOCK.replace(
    "type TEXT NOT NULL,",
    "type TEXT NOT NULL CHECK(type IN "
    "('character','location','object','faction','concept')),", 1)
assert legacy_block != ENTITIES_BLOCK
con = db.connect()
con.executescript(db.SCHEMA.replace(ENTITIES_BLOCK, legacy_block))
seed(con)
con.close()

db.init()
con = db.connect()
esql = con.execute("SELECT sql FROM sqlite_master "
                   "WHERE name='entities'").fetchone()["sql"]
assert "CHECK(type IN" not in esql, "rebuild did not drop the type CHECK"
con.execute("INSERT INTO entities (world_id, type, name) "
            "VALUES (1, 'vehicle', 'Caterpillar Bus')")
con.rollback()
con.close()
assert_healthy("part 1")
print("part 1 OK: CHECK dropped, no dangling references")

# ---- Part 2: a database the old migration already damaged is repaired ----
db.DB_PATH = Path(tempfile.mkdtemp()) / "damaged.db"
con = db.connect()
con.executescript(db.SCHEMA)
seed(con)
# Reproduce the damage: rename entities aside (SQLite drags every child
# REFERENCES clause along), recreate it, copy rows, drop the ghost.
con.execute("ALTER TABLE entities RENAME TO entities_old")
con.execute(ENTITIES_BLOCK.replace("IF NOT EXISTS ", ""))
cols = ", ".join(r["name"] for r in
                 con.execute("PRAGMA table_info(entities_old)").fetchall())
con.execute("PRAGMA foreign_keys = OFF")
con.execute(f"INSERT INTO entities ({cols}) SELECT {cols} FROM entities_old")
con.execute("DROP TABLE entities_old")
# The orphan copy an even older migration left behind.
con.execute("CREATE TABLE runs_old (id INTEGER PRIMARY KEY, kind TEXT)")
con.commit()
damaged = [r["name"] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type='table' "
    "AND instr(sql, 'entities_old') > 0").fetchall()]
assert damaged, "damage simulation failed: rename rewrote no REFERENCES " \
    "clauses — repair path is untested on this SQLite build"
con.close()

db.init()
con = db.connect()
assert not con.execute("SELECT 1 FROM sqlite_master "
                       "WHERE name='runs_old'").fetchone(), "runs_old not swept"
con.close()
assert_healthy("part 2")
print(f"part 2 OK: repaired {len(damaged)} damaged tables, "
      "runs_old swept, rows intact")
