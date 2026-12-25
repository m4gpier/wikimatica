"""Data collection (2026-09-04, his rulings): every model-made row says which
PASS proposed it (`via`), the judges' stated certainty is recorded and never
scored (`self_report`), an authorial correction of a machine value is kept as
a labelled example (`corrected`), a model's learned no-think capability
survives a restart, and the census keeps both ends of a name's life.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wikimatica.db as db

tmp = Path(tempfile.mkdtemp())
db.DB_PATH = tmp / "t.db"
db.BACKUP_DIR = tmp / "backups"
db.init()

import wikimatica.db_next as db_next

db_next.init()

from wikimatica import call as call_mod
from wikimatica import census, extract, matrix, profiles, web

profiles.USER_DIR = Path(tempfile.mkdtemp())
web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

con = db_next.connect()
matrix.seed_calls(con)

# --------------------------------------------- `via`: the pass on the row
for table in ("entities", "facts", "events", "relationships", "threads",
              "aliases"):
    cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
    assert "via" in cols, f"{table} does not say which pass proposed a row"

con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO entities (id, world_id, type, name, status, origin) "
            "VALUES (10, 1, 'character', 'Karvos', 'provisional', 'ai')")
con.commit()

from wikimatica import intake

res = matrix.resolve(con, "extract", run={"weak_facts": "hold"})
got = intake.take_facts(con, [
    {"entity_id": 10, "statement": "Karvos is a knight of the realm.",
     "sentence_id": None, "stated": True, "via": "second-pass"},
    {"entity_id": 10, "statement": "Karvos keeps a grey horse at pasture.",
     "sentence_id": None, "stated": True},
], res=res, run_id=None)
assert len(got.created) == 2, got.counts()
vias = {r["statement"][:12]: r["via"] for r in
        con.execute("SELECT statement, via FROM facts")}
assert vias["Karvos is a "] == "second-pass", vias
assert vias["Karvos keeps"] == "scan", "an unmarked item is the main read"

eid = extract.new_entity(con, 1, "Nugenesis", "concept", tier="strict",
                         via="book-sweep")
assert con.execute("SELECT via FROM entities WHERE id=?",
                   (eid,)).fetchone()["via"] == "book-sweep"
aid = extract.new_entity(con, 1, "Starton", "location", by="author")
assert con.execute("SELECT via FROM entities WHERE id=?",
                   (aid,)).fetchone()["via"] == "", \
    "his own creations carry no pass at all"
print("every model-made row records which pass proposed it, and an unmarked "
      "item is the main read OK")

# -------------------- `sure`: stated certainty, recorded and never scored
calls = []
real_ask = call_mod.ask


def fake_ask(con2, task, prompt, **kw):
    calls.append(task)
    props = (kw.get("schema") or {}).get("properties") or {}
    if "same" in props and "sure" in props and \
            props["same"].get("type") == "array":          # merge check
        return ({"same": [1], "sure": {"1": 0.85, "9": 0.5}}, None, {})
    if "types" in props:                                   # type check
        return ({"types": {"Karvos": "character"},
                 "sure": {"Karvos": 0.9, "Nobody": 0.1}}, None, {})
    if "same" in props:                                    # thread-same
        return ({"same": False, "sure": 0.6}, None, {})
    return ({}, None, {})


call_mod.ask = fake_ask
try:
    folded = extract.judge_merge(con, [("King", "King Oldsman")], model="m",
                                 provider=None, res=None)
    assert folded == {0}
    ruled = extract.judge_types(con, 1, ["Karvos"], model="m", provider=None,
                                res=None, text="Karvos said hello.")
    assert ruled == {"Karvos": "character"}
    verdict = extract.judge_same(con, "Where is he?", "Where did Karvos go?",
                                 model="m", provider=None, res=None)
    assert verdict is False
finally:
    call_mod.ask = real_ask
reports = [dict(r) for r in con.execute(
    "SELECT detail, value FROM instrument_events WHERE kind='self_report' "
    "ORDER BY id")]
assert len(reports) == 3, reports
assert reports[0]["detail"].startswith("merge-check: King / King Oldsman") \
    and reports[0]["value"] == 0.85, reports[0]
assert reports[1]["detail"] == "type-check: Karvos" \
    and reports[1]["value"] == 0.9, reports[1]
assert reports[2]["detail"].startswith("thread-same:") \
    and reports[2]["value"] == 0.6, reports[2]
assert not any("Nobody" in r["detail"] or "9" == r["detail"][-1]
               for r in reports), \
    "a certainty for something never asked about is the model wandering"
print("the merge, type and thread judges' stated certainty is recorded, "
      "checked against what was asked, and never scored OK")

# ------------------- `corrected`: his overrules of the machine, as data
from wikimatica.routers.entities import entity_rename, entity_retype, fact_move

entity_retype(1, 10, etype="location")
entity_retype(1, aid, etype="faction")     # his own row: not a correction
entity_rename(1, 10, name="Sir Karvos", keep_alias=False)
fid = con.execute("SELECT id FROM facts LIMIT 1").fetchone()["id"]
fact_move(1, fid, target_entity=eid)
fixed = [dict(r) for r in con.execute(
    "SELECT target_kind, target_id, detail FROM instrument_events "
    "WHERE kind='corrected' ORDER BY id")]
assert len(fixed) == 3, fixed
assert fixed[0]["detail"] == "type: character -> location", fixed[0]
assert fixed[1]["detail"] == "name: Karvos -> Sir Karvos", fixed[1]
assert fixed[2]["detail"] == f"entity_id: 10 -> {eid}", fixed[2]
assert all(f["target_id"] != aid for f in fixed), \
    "correcting his own earlier choice says nothing about the model"
print("a hand retype, rename or move of a machine row is kept as a "
      "labelled correction; his own rows are not OK")

# ---------------- the learned no-think capability survives a restart
from wikimatica.providers import openai_compat as oc

oc._NO_THINK.clear()
oc._NO_THINK_LOADED = True                 # pretend a session already ran
oc._no_think_learn("qwen-nothink:4b")
row = con.execute("SELECT value FROM settings WHERE key='no_think_models'"
                  ).fetchone()
assert row and json.loads(row["value"]) == ["qwen-nothink:4b"], row
oc._NO_THINK.clear()
oc._NO_THINK_LOADED = False                # "a restart"
oc._no_think_seed()
assert "qwen-nothink:4b" in oc._NO_THINK, \
    "the refusal is a fact about the model and is paid for once ever"
print("a model's no-think refusal is persisted and re-seeded after a "
      "restart OK")

# --------------------- the census keeps both ends of a name's life
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (1,1,1,'C1',?, 'h1')",
            ("Men spoke of Pinklia warmly. They loved Pinklia dearly. "
             "All praised Pinklia today.",))
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (2,1,2,'C2',?, 'h2')",
            ("At dawn Pinklia returned. The crowd met Pinklia again.",))
con.commit()
census.take(con, 1, force=True)
cand = con.execute("SELECT first_chapter, last_chapter FROM cast_candidates "
                   "WHERE name='Pinklia'").fetchone()
assert cand and cand["first_chapter"] == 1 and cand["last_chapter"] == 2, \
    (dict(cand) if cand else None)
print("the census records where a name first AND last appears, in the same "
      "walk OK")

print("ALL OK")
