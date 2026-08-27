"""The mechanical relationship limit: one row per pair. Free-text types from
small local models multiplied rows (seven for one pair in the field) because
UNIQUE(a, b, type) treats every rewording as a new relationship."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from wikimatica import extraction

con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'Ch1', 'Utarou met Adam.', 'h1')")
ch1 = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def entity(name):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, 'character', ?, 'active', ?)", (name, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


ut, adam, may = entity("Utarou"), entity("Adam"), entity("May")
con.commit()

# --- free-text types collapse onto the fixed vocabulary ---
assert extraction.normalize_rel_type("uneasy ally") == ("ally", "uneasy ally")
assert extraction.normalize_rel_type("ally (regret-based)") == \
    ("ally", "ally (regret-based)")
assert extraction.normalize_rel_type("family") == ("family", "")
assert extraction.normalize_rel_type("watcher/restrictor") == \
    ("other", "watcher/restrictor")
assert extraction.normalize_rel_type("") == ("other", "")
print("type normalization OK")


def pair_rows(a, b):
    return [dict(r) for r in con.execute(
        "SELECT * FROM relationships WHERE entity_a=? AND entity_b=? ORDER BY id",
        (min(a, b), max(a, b))).fetchall()]


# --- a scan plants a pair once; restatements never add rows ---
extraction.apply_extraction(con, 1, 1, ch1, {"relationships": [
    {"a": "Utarou", "b": "Adam", "type": "uneasy ally"},
    {"a": "Adam", "b": "Utarou", "type": "rival"},          # same pair, same call
]}, "m")
rows = pair_rows(ut, adam)
assert len(rows) == 1 and rows[0]["type"] == "ally", rows
assert rows[0]["note"] == "uneasy ally"
extraction.apply_extraction(con, 1, 1, ch1, {"relationships": [
    {"a": "Utarou", "b": "Adam", "type": "enemy"},          # later scan reword
]}, "m")
assert len(pair_rows(ut, adam)) == 1, "a later scan must not multiply the pair"
print("insert-time one-row-per-pair OK")

# --- consolidation merges legacy multiplication, authority-safely ---
def raw_rel(a, b, rtype, auth="ai", overview=""):
    con.execute("INSERT INTO relationships (entity_a, entity_b, type, overview, "
                "authority) VALUES (?, ?, ?, ?, ?)",
                (min(a, b), max(a, b), rtype, overview, auth))


raw_rel(ut, may, "ally")
raw_rel(ut, may, "mentor/student")
raw_rel(ut, may, "romantic", overview="Utarou and May run the kitchen together.")
raw_rel(adam, may, "enemy", auth="semi")
raw_rel(adam, may, "rival")                                  # ai loser
raw_rel(adam, may, "watcher", auth="authorial")              # curated, stays
con.commit()
merged = extraction.consolidate_relationships(con, 1)
assert merged == 3, merged
um = pair_rows(ut, may)
assert len(um) == 1 and um[0]["overview"], "the refinement-written row wins"
assert "also recorded:" in um[0]["note"] and "ally" in um[0]["note"], um[0]
am = pair_rows(adam, may)
assert len(am) == 2, "semi and authorial rows both survive; only ai merged away"
assert {r["authority"] for r in am} == {"semi", "authorial"}
keeper = next(r for r in am if r["authority"] == "authorial")
assert "rival" in (keeper["note"] or ""), "the ai loser's type folded into the keeper"
print("consolidation keeper + authority rules OK")

# --- idempotent: a second pass finds nothing left to merge ---
assert extraction.consolidate_relationships(con, 1) == 0
print("consolidation idempotent OK")

print("all relationship-limit tests passed")
