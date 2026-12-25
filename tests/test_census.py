"""P2b: the census, the cast list, and the door's census step (plan 4.1-4.2, 9.2).

Python reads the whole book before any model runs, counts every name, and
rules what a count can rule. What it cannot rule it NOMINATES; the model or he
rules. His four rulings of 2026-09-02 (plan section 15, items 10 to 13) are
each pinned below:

  10. SCOPE - every chapter in the world, whatever the scan covers.
  11. CREATION - the CENSUS rules and never creates; the door creates as
      chapters are read. HIS own ruling on the cast list creates at once.
  12. THE MODEL'S RULING - at scan start where the profile buys it, and from
      the cast list on any profile.
  13. THRESHOLDS - three uses and 80% capitalised, as dials. The ratio gates
      being SUGGESTED at all, and a name the record already holds is exempt.

The counting rules below are not style: each one was measured on his own book
on the day, and each was producing a candidate with a straight face.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
from wikimatica import db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

import wikimatica.web as web  # noqa: E402
web.PORTRAITS_DIR = Path(tempfile.mkdtemp())

from wikimatica import census, extract, matrix, profiles  # noqa: E402

con = db.connect()
matrix.seed_calls(con)

# One short book, written so every counting rule has a case in it.
CH1 = (
    'Pinklia walked to the Mountain Keep at dawn. '
    'The guard bowed to Pinklia and said nothing. '
    '"Pinklia is here," the guard called from the wall. '
    'Duke of Dracons met Pinklia at the gate of the Mountain Keep. '
    "Pinklia's cloak was torn. "
    "I'm certain I'll see Pinklia again, and I've said so before. "
    'W-what was that, asked the guard. '
    'STOP THAT SHOUTING, said the guard, THE GATE IS SHUT. '
    'Hmm, said Pinklia. Hmm, she said again, and Hmm once more. '
    'The King spoke to the King about the King and then the King left. '
    'She told the Queen, and the Queen told the Queen. '
    'And Wow, said the guard. Well, Wow. Truly Wow. '
    'They bowed to Sir, and Sir bowed back, and Sir left. '
    'Wyverns circled the Mountain Keep, and more Wyverns came, and Wyverns '
    'filled the sky.'
)
CH2 = (
    'Rhiney slept in the Mountain Keep. Rhiney ate. Rhiney flew. '
    'Something moved in the mountain keep that night, near Rhiney. '
    'Nihola came to the Mountain Keep to find Rhiney and Nihola stayed. '
    'Duke of Dracons found Nihola there, and Duke of Dracons waited. '
    # BELOW THE LINE AND NOT ON THE RECORD: the gate drops it entirely.
    'They called it Greylia, though greylia was the old word, and greylia '
    'is what the map says, near Greylia. '
    # BELOW THE LINE AND ON THE RECORD: exempt, because an entry is an
    # answer rather than a suggestion.
    'They rode to dryholm, and dryholm was quiet, and Dryholm slept.'
)

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',0)")
for cid, o, text in ((1, 1, CH1), (2, 2, CH2)):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
                "content_hash) VALUES (?,1,?,?,?,?)",
                (cid, o, f"Chapter {o}", text, str(cid)))
now = time.time()
con.execute("INSERT INTO entities (id, world_id, name, type, status, "
            "created_at) VALUES (1,1,'Wyvern','species','canon',?)", (now,))
con.execute("INSERT INTO entities (id, world_id, name, type, status, "
            "created_at) VALUES (2,1,'Rhiney','character','canon',?)", (now,))
con.execute("INSERT INTO entities (id, world_id, name, type, status, "
            "created_at) VALUES (3,1,'Dryholm','location','canon',?)", (now,))
con.execute("INSERT INTO aliases (entity_id, alias, scope, approved) "
            "VALUES (2,'Junior','situational',1)")
con.commit()

out = census.take(con, 1)
by = {r["name"]: r for r in con.execute(
    "SELECT * FROM cast_candidates WHERE world_id=1")}
names = set(by)


# --------------------------------------------------- 10. SCOPE
assert out["chapters"] == 2, out
assert by["Nihola"]["first_chapter"] == 2, "a name from chapter 2 was counted"
print("scope: every chapter in the world is counted, not only a scan's OK")


# --------------------------------------------------- the counting rules
# A WORD AT THE START OF A SENTENCE says nothing about whether it is a name,
# and neither does the first word inside a quotation. Pinklia is used nine
# times; the sentence-opening and quote-opening uses are excluded from the
# RATIO but still counted as uses.
assert by["Pinklia"]["cap_ratio"] == 1.0, dict(by["Pinklia"])
assert by["Pinklia"]["uses"] >= 7, by["Pinklia"]["uses"]

# POSSESSIVES AND CONTRACTIONS are a tokeniser matter. `Pinklia's` is
# `Pinklia`; `I'm`, `I'll` and `I've` came back on his book as candidates with
# 127, 37 and 31 uses each.
assert not {"I'm", "I’m", "I'll", "I've", "I"} & names, sorted(names)

# SHOUTING IS NOT A NAME. `THE` was counted 2,585 times on his book and `TO`
# 1,523, every one from a line of dialogue in capitals.
assert not {"STOP", "THAT", "SHOUTING", "THE", "GATE", "IS", "SHUT"} & names, \
    sorted(names)

# A STUTTER IS NOT A NAME. `W-what` came back with 20 uses.
assert not {"W-what", "W"} & names, sorted(names)

# A NOISE IS NOMINATED, NEVER RULED. `Hmm` reached a 1.00 ratio and 15 uses on
# his book, which is a count being confidently wrong.
assert by["Hmm"]["ruling"] == "pending", dict(by["Hmm"])

# A RANK IS NOT A PERSON. `Duke`, `Uncle` and `Governer` all sat above the
# ratio line on his book and not one is worth an entry.
assert by["King"]["ruling"] == "pending", dict(by["King"])
assert by["King"]["cap_ratio"] == 1.0, "and it is above the line, deliberately"
print("counting: sentence starts, quotes, possessives, contractions, "
      "shouting, stutters, noises and ranks OK")

# A WORD WHOLLY INSIDE A LONGER NAME is not a name of its own: `Mountain` and
# `Keep` are not two candidates beside `Mountain Keep`.
assert "Mountain Keep" in names
assert "Mountain" not in names and "Keep" not in names, sorted(names)

# AND THE MULTI-WORD RATIO IS HONEST. `mountain keep` appears in lower case
# once, so the phrase must NOT come back at 1.00 by construction — it is
# counted over every occurrence, not only the capitalised runs that found it.
assert 0.8 <= by["Mountain Keep"]["cap_ratio"] < 1.0, dict(by["Mountain Keep"])

# A PHRASE MAY NOT START ON A JOINER. `the Avoisan` was a candidate on his
# book; `Avoisan` is the name and `the` is an article in front of it.
assert not [n for n in names if n.lower().startswith(("the ", "of "))], \
    sorted(names)
print("multi-word: found, counted honestly, no joiner start, and its parts "
      "are not counted twice OK")


# --------------------------------------------------- mechanical rulings
assert by["Rhiney"]["ruling"] == "entity", dict(by["Rhiney"])
assert by["Rhiney"]["ruled_owner"] == 2, "already on the record, with its owner"
assert by["Rhiney"]["ruled_kind"] == "character"
# A PLURAL OF AN EXISTING NAME IS THAT NAME. `Wyverns` is the species
# `Wyvern` said in the plural, not a second entity.
assert by["Wyverns"]["ruling"] == "alias", dict(by["Wyverns"])
assert by["Wyverns"]["ruled_owner"] == 1
assert by["Pinklia"]["ruling"] == "entity" and \
    by["Pinklia"]["ruled_by"] == "mechanical"
# A MULTI-WORD NAME ABOVE THE LINE is ruled like any other.
assert by["Duke of Dracons"]["ruling"] == "entity", dict(by["Duke of Dracons"])
assert by["Mountain Keep"]["ruling"] == "entity", dict(by["Mountain Keep"])
print("mechanical: on the record, an alias, a plural, and a multi-word name "
      "OK")


# ------------------------------------ THE RATIO GATES BEING SUGGESTED AT ALL
# His ruling of 2026-09-02, once he had seen the first list: "at least an 80%
# capitalisation rate to be suggested in the first place". Below the line a
# name is not listed, not counted and not put to the model. On his own book
# this took 210 candidates to 102 and the pending list from 112 to 4.
assert "Greylia" not in names, \
    "below the line, and nothing on record answers to it"
assert by["Pinklia"]["cap_ratio"] >= 0.8, "what survives is above the line"

# EXCEPT WHERE THE RECORD ALREADY HOLDS IT, in his words: "if an entity is
# created and approved then it's been created and approved for a reason, this
# gate is just to quickly and cheaply figure out POTENTIAL entities". His own
# `Church` (84 uses at 35%), `Legacy Skill` and `Tier` are this case.
assert "Dryholm" in names, "an entry is an answer, not a suggestion"
assert by["Dryholm"]["cap_ratio"] < 0.8, dict(by["Dryholm"])
assert by["Dryholm"]["ruled_owner"] == 3
print("the ratio gates what is suggested, and what the record holds is "
      "exempt OK")

# AND WHAT NO LONGER QUALIFIES IS SWEPT, or turning the gate on would leave
# every row it now excludes on the screen with stale numbers. A row HE or the
# MODEL ruled is never swept: that is a decision, not a count.
con.execute("INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
            "ruling, ruled_by) VALUES (1,'Vanished',9,0.05,'pending','none')")
con.execute("INSERT INTO cast_candidates (world_id, name, uses, cap_ratio, "
            "ruling, ruled_by) VALUES (1,'HisCall',9,0.05,'word','author')")
con.commit()
swept = census.take(con, 1)
left = {r["name"] for r in con.execute(
    "SELECT name FROM cast_candidates WHERE world_id=1")}
assert "Vanished" not in left, "a stale mechanical row goes"
assert "HisCall" in left, "and a row he ruled stays, whatever its numbers"
assert swept["dropped"] >= 1, swept
# A SECOND COUNT IS A NO-OP: nothing left to sweep, nothing new to find —
# AND IT MUST BE CACHED. The count right after a SWEEPING one is the case that
# broke on his own record: the fingerprint was taken before the census ran and
# stored after it, so a census that swept a row stored a mark for a state that
# no longer existed, and it took THREE runs to settle. This test ran three
# before asserting, which is exactly why it did not see it (2026-09-03).
again = census.take(con, 1)
assert again["dropped"] == 0, again
assert again["candidates"] == swept["candidates"], (again, swept)
assert again.get("cached") is True, (
    "the count after a sweeping one must already be cached; if this fails the "
    "mark is being taken before the sweep it describes")
assert again["chapters"] == 0, "a cached census reads nothing"
print("a recount sweeps what no longer qualifies, keeps his rulings, and is "
      "idempotent OK")


# --------------------------------------------- AND IT DOES NOT READ TWICE
# His report, 2026-09-03: *"I already did a census, so that should absolutely
# be cached unless something changes."* The SCOPE is still every chapter in
# the world — his own ruling, and what gives chapter 1's roster the
# first-appearance data for a name that does not appear until chapter 40 —
# but on his book that was 48 chapters of spaCy for an answer that had not
# moved.
cached = census.take(con, 1)
assert cached.get("cached") is True, cached
assert cached["chapters"] == 0, "a cached census reads nothing"
assert cached["candidates"] == again["candidates"], (cached, again)
# THE BUTTON STILL COUNTS. He pressed it deliberately.
forced = census.take(con, 1, force=True)
assert forced.get("cached") is False and forced["chapters"] > 0, forced
print("a census with nothing changed reads nothing, and the button still "
      "counts OK")


# A NAME HE DELETED STAYS DELETED, and it outranks the count.
con.execute("INSERT INTO tombstones (world_id, kind, value, created_at) "
            "VALUES (1,'entity','Nihola',?)", (time.time(),))
con.commit()
census.take(con, 1)
assert con.execute("SELECT ruling FROM cast_candidates WHERE world_id=1 AND "
                   "name='Nihola'").fetchone()["ruling"] == "banished"
con.execute("DELETE FROM tombstones WHERE value='Nihola'")
con.commit()
print("a tombstoned name is banished by the count, and outranks it OK")


# --------------------------------------------------- 13. THRESHOLDS ARE DIALS
assert "census_uses" in matrix.DIRECT and "census_uses" in profiles.SETTABLE
assert "census_cap" in matrix.DIRECT and "census_cap" in profiles.SETTABLE
assert "census_rule" in matrix.DIRECT and "census_rule" in profiles.SETTABLE
# EVERY PROFILE STATES THEM (rule 5: what the profile owns, the profile
# states). A dial reaching the model that no profile can set is the failure
# this asserts against.
PROFILES = ("max", "strict", "medium", "fast", "draft", "thorough",
            "whoswho", "legacy")
for key in PROFILES:
    dials = profiles.dials_of(key)
    for dial in ("census_rule", "census_uses", "census_cap", "census_floor",
                 "census_batch"):
        assert dial in dials, f"{key} does not state {dial}"
    assert dials["census_rule"] in ("on", "off"), key
for dial in ("census_floor", "census_batch"):
    assert dial in matrix.DIRECT and dial in profiles.SETTABLE, dial
    assert dial in matrix.DEFAULTS, f"{dial} has no default to fall back to"
# HIS RULING: the model rules at scan start on Everything and Exacting.
assert profiles.dials_of("max")["census_rule"] == "on"
assert profiles.dials_of("strict")["census_rule"] == "on"
assert profiles.dials_of("medium")["census_rule"] == "off"
assert profiles.dials_of("fast")["census_rule"] == "off"

# THE RATIO IS A HARD GATE ON EVERY PROFILE. His ruling is flat: "there needs
# to be at least an 80% capitalisation rate to be suggested in the first
# place". NO profile ships a floor below its cap, and the regression this
# guards against is a real one — reading "things that fail the machine test
# should still have a chance on max" as "names below the ratio" put `The`
# (2,585 uses, 0% capitalised), `To`, `Of` and `And` on his cast list.
for key in PROFILES:
    _u, cap, floor = census._lines(con, profile=key)
    assert floor >= cap, f"{key} would suggest names the ratio rejects"
for key in ("max", "whoswho", "strict", "medium"):
    census.take(con, 1, profile=key)
    listed = {r["name"] for r in con.execute(
        "SELECT name FROM cast_candidates WHERE world_id=1")}
    assert "Greylia" not in listed, \
        f"{key}: a name below the ratio is not a name"

# WHAT "FAILS THE MACHINE TEST" MEANS is the other case: a name that CLEARS
# the ratio and the mechanics still decline to call — a title, a noise, a
# function word. Those ARE nominated, and `census_rule` decides whether the
# model is asked about them.
census.take(con, 1)
still = {r["name"]: r for r in con.execute(
    "SELECT * FROM cast_candidates WHERE world_id=1 AND ruling='pending'")}
assert "King" in still and "Hmm" in still, sorted(still)
assert all(r["cap_ratio"] >= 0.8 for r in still.values()), \
    "everything nominated cleared the ratio"

# The floor stays a dial, for a run that deliberately goes looking — but it is
# not a profile's normal lever, which is what the loop above pins.
matrix.set_dial(con, "profile", "medium", "census_floor", "0.0")
census.take(con, 1, profile="medium")
assert "Greylia" in {r["name"] for r in con.execute(
    "SELECT name FROM cast_candidates WHERE world_id=1")}
matrix.set_dial(con, "profile", "medium", "census_floor", "")
# A FLOOR ABOVE THE CAP IS A BAND THAT RUNS BACKWARDS, read as "nominate
# nothing the mechanics would not rule" rather than obeyed literally.
matrix.set_dial(con, "profile", "medium", "census_floor", "0.99")
assert census._lines(con, profile="medium")[2] == 0.8
matrix.set_dial(con, "profile", "medium", "census_floor", "")
census.take(con, 1)
assert "Greylia" not in {r["name"] for r in con.execute(
    "SELECT name FROM cast_candidates WHERE world_id=1")}
# HOW MANY NAMES RIDE IN ONE CALL is a dial too, beside `citation_batch`.
matrix.set_dial(con, "profile", "medium", "census_batch", "2")
assert census.dial(con, "census_batch", census.BATCH, profile="medium") == 2
matrix.set_dial(con, "profile", "medium", "census_batch", "")
print("the ratio gates on every profile; what clears it and the mechanics "
      "decline is nominated; the floor and the batch are dials OK")

# AND THE LINES MOVE. At three uses and 80% the Keep is pending; drop the
# ratio line and the count rules it.
matrix.set_dial(con, "profile", "medium", "census_cap", "0.5")
uses_line, cap_line, floor_line = census._lines(con, profile="medium")
assert (uses_line, cap_line) == (3, 0.5), (uses_line, cap_line)
# And the floor follows the cap down, because it may never sit above it.
assert floor_line == 0.5, floor_line
census.take(con, 1, profile="medium")
assert con.execute("SELECT ruling FROM cast_candidates WHERE world_id=1 AND "
                   "name='Mountain Keep'").fetchone()["ruling"] == "entity"
matrix.set_dial(con, "profile", "medium", "census_cap", "")
census.take(con, 1)
print("thresholds: three uses and 80% by default, and both are real dials OK")


# --------------------------------------------------- 12. THE MODEL RULES
class _Fake:
    """Answers the census question, and gets four things deliberately wrong
    so the Python check has something to catch."""
    supports_schema = True
    seen: list = []

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        _Fake.seen.append(prompt)
        return {"text": """{"rulings": [
            {"name": "Hmm", "is": "word"},
            {"name": "King", "is": "title"},
            {"name": "Queen", "is": "entity", "kind": "character"},
            {"name": "Wow", "is": "entity", "kind": "spaceship"},
            {"name": "Never Asked About", "is": "entity", "kind": "character"},
            {"name": "Sir", "is": "alias", "of": "Nobody At All"}
        ]}""", "input_tokens": 1, "output_tokens": 1, "estimated": False}


waiting_before = len(census.pending(con, 1))
res = matrix.resolve(con, "census", model="m", profile="max")
got = census.rule(con, 1, model="m", provider=_Fake(), res=res)
after = {r["name"]: r for r in con.execute(
    "SELECT * FROM cast_candidates WHERE world_id=1")}

assert got["asked"] == waiting_before and got["ruled"] >= 3, got
assert after["Queen"]["ruling"] == "entity"
assert after["Queen"]["ruled_kind"] == "character"
assert after["Queen"]["ruled_by"] == "model"
assert after["Hmm"]["ruling"] == "word"
assert after["King"]["ruling"] == "title"
# A KIND OUTSIDE THE WORLD'S OWN LIST IS IGNORED, not written.
assert after["Wow"]["ruling"] == "entity" and \
    after["Wow"]["ruled_kind"] is None, dict(after["Wow"])
# A NAME THAT WAS NOT ASKED ABOUT CANNOT BE RULED.
assert "Never Asked About" not in after
# AN ALIAS OF NOTHING IS NOT AN ALIAS. It stays pending rather than pointing
# at air - the mechanics nominated it and the model did not settle it.
assert after["Sir"]["ruling"] == "pending", dict(after["Sir"])
assert "seen: " in _Fake.seen[0], "the evidence reaches the prompt"
assert "uses in the book" in _Fake.seen[0]
print("the model's ruling: checked in Python, four ways OK")

# A COUNT AFTER A RULING LEAVES THE RULING ALONE, and so does a later batch.
census.take(con, 1)
assert con.execute("SELECT ruling, ruled_by FROM cast_candidates WHERE "
                   "world_id=1 AND name='Hmm'").fetchone()["ruling"] == "word"
print("a recount refreshes the numbers and never overwrites a ruling OK")


# --------------------------------------------------- an absent check is absent
class _Broken:
    supports_schema = True

    def complete(self, *a, **k):
        raise RuntimeError("the backend fell over")


con.execute("UPDATE cast_candidates SET ruling='pending', ruled_by='none' "
            "WHERE world_id=1 AND name='Hmm'")
con.commit()
broke = census.rule(con, 1, model="m", provider=_Broken(), res=res)
assert broke["failed"] >= 1 and broke["ruled"] == 0, broke
assert con.execute("SELECT ruling FROM cast_candidates WHERE world_id=1 AND "
                   "name='Hmm'").fetchone()["ruling"] == "pending"
print("a failed batch leaves its names pending: an unavailable check is an "
      "absent check, never a pass OK")

# Put the model's ruling back, since the block above unruled it deliberately.
con.execute("UPDATE cast_candidates SET ruling='word', ruled_by='model' "
            "WHERE world_id=1 AND name='Hmm'")
con.commit()


# --------------------------------------------------- 11. THE DOOR CREATES
# The census RULES. Nothing above created a single entity.
assert con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=1"
                   ).fetchone()["n"] == 3, "the census created nothing"
print("creation: the census ruled every name and created none of them OK")

# A NAME THE CENSUS RULED AN ALIAS BECOMES A MENTION OF ITS OWNER, so the
# caller that wanted an entity gets the one the name actually means.
assert extract.new_entity(con, 1, "Wyverns", "faction", model="m",
                          tier="strict") == 1
assert con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=1 AND "
                   "name='Wyverns'").fetchone()["n"] == 0

# A WORD OR A TITLE IS REFUSED.
assert extract.new_entity(con, 1, "Hmm", "concept", model="m",
                          tier="strict") == 0
assert extract.new_entity(con, 1, "King", "character", model="m",
                          tier="strict") == 0

# A KIND THE MODEL RULED WINS over the caller's guess - it was ruled with the
# whole book in front of it, and one chapter's reply is a narrower view.
qn = extract.new_entity(con, 1, "Queen", "concept", model="m", tier="strict")
assert qn, "an entity the census ruled worth an entry is created"
assert con.execute("SELECT type FROM entities WHERE id=?", (qn,)
                   ).fetchone()["type"] == "character"

# A MECHANICAL RULING DOES NOT retype anything: a count knows a name is a
# name, not what kind of thing it is.
assert by["Pinklia"]["ruled_by"] == "mechanical"
pk = extract.new_entity(con, 1, "Pinklia", "concept", model="m", tier="strict")
assert con.execute("SELECT type FROM entities WHERE id=?", (pk,)
                   ).fetchone()["type"] == "concept"
print("the door: an alias is its owner, a word and a title are refused, and "
      "only a ruled kind retypes OK")

# A REFUSAL MUST NOT HOLD THE WRITE LOCK. `instrument.log` writes and does
# not commit - its callers do - so a refusal that logged and returned left an
# open write transaction, and the next writer ANYWHERE in the app waited out
# `busy_timeout` and failed with "database is locked". Found by this file:
# the cast list's own routes were the next writer. Same shape as findings 12e
# and 20 - a tidy-up placed where it cannot run.
extract.new_entity(con, 1, "Hmm", "concept", model="m", tier="strict")
assert not con.in_transaction, "a refused entity left a write lock open"
extract.new_entity(con, 1, "King", "character", model="m", tier="strict")
assert not con.in_transaction, "a refused title left a write lock open"
con.execute("INSERT OR IGNORE INTO tombstones (world_id, kind, value, "
            "created_at) VALUES (1,'entity','Pinklia',?)", (time.time(),))
con.commit()
assert extract.new_entity(con, 1, "Pinklia", "character", model="m",
                          tier="strict") == 0
assert not con.in_transaction, "a tombstoned name left a write lock open"
con.execute("DELETE FROM tombstones WHERE value='Pinklia'")
con.commit()
print("a refusal commits its own log line, so it cannot hold the write lock "
      "OK")


# --------------------------------------------------- the roster carries it
body, _meta = extract.build_prompt(con, "chapter", 2, 1, ["entities"])
assert "counted every one of them across the whole book" in body, body[:600]
assert "Nihola" in body and "first appears Ch 2" in body, body[:900]
print("the roster shows a weak model what the census found, with its numbers "
      "OK")

# AND THE OLD BLOCK IS THE FALLBACK, not deleted (rule 8: unify means port).
from wikimatica import candidates  # noqa: E402
assert callable(candidates.new_entity_candidates)
con.execute("DELETE FROM cast_candidates WHERE world_id=1")
con.commit()
plain, _ = extract.build_prompt(con, "chapter", 2, 1, ["entities"])
assert "match nothing on record" in plain, plain[:600]
census.take(con, 1)
print("a world with no census still gets the old candidate block OK")


# --------------------------------------------------- 9.2 the cast list
from fastapi.testclient import TestClient  # noqa: E402
from wikimatica.app import app  # noqa: E402

c = TestClient(app, follow_redirects=False)

page = c.get("/world/1/cast")
assert page.status_code == 200
assert "Pinklia" in page.text and "Mountain Keep" in page.text
for show in ("pending", "entity", "alias", "title", "word", "banished",
             "missing"):
    assert c.get("/world/1/cast", params={"show": show}).status_code == 200
found = c.get("/world/1/cast", params={"q": "pinkl"})
assert "Pinklia" in found.text and "Nihola" not in found.text

# THE FREE RECOUNT, so the screen is usable before the first scan of a world.
assert c.post("/world/1/cast/count").status_code == 303

cid = con.execute("SELECT id FROM cast_candidates WHERE world_id=1 AND "
                  "name='Hmm'").fetchone()["id"]
assert c.post(f"/world/1/cast/{cid}/rule",
              data={"ruling": "entity", "kind": "character"}).status_code == 303
row = con.execute("SELECT * FROM cast_candidates WHERE id=?", (cid,)).fetchone()
assert row["ruling"] == "entity" and row["ruled_by"] == "author"

# HIS RULING SURVIVES BOTH a recount and a later model batch.
census.take(con, 1)
census.rule(con, 1, model="m", provider=_Fake(), res=res)
row = con.execute("SELECT * FROM cast_candidates WHERE id=?", (cid,)).fetchone()
assert row["ruling"] == "entity" and row["ruled_by"] == "author", dict(row)

# BANISHING WRITES THE TOMBSTONE the door already reads - no second list.
assert c.post(f"/world/1/cast/{cid}/rule",
              data={"ruling": "banished"}).status_code == 303
assert extract.tombstoned(con, 1, "Hmm")
assert extract.new_entity(con, 1, "Hmm", "character", model="m",
                          tier="strict") == 0
# AND LIFTING IT LIFTS THE TOMBSTONE, or the door goes on refusing a name he
# has just said to keep.
c.post(f"/world/1/cast/{cid}/rule", data={"ruling": "entity",
                                          "kind": "character"})
assert not extract.tombstoned(con, 1, "Hmm")

# AN ALIAS NEEDS AN OWNER, and the owner must be in this world.
back = c.post(f"/world/1/cast/{cid}/rule", data={"ruling": "alias"})
assert "Choose" in back.headers.get("location", ""), back.headers
assert c.post(f"/world/1/cast/{cid}/rule",
              data={"ruling": "alias", "owner": "999"}).status_code == 303
assert con.execute("SELECT ruling FROM cast_candidates WHERE id=?", (cid,)
                   ).fetchone()["ruling"] != "alias"
assert c.post(f"/world/1/cast/{cid}/rule",
              data={"ruling": "alias", "owner": "2"}).status_code == 303
assert con.execute("SELECT ruled_owner FROM cast_candidates WHERE id=?", (cid,)
                   ).fetchone()["ruled_owner"] == 2
# AND IT WRITES THE ALIAS. Found on a live run against his own record: ruling
# a name "another name for X" set `ruled_owner` and changed NOTHING else, so
# the next scan went on treating it as a name of its own — the whole failure
# the ruling exists to correct. The entity ruling creates; this one must too.
made = con.execute("SELECT * FROM aliases WHERE entity_id=2 AND alias=? "
                   "COLLATE NOCASE", ("Hmm",)).fetchone()
assert made, "the alias row was not written"
# SITUATIONAL, because a name he is redirecting is one the book uses loosely,
# and situational is the scope that may have several owners (plan 4.3).
assert made["scope"] == "situational", dict(made)
assert made["status"] == "canon" and made["origin"] == "author", dict(made)
# Twice does not make two.
c.post(f"/world/1/cast/{cid}/rule", data={"ruling": "alias", "owner": "2"})
assert con.execute("SELECT COUNT(*) n FROM aliases WHERE entity_id=2 AND "
                   "alias=? COLLATE NOCASE", ("Hmm",)).fetchone()["n"] == 1
# An entity's own name is not an alias of itself.
back2 = c.post(f"/world/1/cast/{cid}/rule",
               data={"ruling": "alias", "owner": "2"})
assert back2.status_code == 303

# A RULING THAT IS NOT ONE is refused rather than written.
bad = c.post(f"/world/1/cast/{cid}/rule", data={"ruling": "maybe"})
assert "not%20a%20ruling" in bad.headers.get("location", ""), bad.headers
print("the cast list: filters, search, the free recount, and an overrule that "
      "outranks every later count OK")

# THE PICKER, EVERYWHERE (plan 9.4). The parity test in `test_picker` fails on
# a new hand-rolled chooser anywhere; this states positively that the three
# choices on this screen are pickers.
tpl = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
       / "cast.html").read_text(encoding="utf-8")
assert "<select" not in tpl and "<datalist" not in tpl, "use the picker"
for name in ("'ruling'", "'kind'", "'owner'"):
    assert f"picker({name}" in tpl, name
print("every chooser on the cast list is the picker OK")

# WHAT ALREADY EXISTS IS MARKED AND SEPARATED (his ruling, 2026-09-02). A
# recount re-rules every mechanical row, so without this the names he has
# already dealt with sit interleaved with the ones he has not.
census.take(con, 1)
page = c.get("/world/1/cast").text
assert ">Not in wiki<" in page and ">In wiki<" in page, \
    "the list is split in two"
assert page.index(">Not in wiki<") < page.index(">In wiki<"), \
    "the new names come first — they are the only rows that change a scan"
assert 'class="cast-here"' in page, \
    "and each row carries the mark, because a heading twenty rows up is not one"
# `Rhiney` is an entity on the record; `Wyverns` is a name FOR one. Both are
# already there, and both belong in the same half.
after_here = page[page.index(">In wiki<"):]
assert "Rhiney" in after_here and "Wyverns" in after_here, \
    "a plural of an existing name counts as already on the record"
before_here = page[:page.index(">In wiki<")]
# `Pinklia` and `Mountain Keep` were created through the door earlier in
# this file, so the name that is still uncreated here is `Nihola`.
assert "Nihola" in before_here, "and a name with no entry is in the other half"
print("what already exists is marked and separated from what does not OK")

# APPLY CREATES IT (his ruling, 2026-09-02, second pass). His ruling on
# question 11 governs what a COUNT may mint on its own; a name he has just
# ruled worth an entry is not a count, and waiting for a scan to reach the
# right chapter is the same waiting in a different coat.
census.take(con, 1)
nid = con.execute("SELECT id FROM cast_candidates WHERE world_id=1 AND "
                  "name='Nihola'").fetchone()["id"]
assert not con.execute("SELECT 1 FROM entities WHERE world_id=1 AND "
                       "name='Nihola'").fetchone(), "not there beforehand"
r = c.post(f"/world/1/cast/{nid}/rule",
           data={"ruling": "entity", "kind": "location"})
assert r.status_code == 303 and "wiki%20now" in r.headers.get("location", ""), \
    r.headers
made = con.execute("SELECT id, type, status, origin FROM entities WHERE "
                   "world_id=1 AND name='Nihola'").fetchone()
assert made, "Apply created it"
assert made["type"] == "location", dict(made)
# CANON AND HIS, not provisional and the machine's: a name he ruled on does
# not go back into the queue to be ruled on again.
assert made["status"] == "canon" and made["origin"] == "author", dict(made)
# The row points at it, so the screen shows it in the other half at once.
assert con.execute("SELECT ruled_owner FROM cast_candidates WHERE id=?",
                   (nid,)).fetchone()["ruled_owner"] == made["id"]
# And a stub article exists, as it does for a name typed into the picker.
assert con.execute("SELECT 1 FROM pages WHERE entity_id=?",
                   (made["id"],)).fetchone(), "a stub was written"
# APPLYING IT TWICE DOES NOT MAKE TWO.
c.post(f"/world/1/cast/{nid}/rule", data={"ruling": "entity",
                                          "kind": "location"})
assert con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=1 AND "
                   "name='Nihola'").fetchone()["n"] == 1

# AND IT LIFTS ITS OWN TOMBSTONE, or `author_entity` would refuse the name he
# is in the middle of reinstating.
c.post(f"/world/1/cast/{nid}/rule", data={"ruling": "banished"})
assert extract.tombstoned(con, 1, "Nihola")
r = c.post(f"/world/1/cast/{nid}/rule", data={"ruling": "entity",
                                              "kind": "location"})
assert r.status_code == 303 and "blocked" not in r.headers.get("location", "")
assert not extract.tombstoned(con, 1, "Nihola")

# ONE IMPLEMENTATION: the picker's inline create takes the same door, so the
# two cannot drift on what an authored entity is.
import inspect  # noqa: E402
from wikimatica.routers import pick as _pick  # noqa: E402
assert "author_entity" in inspect.getsource(_pick.pick_create)
r = c.post("/world/1/pick/entity/create.json",
           data={"name": "Typed In", "etype": "character"})
row = con.execute("SELECT status, origin FROM entities WHERE name='Typed In'"
                  ).fetchone()
assert row["status"] == "canon" and row["origin"] == "author", dict(row)
print("Apply creates the entity, once, as a canon stub he owns OK")

# EVERYTHING THAT GOES TO THE SERVER SAYS SO (his ruling the same day). One
# declarative attribute, read by base.html's shared listener — the count, the
# search, every filter, and every overrule.
assert 'data-loading="Counting names"' in page
# The eight filters and the search all go to the same place, so they all say
# the same word — one name per destination (his UI rules, 2026-09-03).
assert page.count('data-loading="Cast list"') >= 9, \
    "every filter and the search declare where they are going"
assert page.count('data-loading="Ruling ') >= 2, "one per row"
# The RUN keeps its own modal: two at once is one too many.
assert 'data-run-modal="Ruling the undecided names"' in page
base = (Path(__file__).resolve().parent.parent / "wikimatica" / "templates"
        / "base.html").read_text(encoding="utf-8")
assert "form[data-loading]" in base and "a[data-loading]" in base, \
    "the listener is shared, not copied onto each form"
assert "hasAttribute('data-run-modal')" in base, \
    "and it stands aside for a run's own modal"
print("everything that goes to the server raises the loading modal OK")

# THE SECOND TRIGGER, his ruling on question 12: the same code, bookable as a
# run from any profile.
from wikimatica import runner  # noqa: E402
assert callable(runner.start_census)
assert "census" in {t[0] for t in matrix.CALLS}, "the call is registered"
print("the model's ruling is reachable from the cast list on any profile OK")

# AND EVERY INPUT INVALIDATES IT. A cache is only as honest as its list of
# inputs, and each of these was found by a test failing when it was missing.
def _fresh(change, *args):
    """Apply a change and assert the next census actually reads."""
    change(*args)
    con.commit()
    got = census.take(con, 1)
    assert got.get("cached") is False, f"stale cache after {change.__name__}"
    return got

def a_tombstone():
    con.execute("INSERT OR IGNORE INTO tombstones (world_id, kind, value, "
                "created_at) VALUES (1,'entity','Cachebuster',?)",
                (time.time(),))

def an_entity():
    con.execute("INSERT INTO entities (world_id, name, type, status) "
                "VALUES (1,'Cacheworld','concept','canon')")

def an_alias():
    eid = con.execute("SELECT id FROM entities WHERE world_id=1 LIMIT 1"
                      ).fetchone()["id"]
    con.execute("INSERT INTO aliases (entity_id, alias, approved) "
                "VALUES (?,'Cachealias',1)", (eid,))

def the_text():
    con.execute("UPDATE chapters SET text = text || ' Cachetext follows.' "
                "WHERE id=1")

for _fn in (a_tombstone, an_entity, an_alias, the_text):
    _fresh(_fn)
print("a census with nothing changed reads nothing, the button still counts, "
      "and every input it reads invalidates the cache OK")


con.close()
print("all census tests passed")
