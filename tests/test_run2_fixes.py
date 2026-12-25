"""The five fixes from run 2's post-mortem (2026-09-06) — his first full
Cydonia scan, his "fix everything".

  1  The payoff answered 0 of 83 because the prompt's schema-rendered shape
     example IS a worked "no" for a boolean ask, and 72 of 83 replies were
     it echoed byte-for-byte. The shape now rides only where no grammar
     constrains the reply.
  2  The end-of-scan cleanup deleted 29 cross-type ties the door had
     deliberately admitted (`pet`, `member_of`, `is_from`...): the prune
     predates P4a's table and knew only type equality. It asks `ties.place`
     now, and refiles as `other` rather than deleting (rule 4).
  3  Every row and resolution said `profile: ''` — the stamp sites read a
     DIAL named profile while the name lives in the resolution's scopes.
  4  Events and relationships could never promote under the reading basis:
     the citation check reads FACT claims only, so 91% of the run's event
     citations were `lexical` and 0 of 1,136 could clear the 0.50 bar. A
     kind no pass reads scores on the python basis, whatever the regime
     says — an unavailable check is an absent check.
  5  Test hygiene: the suite wrote ~900 call logs into the LIVE call_logs/
     (model "m" and fake-model), crowding his run's own evidence out at
     LOG_KEEP. Every test that touches a real provider class redirects
     `base.LOG_DIR` now, and this file enforces it.
"""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db  # noqa: E402
import wikimatica.db_next as dn  # noqa: E402

_TMP = Path(tempfile.mkdtemp()) / "t.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

from wikimatica.providers import base as _pbase  # noqa: E402

_pbase.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"

from wikimatica import (anchors, call, confidence, extract,  # noqa: E402
                        extraction, matrix, threadcheck, ties)

SRC = Path(__file__).resolve().parent.parent / "wikimatica"
con = db.connect()
matrix.seed_calls(con)
con.executescript(
    "INSERT INTO worlds (id, name) VALUES (1,'W');"
    "INSERT INTO stories (id, world_id, name) VALUES (1,1,'S');"
    "INSERT INTO works (id, story_id, title) VALUES (1,1,'B');")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1,1,1,'Utarou keeps Rhiney close. The keep stands on the "
            "hill. May serves the crown.')")
con.commit()
anchors.build(con, "chapter", 1)
IDX = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1")}


