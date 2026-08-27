"""Verify schema migrations against a copy of the real database."""
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Prefer the current filename; fall back to a not-yet-adopted legacy one.
_root = Path(__file__).resolve().parent.parent
real = next((p for p in (_root / "wikimatica.db", _root / "autowiki.db")
             if p.is_file()), None)
if real is None:
    # Fresh checkout with no real database: nothing to migrate, not a failure.
    print("no real database present; migration check skipped")
    sys.exit(0)
copy = Path(os.environ.get("TEMP", "/tmp")) / "aw_migration_test.db"
# Backup API instead of a file copy: consistent even while the app holds
# the database open in WAL mode.
_src = sqlite3.connect(f"file:{real}?mode=ro", uri=True)
_dst = sqlite3.connect(copy)
with _dst:
    _src.backup(_dst)
_src.close()
_dst.close()

import wikimatica.db as db

db.DB_PATH = copy
db.init()
con = db.connect()
sql = con.execute("SELECT sql FROM sqlite_master WHERE name='runs'").fetchone()["sql"]
assert "'stopped'" in sql, sql
n = con.execute("SELECT COUNT(*) n FROM runs").fetchone()["n"]
print("runs preserved:", n)
con.execute("UPDATE runs SET status='stopped' WHERE id=(SELECT MAX(id) FROM runs)")
con.execute("UPDATE runs SET status='running' WHERE id=(SELECT MAX(id) FROM runs)")
con.rollback()
print("migration OK; 'stopped' accepted by CHECK")

# No table may reference a ghost of the entities rebuild, and inserts into
# child tables must pass FK resolution (the "no such table: main.entities_old"
# regression).
ghosts = [r["name"] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE instr(sql, 'entities_old') > 0")]
assert not ghosts, f"tables still referencing entities_old: {ghosts}"
assert not con.execute("SELECT 1 FROM sqlite_master "
                       "WHERE name='runs_old'").fetchone(), "runs_old not swept"
eid = con.execute("SELECT id FROM entities LIMIT 1").fetchone()
if eid:
    con.execute("INSERT INTO facts (entity_id, statement) VALUES (?, 'probe')",
                (eid["id"],))
    con.rollback()
bad = con.execute("PRAGMA foreign_key_check").fetchall()
assert not bad, f"foreign_key_check violations: {[tuple(r) for r in bad[:5]]}"
print("entities FK repair OK; child inserts resolve")
