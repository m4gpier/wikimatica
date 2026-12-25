"""Data-hygiene automation: safe-alias auto-approval, the Queue's alias
triage with tombstoning, and the refine-after-approve chip."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

db.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
db.init()

from fastapi.testclient import TestClient

from wikimatica import extraction
from wikimatica.app import app

c = TestClient(app)
con = db.connect()
con.execute("INSERT INTO worlds (name) VALUES ('W')")
con.execute("INSERT INTO stories (world_id, name, ord) VALUES (1, 'S', 0)")
con.execute("INSERT INTO works (story_id, title, ord) VALUES (1, 'B', 0)")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1, 1, 'Ch1', 'Barney Junior met Hank.', 'h1')")
ch1 = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def entity(name):
    con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
                "VALUES (1, 'character', ?, 'active', ?)", (name, time.time()))
    return con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


bj, henrek = entity("Barney Junior"), entity("Henrek")

# --- safe = case / possessive / token-subset of the entity's own name ---
assert extraction.safe_alias("Barney Junior", "Junior")
assert extraction.safe_alias("Barney Junior", "barney junior")
assert extraction.safe_alias("Julia", "Julia's")
assert extraction.safe_alias("Barney", "Sir Barney")          # superset
assert not extraction.safe_alias("Henrek", "Hank")            # new name
assert not extraction.safe_alias("Hope", "the misses")        # judgment call
assert not extraction.safe_alias("Avoisan Church", "Avosian Church")  # typo
print("safe-alias rules OK")

# --- the safe ones auto-approve; the rest wait for the Queue ---
for eid, alias in ((bj, "Junior"), (bj, "BJ"), (henrek, "Hank")):
    con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, ?, 0)",
                (eid, alias))
con.commit()
assert extraction.approve_safe_aliases(con, 1) == 1           # only Junior
pending = {r["alias"] for r in con.execute(
    "SELECT alias FROM aliases WHERE approved=0").fetchall()}
assert pending == {"BJ", "Hank"}, pending
print("auto-approval OK")

# --- the Queue lists them; bulk approve and bulk reject both rule ---
page = c.get("/world/1/queue/classic").text
assert "New aliases" in page and 'id="alias-bulk"' in page
assert "Hank" in page and "BJ" in page
rid = {r["alias"]: r["id"] for r in con.execute(
    "SELECT id, alias FROM aliases WHERE approved=0").fetchall()}
r = c.post("/world/1/aliases/bulk",
           data={"action": "approve", "alias_ids": [rid["Hank"]]},
           follow_redirects=False)
assert "1%20alias%20approved" in r.headers["location"]
assert con.execute("SELECT approved FROM aliases WHERE alias='Hank'").fetchone()[
    "approved"] == 1
r = c.post("/world/1/aliases/bulk",
           data={"action": "reject", "alias_ids": [rid["BJ"]]},
           follow_redirects=False)
assert not con.execute("SELECT 1 FROM aliases WHERE alias='BJ'").fetchone()
assert con.execute("SELECT 1 FROM tombstones WHERE world_id=1 AND kind='alias' "
                   "AND entity_id=? AND value='BJ'", (bj,)).fetchone(), \
    "rejection must tombstone so scans never re-propose"
# And the tombstone actually blocks a rerun's re-add.
extraction.apply_extraction(con, 1, 1, ch1, {"entities_present": [
    {"name": "Barney Junior", "new_aliases": ["BJ"]}]}, "m")
assert not con.execute("SELECT 1 FROM aliases WHERE alias='BJ'").fetchone()
print("alias triage in the Queue OK")

# --- approving queued entities offers a one-click refine of exactly them ---
con.execute("INSERT INTO entities (world_id, type, name, status, created_at) "
            "VALUES (1, 'character', 'Newbie', 'provisional', ?)",
            (time.time(),))
newbie = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
con.commit()
r = c.post("/world/1/queue/classic/bulk",
           data={"action": "approve", "entity_ids": [newbie]},
           follow_redirects=False)
assert "refine=%d" % newbie in r.headers["location"], r.headers["location"]
chip = c.get("/world/1/queue/classic?refine=%d" % newbie).text
assert "Refine now" in chip
assert "/world/1/refine?entity_ids=%d" % newbie in chip
print("refine-after-approve chip OK")

# --- the dashboard counts pending aliases as decisions ---
con.execute("INSERT INTO aliases (entity_id, alias, approved, status) VALUES (?, 'Rex', 0, 'provisional')",
            (henrek,))
con.commit()
dash = c.get("/world/1").text
assert "aliases" in dash and ">decisions<" in dash
print("dashboard tally OK")

# --- alias kinds: situational / misspelling picked at approval time ---
hope = entity("Hope")
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'the misses', 0)",
            (hope,))
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'Hnerek', 0)",
            (henrek,))
con.commit()
page = c.get("/world/1/queue/classic").text
assert 'name="kind_' in page and ">situational<" in page and ">misspelling<" in page
rid2 = {r["alias"]: r["id"] for r in con.execute(
    "SELECT id, alias FROM aliases WHERE approved=0").fetchall()}
r = c.post("/world/1/aliases/bulk", data={
    "action": "approve",
    "alias_ids": [rid2["the misses"], rid2["Hnerek"], rid2["Rex"]],
    "kind_%d" % rid2["the misses"]: "situational",
    "kind_%d" % rid2["Hnerek"]: "misspelling",
}, follow_redirects=False)
assert "situational" in r.headers["location"], r.headers["location"]
row = con.execute("SELECT approved, scope, misspelling FROM aliases "
                  "WHERE alias='the misses'").fetchone()
assert (row["approved"], row["scope"], row["misspelling"]) == (1, "situational", 0)
row = con.execute("SELECT scope, misspelling FROM aliases WHERE alias='Hnerek'").fetchone()
assert (row["scope"], row["misspelling"]) == ("always", 1)
row = con.execute("SELECT scope, misspelling FROM aliases WHERE alias='Rex'").fetchone()
assert (row["scope"], row["misspelling"]) == ("always", 0), "default kind is always"
print("alias kinds at approval OK")

# --- situational never counts raw mentions; misspellings still do ---
from wikimatica import mentions

con.execute("UPDATE chapters SET text='the misses met Hnerek in town.' WHERE id=?",
            (ch1,))
con.commit()
mentions.reindex_world(con, 1)
counted = {r["entity_id"] for r in con.execute(
    "SELECT DISTINCT entity_id FROM mentions").fetchall()}
assert henrek in counted, "a misspelling alias still matches text"
assert hope not in counted, "a situational alias must not count raw hits"
# The extraction roster still knows the name — as its own clause, NOT a
# decorated alias token (decorated tokens get echoed back as "new aliases").
prompt = extraction.build_prompt(con, 1, "t", "the misses walked in.", False)
assert "context-only — they only SOMETIMES mean this entity: the misses" in prompt
assert "the misses (situational" not in prompt
print("situational mention exclusion + roster annotation OK")

# --- mechanical de-echo: decorated known names never become aliases ---
assert extraction.strip_alias_qualifier("Dad (situational)", {"dad"}) is None
assert extraction.strip_alias_qualifier(
    "Dad (situational — only applies sometimes)", {"dad"}) is None
assert extraction.strip_alias_qualifier("Pinklia (not yet)", {"pinklia"}) is None
assert extraction.strip_alias_qualifier("Dad [situational]", {"dad"}) is None
assert extraction.strip_alias_qualifier(
    "Perfection (Skill)", {"julia"}) == "Perfection (Skill)"
stats = extraction.apply_extraction(con, 1, 1, ch1, {"entities_present": [
    {"name": "Hope", "new_aliases": ["the misses (situational)",
                                     "Hope (not yet)", "Lady Hope"]}]}, "m")
assert stats["aliases"] == 1, stats
assert con.execute("SELECT 1 FROM aliases WHERE alias='Lady Hope'").fetchone()
assert not con.execute("SELECT 1 FROM aliases WHERE alias LIKE '%(situational)%' "
                       "OR alias LIKE '%(not yet)%'").fetchone()
print("alias de-echo guard OK")

# --- the entity page shows and toggles the scope ---
epage = c.get("/world/1/entity/%d" % hope).text
assert "(situational)" in epage and 'id="am-scope"' in epage
sid = con.execute("SELECT id FROM aliases WHERE alias='the misses'").fetchone()["id"]
r = c.post("/world/1/entity/%d/alias/%d/scope" % (hope, sid), follow_redirects=False)
assert r.status_code == 303
assert con.execute("SELECT scope FROM aliases WHERE id=?", (sid,)).fetchone()[
    "scope"] == "always"
mentions_now = {r["entity_id"] for r in con.execute(
    "SELECT DISTINCT entity_id FROM mentions").fetchall()}
assert hope in mentions_now, "toggling back to always counts mentions again"
print("entity-page scope toggle OK")

# --- alias uniqueness is mechanical at every stage ---
# The nocase DB index refuses case-duplicates no matter who inserts.
# ('Lady Hope' exists from the de-echo block above; bless it as approved.)
con.execute("UPDATE aliases SET approved=1 WHERE entity_id=? AND alias='Lady Hope'",
            (hope,))
con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias, approved) "
            "VALUES (?, 'LADY HOPE', 1)", (hope,))
con.commit()
assert con.execute(
    "SELECT COUNT(*) n FROM aliases WHERE entity_id=? "
    "AND alias='lady hope' COLLATE NOCASE", (hope,)).fetchone()["n"] == 1
# The apply path strips and drops self/known variants before the DB even sees them.
stats = extraction.apply_extraction(con, 1, 1, ch1, {"entities_present": [
    {"name": "Hope", "new_aliases": ["HOPE", " lady hope ", "Hopester"]}]}, "m")
assert stats["aliases"] == 1, stats
assert con.execute("SELECT 1 FROM aliases WHERE alias='Hopester'").fetchone()
# Manual routes: no self-alias, and renaming onto the own name is refused.
c.post("/world/1/entity/%d/alias" % hope, data={"alias": " hope "},
       follow_redirects=False)
assert not con.execute(
    "SELECT 1 FROM aliases WHERE entity_id=? AND alias='hope' COLLATE NOCASE",
    (hope,)).fetchone()
hid = con.execute("SELECT id FROM aliases WHERE alias='Hopester'").fetchone()["id"]
c.post("/world/1/entity/%d/alias/%d/rename" % (hope, hid),
       data={"alias": " HOPE "}, follow_redirects=False)
assert con.execute("SELECT alias FROM aliases WHERE id=?", (hid,)).fetchone()[
    "alias"] == "Hopester"
# Retro cleanup collapses legacy duplicates and self-aliases (ruled row wins).
con.execute("DROP INDEX idx_aliases_nocase")
con.execute("INSERT INTO aliases (entity_id, alias, approved) VALUES (?, 'lady hope', 0)",
            (hope,))
con.execute("INSERT INTO aliases (entity_id, alias) VALUES (?, 'Hope')", (hope,))
con.commit()
assert db.dedupe_aliases(con) == 2
keep = con.execute("SELECT approved FROM aliases WHERE entity_id=? "
                   "AND alias='Lady Hope'", (hope,)).fetchone()
assert keep and keep["approved"] == 1, "the approved duplicate survives"
con.execute("CREATE UNIQUE INDEX idx_aliases_nocase "
            "ON aliases(entity_id, alias COLLATE NOCASE)")
con.commit()
print("alias uniqueness enforcement OK")

print("all data-hygiene tests passed")