class Fake:
    """Remembers the prompt it was sent; answers what it is told."""

    def __init__(self, reply, supports=True):
        self.reply, self.prompt = reply, ""
        self.supports_schema = supports

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        self.prompt = prompt
        return {"text": json.dumps(self.reply), "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


BOOL_SCHEMA = {"type": "object",
               "properties": {"ok": {"type": "boolean"}},
               "required": ["ok"]}
res = matrix.resolve(con, "citation-check", model="m", profile="max")

# ------------------- 1. THE SHAPE RIDES ONLY WHERE NO GRAMMAR CONSTRAINS
f = Fake({"ok": True}, supports=True)
parsed, _r, _u = call.ask(con, "citation-check", "Is it so?",
                          schema=BOOL_SCHEMA, model="m", provider=f, res=res)
assert parsed == {"ok": True}
assert call.SHAPE_LINE not in f.prompt, (
    "a constrained call must carry no shape example - the grammar already "
    "guarantees the shape, so the example is pure bias, and 72 of run 2's "
    "83 payoff replies were it echoed byte-for-byte")
assert "false" not in f.prompt, "no worked boolean answer to copy"

f = Fake({"ok": True}, supports=False)
call.ask(con, "citation-check", "Is it so?", schema=BOOL_SCHEMA,
         model="m", provider=f, res=res)
assert call.SHAPE_LINE in f.prompt, (
    "an UNCONSTRAINED backend still needs the shape in words")

f = Fake({"ok": True}, supports=True)
call.ask(con, "citation-check", "Is it so?", schema=BOOL_SCHEMA, model="m",
         provider=f, res=res, constrain=False)
assert call.SHAPE_LINE in f.prompt, (
    "constrain=False deliberately drops the grammar, so the words must ride")

# And no template writes its own example any more - the drift this guards.
for mod in ("threadcheck.py", "secondlook.py"):
    body = (SRC / mod).read_text(encoding="utf-8")
    assert call.SHAPE_LINE not in body, (
        f"{mod} embeds a shape example again - for a boolean ask that is a "
        "worked answer, and run 2's payoff copied it 83 times")
print("the shape example rides only where no grammar constrains the reply OK")

# The summary counts questions once: run 2 said 'over 83' under a headline
# promising 42, because both directions were summed into one number.
pay_src = (SRC / "threadcheck.py").read_text(encoding="utf-8")
assert "asked - before_asked" in pay_src
assert "also read back before their asking" in pay_src
print("the payoff summary counts questions once, both directions named OK")

# ----------------------- 2. THE PRUNE ASKS THE TABLE, AND REFILES NOT DELETES
for eid, name, kind in ((1, "Utarou", "character"), (2, "Rhiney", "species"),
                        (3, "Dryholm", "location"), (4, "Watch", "faction"),
                        (5, "Cooking Magic", "skill")):
    con.execute("INSERT INTO entities (id, world_id, name, type) VALUES "
                "(?,1,?,?)", (eid, name, kind))
rels = [
    (1, 1, 2, "pet", "ai"),          # character keeps species: the table's own
    (2, 1, 4, "member_of", "ai"),    # character in faction: cross-type BY DESIGN
    (3, 1, 3, "is_from", "ai"),      # character from place
    (4, 1, 5, "has", "ai"),          # a custom kind is never refused
    (5, 1, 3, "family", "ai"),       # character-location family: unplaceable
    (6, 1, 3, "romantic", "authorial"),  # his row: never touched
]
for rid, a, b, t, auth in rels:
    con.execute("INSERT INTO relationships (id, entity_a, entity_b, type, "
                "authority) VALUES (?,?,?,?,?)", (rid, a, b, t, auth))
con.commit()
changed = extraction.prune_cross_type_relationships(con, 1)
assert changed == 1, f"only the unplaceable tie is touched, got {changed}"
left = {r["id"]: (r["type"], r["note"]) for r in con.execute(
    "SELECT id, type, note FROM relationships")}
assert left[1][0] == "pet" and left[2][0] == "member_of" \
    and left[3][0] == "is_from", (
    "the door admitted these ON PURPOSE - run 2's cleanup deleted 29 of "
    "them and not one member_of/is_from/lives_in row survived the book")
assert left[4][0] == "has", "a custom kind (his `skill`) is not cross-type"
assert left[5][0] == "other" and "family" in (left[5][1] or ""), (
    "an unplaceable tie is REFILED as other with the why - rule 4: never "
    "delete the model's committed relationship")
assert left[6][0] == "romantic", "an author row is his to unmake, not ours"
# Idempotent: a second pass finds nothing left to refile.
assert extraction.prune_cross_type_relationships(con, 1) == 0
print("the prune asks ties.place and refiles as other, deleting nothing OK")

# ------------------------------- 3. THE PROFILE STAMP READS THE SCOPES
assert res.profile == "max", res.profile
assert matrix.resolve(con, "citation-check", model="m").profile == ""
matrix.record(con, res, run_id=None, model="m")
row = con.execute("SELECT profile FROM call_resolutions ORDER BY id DESC "
                  "LIMIT 1").fetchone()
assert row["profile"] == "max", (
    "run 2 left 1,661 resolution rows saying profile '' while the run "
    "demonstrably resolved under Everything")
eid = extract.new_entity(con, 1, "Pinklia", "character", model="m",
                         tier=res.tier, profile=res.profile)
assert con.execute("SELECT profile FROM entities WHERE id=?",
                   (eid,)).fetchone()["profile"] == "max"
# Every intake stamp site reads the scope, not a dial that does not exist.
intake_src = (SRC / "intake.py").read_text(encoding="utf-8")
assert 'res.get("profile"' not in intake_src, (
    "a stamp site reads res.get('profile') again - that is a DIAL named "
    "profile, which does not exist, and it is why every fact of run 2 "
    "says profile ''")
assert intake_src.count('getattr(res, "profile", "")') >= 5
print("the profile a row was made under is stamped from the scopes OK")

# ------------- 4. A KIND NO PASS READS SCORES ON THE PYTHON BASIS
assert confidence.reading_covers("fact")
assert not confidence.reading_covers("event")
assert not confidence.reading_covers("relationship")

con.execute("INSERT INTO facts (id, entity_id, statement, status, origin) "
            "VALUES (1,1,'Utarou keeps Rhiney close.','provisional','ai')")
con.execute("INSERT INTO events (id, story_id, chapter_id, description, "
            "status, origin) VALUES (1,1,1,'May serves the crown.',"
            "'provisional','ai')")
con.commit()
anchors.cite(con, "fact", 1, IDX[1], cited_by="model", certainty=0.9)
anchors.cite(con, "event", 1, IDX[3], cited_by="lexical")

confidence.apply(con, "fact", 1, regime="model")
confidence.apply(con, "event", 1, regime="model")
frow = con.execute("SELECT confidence, confidence_regime FROM facts "
                   "WHERE id=1").fetchone()
erow = con.execute("SELECT confidence, confidence_regime FROM events "
                   "WHERE id=1").fetchone()
assert frow["confidence_regime"] == "model", (
    "a fact IS read by the citation check, so the reading basis stands")
assert erow["confidence_regime"] == "python", (
    "an event's citations are read by NOTHING, so scoring it on the "
    "reading basis measures an absence - run 2's 990 events averaged 0.21 "
    "and none could ever clear the bar")
assert erow["confidence"] > 0.21, (
    "the python basis actually measures the lexical anchoring the row has")

# A row already stamped `model` before this existed (run 2's events) is
# scored on the honest basis by `current`, and `rescore` corrects the stamp.
con.execute("UPDATE events SET confidence_regime='model', confidence=0.18, "
            "model_self_report=NULL WHERE id=1")
con.commit()
value, _bd = confidence.current(con, "event", 1)
assert value > 0.21, "a legacy model stamp must not starve the number"
confidence.rescore(con, kinds=("event",))
erow = con.execute("SELECT confidence, confidence_regime FROM events "
                   "WHERE id=1").fetchone()
assert erow["confidence_regime"] == "python", (
    "two measurements must not wear one name: the stamp says what "
    "actually measured the row")
print("the reading basis covers what a pass actually reads, and no more OK")

# ------------------------------ 5. NO TEST WRITES INTO THE LIVE call_logs/
# Enforced, not promised: any test that names a real provider class must
# redirect base.LOG_DIR. The suite had written ~900 model-"m" and fake-model
# records into his real directory, and LOG_KEEP pruned his run's own logs
# to make room for them.
_PROVIDER = re.compile(
    r"(OpenAICompat|AnthropicApi|GeminiApi|ClaudeCli|AgentCli)Provider\(")
for path in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
    body = path.read_text(encoding="utf-8-sig")
    if _PROVIDER.search(body):
        assert "LOG_DIR" in body, (
            f"{path.name} touches a real provider class without redirecting "
            "base.LOG_DIR - its call logs land in the developer's live "
            "call_logs/ and crowd his own evidence out")
print("every test that touches a real provider redirects its call logs OK")

print("all run-2 fix tests passed")
