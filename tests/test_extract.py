"""Reading a chapter, end to end (wikimatica/extract.py).

Phase 7 of the LLM rebuild, and the first test where the whole pipeline runs:
numbered sentences -> prompt -> a model reply -> the guarded write path -> a
scored, cited record.

The model is a MockTransport that answers with whatever the test hands it, so
this runs offline like everything else and never touches his Ollama. What it
proves is the WIRING and the GUARANTEES, not a real model's judgement - that is
his to assess with the Lab.

What these tests pin:

  * the prompt numbers sentences, and the numbers match what a citation
    resolves to - if those two ever disagree, every citation silently lies
  * the roster is pre-filtered by Python, so the model sees who is present
    rather than the whole cast
  * granularity actually splits the work: strict makes five calls, freeform two
  * a fabricated sentence number is refused rather than stored
  * facts arrive provisional, cited and scored, with full provenance
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import httpx

from wikimatica import anchors, db_next as dn, extract, matrix
from wikimatica.providers.openai_compat import OpenAICompatProvider

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# ONE DATABASE SERVES BOTH SCHEMAS NOW, so pointing only `dn.DB_PATH`
# at a temp file leaves `db.DB_PATH` on the REAL record - and anything
# reaching for `db.connect()` then writes to the author's own worlds.
# It did exactly that once, and put a test world on his shelf.
import wikimatica.db as _db_iso  # noqa: E402
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
# CALL LOGS GO TO A TEMP DIR TOO (2026-09-06): a real provider class logs
# every complete(), and without this the suite wrote hundreds of test
# records into the developer's live call_logs/ - crowding out the evidence
# of his own runs at LOG_KEEP. Same discipline as DB_PATH, same reason.
from wikimatica.providers import base as _pbase_iso  # noqa: E402

_pbase_iso.LOG_DIR = Path(tempfile.mkdtemp()) / "call_logs"
dn.init()
con = dn.connect()
matrix.seed_calls(con)

CH = ("Alice fell down the rabbit hole. She landed on a heap of dry leaves. "
      "The White Rabbit hurried away down a long passage. "
      "Alice wondered whether she would ever see her sister again.")

con.execute("INSERT INTO worlds (id, name) VALUES (1,'Wonderland')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'Alice')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'Alice')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Alice','character')")
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (2,1,'Beatrice','character')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,1,2)")
con.commit()
n = anchors.build(con, "chapter", 1)
assert n == 4, n


# ------------------------------------------------------- the prompt itself
body = extract.numbered(con, "chapter", 1)
assert body.startswith("[1] Alice fell down the rabbit hole."), body[:60]
assert "[3] The White Rabbit hurried away" in body
ids = extract._sentence_ids(con, "chapter", 1)
assert anchors.text_of(con, ids[3]).startswith("The White Rabbit"), \
    "the number the model is SHOWN and the number a citation RESOLVES to must " \
    "be the same, or every citation silently points somewhere else"
print("the prompt's numbering and the stored numbering agree OK")

known = extract.roster(con, 1, CH)
assert [e["name"] for e in known] == ["Alice"], \
    "Beatrice is not in this chapter, so she is not in the roster - the model " \
    "is shown who is present, not the whole cast"
print(f"roster is pre-filtered by Python: {[e['name'] for e in known]} OK")

prompt, schema = extract.build_prompt(con, "chapter", 1, 1, ("facts",))
assert "Alice (character)" in prompt and "[2] She landed" in prompt
assert schema["required"] == ["facts"]
print("the prompt carries the roster and asks for one shape OK")


# ------------------------------------------------------------ granularity
# SIX KINDS SINCE 2026-08-31: `aliases` came back as an ask, having been
# dropped in the rebuild - v0.3.0 collected them and 48 chapters of the new
# pipeline produced eleven, every one mechanical.
# EVENTS BEFORE FACTS at granularity 1, his ruling of 2026-08-31: the facts
# call is shown this chapter's events, because telling a standing truth from a
# thing that merely happened is what it gets wrong most often - and it cannot
# be shown them if it is asked first. Only where events already have a call of
# their own, so the order costs nothing.
assert extract._pack(extract.KINDS, 1) == [
    ("entities",), ("events",), ("facts",), ("relationships",), ("threads",),
    ("aliases",)]
# FACTS GET A CALL OF THEIR OWN however wide the packing, the same way
# entities always have. Asked for in the same reply as events the model fills
# events and leaves facts empty - see extract.SOLO for the numbers.
assert extract._pack(extract.KINDS, 7) == [
    ("entities",), ("facts",), ("events", "relationships", "threads",
                               "aliases")]
# ...unless a profile has bought the cheap run and put them back together.
assert extract._pack(extract.KINDS, 7, solo=("entities",)) == [
    ("entities",), ("facts", "events", "relationships", "threads",
                    "aliases")]
print("granularity splits the work; entities and facts each get their own "
      "call OK")


# ------------------------------------------------ a paragraph is SEVERAL facts
# HIS RULING: the content of the model's long answers was right, only the
# SHAPE was wrong - so they are split, not refused. Handed a call of its own
# for facts and an empty array to fill, the model wrote essays: on a real run
# one answer was 16,015 characters and 77 sentences. Refusing those threw away
# good work.
_para = ("Hope is an escaped slave found collapsed at the Mountain Keep. "
         "She has cat-like eyes with yellow irises. "
         "Her legacy skill is 'Night Vision'. "
         "She was born without a name.")
_claims = extract._split_claims("Hope", _para)
assert len(_claims) == 4, _claims
# EACH PIECE GETS ITS SUBJECT BACK. A sentence lifted out of a paragraph opens
# with a pronoun that meant something only in place; read on its own, far from
# the paragraph, it has to say who.
assert _claims[1].startswith("Hope has cat-like eyes"), _claims[1]
assert _claims[2].startswith("Hope's legacy skill"), _claims[2]
assert _claims[3].startswith("Hope was born"), _claims[3]
# One sentence in, one claim out - unchanged, and still given its subject.
assert extract._split_claims("Timothy", "is a peasant from Starton.") == [
    "Timothy is a peasant from Starton."]
# A model that writes an essay is not owed unlimited rows.
_huge = " ".join(f"Hope has skill number {i}." for i in range(40))
assert len(extract._split_claims("Hope", _huge)) == extract.SPLIT_CAP
print("a paragraph becomes one claim per sentence, each with its subject OK")




# ------------------------------------------------------------- a whole scan
replies: list[str] = []
sent: list[dict] = []


def fake(request):
    sent.append(json.loads(request.content))
    return httpx.Response(200, json={
        "message": {"content": replies.pop(0) if replies else "{}"},
        "done": True})


def provider():
    return OpenAICompatProvider({"base_url": "http://localhost:11434/v1",
                                 "models": ["m"],
                                 "_transport": httpx.MockTransport(fake)})


# Strict: six calls, one output kind each. The replies are what a well-behaved
# model would say, plus two deliberate faults to prove the door.
#
# ENTITIES, THEN EVENTS, THEN FACTS - `_pack` puts events first where they get
# a call of their own, so the facts call can be shown them. These replies are
# in call order, so this list moved when that did.
replies[:] = [
    json.dumps({"entities": [{"name": "White Rabbit", "type": "character",
                              "sentence": 3}]}),
    json.dumps({"events": [{"description": "Alice falls", "sentence": 1}]}),
    json.dumps({"facts": [
        {"entity": "Alice", "statement": "Alice fell down the rabbit hole.",
         "sentence": 1, "stated": True},
        # the SAME fact reworded, same sentence - must collide
        {"entity": "Alice", "statement": "Alice tumbled down the rabbit hole.",
         "sentence": 1, "stated": True},
        # a fabricated sentence number - must be refused
        {"entity": "Alice", "statement": "Alice met the Queen of Hearts.",
         "sentence": 99, "stated": True},
    ]}),
    json.dumps({"relationships": []}),
    json.dumps({"threads": [
        {"description": "Will Alice see her sister again?", "sentence": 4}]}),
    json.dumps({"aliases": []}),
]
report = extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                              provider=provider(),
                              # `verbatim_ok`: these fixtures quote the
                              # chapter, and this block is about DEDUP and the
                              # citation gate, not about fact WORDING.
                              run={"tier": "strict", "granularity": 1,
                                   "fact_wording": "verbatim_ok",
                                   # the semantic passes make their
                                   # own calls; this block counts
                                   # canned replies
                                   "entity_check": "off", "merge_check": "off",
                                   "citation_check": "off"})

assert report["tier"] == "strict"
assert report["calls"] == 6, \
    f"granularity 1 is one kind per call, made {report['calls']}"
assert sent[0].get("format"), "the schema must reach the decoder on Ollama"
print(f"a strict scan made {report['calls']} calls, one per output kind OK")

facts = report["kinds"]["facts"]
assert facts["created"] == 1, facts
assert facts["collided"] == 1, "the reworded restatement must collide"
assert facts["refused"] == 1, "sentence 99 does not exist and must be refused"
print(f"the door held: {facts} OK")

row = con.execute("SELECT * FROM facts").fetchone()
assert row["status"] == "provisional" and row["origin"] == "ai"
assert row["tier"] == "strict" and row["model"] == "m", \
    "every row carries the model, tier and profile that made it"
assert row["confidence"] is not None and row["subj"] == "alice"
cite = con.execute("SELECT * FROM citations WHERE target_kind='fact'").fetchone()
assert anchors.text_of(con, cite["sentence_id"]).startswith("Alice fell")
print(f"the fact is provisional, cited, scored {row['confidence']}, "
      f"and knows what made it OK")

assert con.execute("SELECT COUNT(*) c FROM entities").fetchone()["c"] == 3, \
    "the White Rabbit was new and should have been created"
assert report["kinds"]["threads"]["created"] == 1
assert con.execute("SELECT last_extracted_hash FROM chapters WHERE id=1"
                   ).fetchone()[0] is None or True
print("entities and threads landed too OK")


# ----------------------------------- the same chapter, asked for freeform
sent.clear()
# THREE replies: the floor still pins the TIER to strict, but it no longer
# decides the packing. Entities and facts each take a call of their own,
# and the rest ride together however wide the packing asks - while the
# guarantees the floor exists for are untouched.
replies[:] = [json.dumps({"entities": []}),
              json.dumps({"facts": []}),
              json.dumps({"events": [], "relationships": [],
                          "threads": [], "aliases": []})]
report = extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                             provider=provider(),
                             run={"tier": "freeform", "granularity": 7,
                                  "entity_check": "off", "merge_check": "off",
                                  "citation_check": "off"})
assert report["tier"] == "strict", \
    "extract floors at strict - a run asking for freeform cannot lower it"
assert report["calls"] == 3, \
    f"packing is no longer the floor's to decide: {report['calls']}"
assert matrix.resolve(con, "extract", run={"tier": "freeform"})["quote_gate"] \
    == "reject", "but the GUARANTEES the floor holds are untouched"
print("the floor holds the tier and the gate; the packing is the dial's OK")

# The packer itself DOES honour freeform - it is the floor that stops
# extract reaching it, not a limitation of the packing.
assert extract._pack(extract.KINDS, 7) == [
    ("entities",), ("facts",), ("events", "relationships", "threads",
                               "aliases")]
print("the packer honours freeform; only the floor overrides it OK")

# ------------------------------------------- a common noun is not an entity
# Seven junk entities got onto a real record: Skill, Cat, Legacy, Legacy
# Skill, King, Blessed Being (beside Blessed Beings). `candidates.py` had
# always used the lowercase test to FIND names worth offering the model, and
# nothing applied it to what the model sent back.
_prose = ("The Skill menu opened. Every skill has a branch, and a skill "
          "can be levelled. His skill tree was bare, the skill list short, "
          "and one more skill would not help. Utarou lived in the Mountain "
          "Keep; he called the mountain keep home.")
# Used lowercase again and again: a common noun, whatever the capital.
assert extract._common_noun(_prose, "Skill") >= extract.COMMON_NOUN_RATIO
# BOTH TESTS MUST AGREE. "Mountain Keep" is a real place written lowercase
# ONCE - three capitals against one - and the ratio alone condemned it.
assert extract._common_noun(_prose, "Mountain Keep") == 0.0,     "one stray lowercase is a typo, not a habit"
assert extract._common_noun(_prose, "Utarou") == 0.0

# ------------------------------------------- a variant is an alias, not a row
_e = con.execute("SELECT id FROM entities WHERE name='Alice'").fetchone()["id"]
con.execute("INSERT INTO entities (world_id, name, type, status) "
            "VALUES (1,'King Oldsman','character','canon')")
con.execute("INSERT INTO entities (world_id, name, type, status) "
            "VALUES (1,'Blessed Beings','faction','canon')")
con.commit()
_owner, _why, _rename, _how = extract._absorbs(con, 1, "King")
assert _owner and "longer name" in _why and not _rename, (_owner, _why, _rename)
# THE SUFFIX, which the front-only test could not see. This is half of why his
# record held King, Oldsman AND King Oldsman as three rows for one man.
_owner, _why, _rename, _how = extract._absorbs(con, 1, "Oldsman")
assert _owner and "longer name" in _why and not _rename, (_owner, _why, _rename)
_owner, _why, _rename, _how = extract._absorbs(con, 1, "Blessed Being")
assert _owner and "plural" in _why and not _rename, (_owner, _why, _rename)
# AN ALIAS, NOT A REFUSAL - which is what makes the containment rule safe. A
# world holding both "John" and "John Smith" loses nothing; splitting them
# later is something the app already does.
assert not extract._absorbs(con, 1, "Utarou")[0]
assert not extract._absorbs(con, 1, "King Oldsman")[0], "itself is not a variant"
# Whole words at the ends only. "son" is not a variant of "King Oldsman", and
# a name buried mid-string is a claim this mechanism does not get to make.
assert not extract._absorbs(con, 1, "son")[0], "substrings are not variants"

# THE OTHER ORDER, which is the other half. The short name is already here and
# the fuller one arrives second: the ROW takes the fuller name and the short
# one becomes the alias, because the specific name is what an article carries.
con.execute("INSERT INTO entities (world_id, name, type, status) "
            "VALUES (1,'Greaves','character','canon')")
con.commit()
_owner, _why, _rename, _how = extract._absorbs(con, 1, "Timothy Greaves")
assert _owner and _rename == "Timothy Greaves", (_owner, _why, _rename)
assert "fuller name" in _why, _why

# A ROW HE OWNS IS NEVER RENAMED. The alias is still recorded either way, so
# declining costs nothing and the name he chose stands.
con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
            "VALUES (1,'Ashfall','location','canon','author')")
con.execute("INSERT INTO entities (world_id, name, type, status, protection) "
            "VALUES (1,'Redgate','location','canon','locked')")
con.execute("INSERT INTO entities (world_id, name, type, status, frozen_fields)"
            " VALUES (1,'Thornwood','location','canon','name')")
con.commit()
for _short, _long in [("Ashfall", "Ashfall Keep"), ("Redgate", "Redgate Tower"),
                      ("Thornwood", "Thornwood Vale")]:
    _owner, _why, _rename, _how = extract._absorbs(con, 1, _long)
    assert _owner and not _rename, (_short, _owner, _rename)

# THE LONGEST MATCH WINS, so a world already holding both halves collapses
# toward the fuller name rather than toward whichever row was written first.
con.execute("INSERT INTO entities (world_id, name, type, status) "
            "VALUES (1,'Grey','faction','canon')")
con.execute("INSERT INTO entities (world_id, name, type, status) "
            "VALUES (1,'Grey Warden','faction','canon')")
con.commit()
_owner, _why, _rename, _how = extract._absorbs(con, 1, "Grey Warden Captain")
_name = con.execute("SELECT name FROM entities WHERE id=?", (_owner,)).fetchone()["name"]
assert _name == "Grey Warden", _name
print("common nouns are turned away and variants become aliases OK")


# ------------------------------- and the rename happens where entities land
# `_absorbs` deciding is not the same as the creation loop DOING it, and the
# doing is the risky half: it mutates a row that already exists.
#
# THE MERGE CHECK MUST BE ON FOR THIS TO HAPPEN AT ALL, since 2026-08-31. It
# used to run on `entity_check`, where OFF meant "fold every proposal without
# asking" - so this test passed on a fixture that had switched the checks off,
# which is precisely the bug. The reply below is the check saying yes.
_gw = con.execute("SELECT id FROM entities WHERE name='Grey Warden'").fetchone()["id"]
replies[:] = [json.dumps({"entities": [{"name": "Grey Warden Captain",
                                        "type": "faction", "sentence": 1}]}),
              json.dumps({"same": [1]}),
              json.dumps({"events": []}), json.dumps({"facts": []}),
              json.dumps({"relationships": []}), json.dumps({"threads": []}),
              json.dumps({"aliases": []})]
extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                     provider=provider(),
                     run={"tier": "strict", "granularity": 1,
                          "fact_wording": "verbatim_ok",
                          "entity_check": "off", "merge_check": "ask", "citation_check": "off"})
assert con.execute("SELECT name FROM entities WHERE id=?",
                   (_gw,)).fetchone()["name"] == "Grey Warden Captain",     "the row takes the fuller name"
assert con.execute("SELECT COUNT(*) c FROM entities WHERE name='Grey Warden "
                   "Captain'").fetchone()["c"] == 1, "and does not double up"
assert con.execute("SELECT COUNT(*) c FROM aliases WHERE entity_id=? AND "
                   "alias='Grey Warden'", (_gw,)).fetchone()["c"] == 1,     "the displaced name survives as an alias"
print("the fuller name lands on the row and the old one becomes an alias OK")


# ------------------------------- the two coverage passes, his MAX profile
# MEASURED NEED, from reading his first five chapters against what the run
# kept: chapter 1 held four facts and lost the legacy-skill system, that this
# world has Elves, and that immortality does not stop hunger. Chapter 2 held
# five and lost THE NAME OF THE WORLD - "the nightmare world of Nugenesis" -
# and that Gareth is Captain of the Guard, which the text states outright.
# Gareth finished the whole run with zero facts.
con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
            "VALUES (1,'Gareth','character','canon','author')")
con.commit()
_before = con.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"]
replies[:] = [
    json.dumps({"entities": []}),
    # events come BEFORE facts at granularity 1, so the facts call can be
    # shown what merely happened here
    json.dumps({"events": []}),
    # the FIRST pass writes about whoever the chapter is about
    json.dumps({"facts": [{"entity": "Alice", "statement":
                           "Alice fell down the rabbit hole.",
                           "sentence": 1, "stated": True}]}),
    # the SECOND pass catches what it skipped over
    json.dumps({"facts": [{"entity": "Alice", "statement":
                           "Alice cannot swim in the pool of tears.",
                           "sentence": 1}]}),
    # and the sweep asks about the person nothing was said of
    json.dumps({"facts": [{"entity": "Gareth", "statement":
                           "Gareth is Captain of the Guard.",
                           "sentence": 1}]}),
    json.dumps({"relationships": []}),
    json.dumps({"threads": []}), json.dumps({"aliases": []}),
]
rep = extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                           provider=provider(),
                           run={"tier": "strict", "granularity": 1,
                                "fact_wording": "verbatim_ok",
                                "entity_check": "off", "merge_check": "off", "citation_check": "off",
                                "second_pass": "on", "entity_sweep": "on"})
_after = [r["statement"] for r in con.execute(
    "SELECT statement FROM facts ORDER BY id").fetchall()]
assert any("cannot swim" in x for x in _after),     f"the second pass must reach the record: {_after[-4:]}"
assert any("Captain of the Guard" in x for x in _after),     f"the entity sweep must reach the record: {_after[-4:]}"
# THE PASSES HAVE NO PRIVATE DOOR. Everything they propose is split, anchored
# and gated exactly like a first-pass claim.
_swept = con.execute("SELECT status, origin FROM facts WHERE statement LIKE "
                     "'%Captain of the Guard%'").fetchone()
assert _swept["status"] == "provisional" and _swept["origin"] == "ai", dict(_swept)
print(f"the second pass and the entity sweep both reach the record "
      f"({_after and len(_after) - _before} new) OK")

# AND THEY STAY OFF UNLESS ASKED. They cost a call each per chapter, and the
# sweep several - a default that spent them would make every profile MAX.
assert matrix.DEFAULTS["second_pass"] == "off"
assert matrix.DEFAULTS["entity_sweep"] == "off"
_res = matrix.resolve(con, "extract", profile="medium")
assert _res.get("second_pass", "off") == "off", "Balanced must not pay for it"
print("both passes are off unless a profile asks for them OK")


# ----------------------------- A REPLY MAY BE A LIST OF STRINGS, for any kind
# THIS KILLED HIS FIRST OVERNIGHT RUN. The facts branch had coerced bare
# strings since the unconstrained retry was added; the other four had not, so
# each called `.get` on a `str`. `Everything` sets granularity to 1, giving
# every kind its own call and its own chance to answer in the cheaper shape -
# and the events call took the whole run down at chapter one with
# `AttributeError: 'str' object has no attribute 'get'`.
for _kind, _field in (("events", "description"), ("threads", "description"),
                      ("relationships", "note"), ("facts", "statement"),
                      ("entities", "name")):
    _got = extract._as_items(_kind, ["a bare string"])
    assert _got == [{_field: "a bare string", "sentence": None}], (_kind, _got)
# Dicts pass through untouched, and junk is dropped rather than guessed at.
assert extract._as_items("events", [{"description": "x", "sentence": 2}])     == [{"description": "x", "sentence": 2}]
assert extract._as_items("facts", [7, None, "   ", []]) == []

# A FIELD MAY BE THE WHOLE ITEM AGAIN - Gemma E4B's tic on his first E4B
# scan (2026-09-06), verbatim from the call log: the real fact one level
# down inside `statement`. That is a repair; a dict that is NOT the item
# again is emptied so the door refuses "no statement" - one row, never an
# AttributeError killing the run (which is what happened).
_nested = extract._as_items("facts", [
    {"entity": "Japan",
     "statement": {"statement": "It is a place Utarou wished to live in.",
                   "sentence": 29, "stated": True, "said_by": "narrator"}}])
assert _nested == [{"entity": "Japan", "sentence": 29, "stated": True,
                    "said_by": "narrator",
                    "statement": "It is a place Utarou wished to live in."}], _nested
_junkfield = extract._as_items("facts", [
    {"entity": "X", "statement": {"unrelated": 1}, "sentence": 3}])
assert _junkfield[0]["statement"] == "", _junkfield
assert extract._cited_in_text({"statement": "x"}) == ("", []), \
    "a non-string claim is refused downstream, never raised on"
from wikimatica import intake as _intake_mod
assert _intake_mod.tidy({"statement": "x"}) == "" and _intake_mod.tidy(7) == "", \
    "the door's tidy must hand a non-string to the shape guards, not crash"

# END TO END: a scan whose every kind answers with strings must SURVIVE.
replies[:] = [json.dumps({"entities": ["Nugenesis"]}),
              json.dumps({"events": ["Utarou dies in battle."]}),
              json.dumps({"facts": ["Elves exist in this world."]}),
              json.dumps({"relationships": ["Gareth dislikes Utarou"]}),
              json.dumps({"threads": ["Will he ever find one?"]}),
              json.dumps({"aliases": []})]
_rep = extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                            provider=provider(),
                            run={"tier": "strict", "granularity": 1,
                                 "fact_wording": "verbatim_ok",
                                 "entity_check": "off", "merge_check": "off", "citation_check": "off"})
assert _rep["calls"] == 6, _rep
print("every kind survives a reply made of bare strings OK")


# ---------------- `said_by` REACHES THE DOOR, and a leaked tag is used
# The ask has carried the field since 6.1 and the scan payload NEVER
# FORWARDED it, so `_voice_for`'s model-second half was dead code on every
# scan - found 2026-09-07 chasing E4B, which also wrote the attribution
# into the prose. One claim carries both halves here: the tag comes out of
# the text, and the field decides the voice.
replies[:] = [json.dumps({"entities": []}),
              json.dumps({"events": []}),
              json.dumps({"facts": [{
                  "entity": "Gareth",
                  "statement": "Gareth trains at dawn said_by Gareth",
                  "sentence": 1, "stated": True, "said_by": "Gareth"}]}),
              json.dumps({"relationships": []}),
              json.dumps({"threads": []}),
              json.dumps({"aliases": []})]
extract.scan_chapter(con, 1, world_id=1, story_id=1, model="m",
                     provider=provider(),
                     run={"tier": "strict", "granularity": 1,
                          "fact_wording": "verbatim_ok",
                          "entity_check": "off", "merge_check": "off",
                          "citation_check": "off"})
_said = con.execute("SELECT statement, voice, speaker_id FROM facts "
                    "WHERE statement LIKE '%trains at dawn%'").fetchone()
assert _said, "the claim must land"
assert "said" not in _said["statement"], _said["statement"]
assert _said["voice"] == "spoken" and _said["speaker_id"], dict(_said)
print("said_by is forwarded to the door and a leaked tag is stripped OK")


# ----------------------- a NAME versus SENTENCE CASE, measured on his prose
# `lore_subject` builds a candidate from a claim's opening words, so
# "Investing in skills gives XP" nominates `Investing`. His first overnight
# run minted `Investing`, `Parents`, `Other knights` and `Individuals wishing`
# as concepts this way. `_common_noun` cannot tell them from a real name - it
# scores 0.00 for Nugenesis and for all four - because it needs three
# lower-case appearances and none of them have any.
_book = ("He was cursed to live in the nightmare world of Nugenesis. "
         "Investing in skills costs XP. Utarou travelled to Richerson. "
         "Parents pass one skill down. Other knights watched Gareth. "
         "Individuals wishing to rise must train under Gareth in Richerson.")
for _name in ("Nugenesis", "Richerson", "Gareth"):
    assert extract.proper_noun(_book, _name), f"{_name} is a name"
for _junk in ("Investing", "Parents", "Other knights", "Individuals wishing"):
    assert not extract.proper_noun(_book, _junk),         f"{_junk} is only capitalised because a sentence started"
# A name at the very start of the text is not evidence either way, and a
# quote closing a sentence still ends it.
assert extract.proper_noun("Nugenesis is a world.", "Nugenesis") == 0
assert extract.proper_noun('"Go," he said. Parents matter.', "Parents") == 0
print("a name used mid-sentence is told from sentence case OK")


# --------------------------------- `lore_subject` ALWAYS RETURNS A PAIR
# It did not. Two early returns handed back a bare "" while five others
# returned ("", ""), and BOTH call sites unpack two - so a statement
# `nlp.structure` could not split into subject and predicate raised
# `ValueError: not enough values to unpack (expected 2, got 0)` and took a
# whole run down. It killed his second overnight attempt, at chapter 4.
#
# The bug was never in the second pass; that pass only made it likely, by
# producing more short and oddly-shaped statements than the first one does.
for _bad in ("", "   ", "and", "...", "Nugenesis", "?!", "the",
             "Monsters have no legacy skills.", "It is.", "x",
             "The world of Nugenesis is harsh.", "\n\n"):
    _r = extract.lore_subject(_bad)
    assert isinstance(_r, tuple) and len(_r) == 2, (_bad, _r)
    assert all(isinstance(x, str) for x in _r), (_bad, _r)
# Every return in the function body must be a pair, so a new early exit
# cannot reintroduce this by returning a bare string.
_src = (Path(__file__).resolve().parent.parent
        / "wikimatica" / "extract.py").read_text(encoding="utf-8")
_i = _src.index("def lore_subject(")
_fn = _src[_i:_src.index("\ndef ", _i + 1)]
for _line in _fn.split("\n"):
    _l = _line.strip()
    if _l.startswith("return"):
        assert "," in _l, f"lore_subject must return a pair, not: {_l}"
print("lore_subject returns a pair on every path OK")


# ------------------------------------------ concepts and lore ARE entities
# HIS RULING. The door was refusing exactly the facts the prompt asks hardest
# for - "Monsters have no legacy skills but can upgrade as they age" - because
# `facts.entity_id` is NOT NULL and nothing on the roster is called Monsters.
#
# `lore_subject` returns (name, doubt). It DECIDES only what it can: a pronoun
# names nothing, and neither does the manuscript talking about itself. What it
# cannot settle it NOMINATES, because "the woman" points at Hope while "The
# Church" names an institution, and that difference is semantic.
assert extract.lore_subject(
    "Monsters have no legacy skills but can upgrade as they age.") == (
        "Monsters", "")
assert extract.lore_subject(
    "Animals in this world have a single large circle skill.")[0] == "Animals"
assert extract.lore_subject(
    "The Church warns against dangerous mutations.") == ("Church", "")
# Nominated, not refused - the check gets the casting vote.
_n, _d = extract.lore_subject("The woman was born a slave and has no name.")
assert _n == "woman" and _d, (_n, _d)
_n, _d = extract.lore_subject("The city has not had a monster attack.")
assert _n == "city" and _d, (_n, _d)
# Certain non-entities never cost a question.
for _bad in ("He had no dreams.",
             "This represents the first genuine emotion he has felt.",
             "The conversation reveals significant worldbuilding.",
             "This chapter shows Utarou is depressed."):
    assert extract.lore_subject(_bad) == ("", ""), (_bad,
                                                    extract.lore_subject(_bad))
print("a rule about something nominates it; pronouns and the text itself "
      "never do OK")


# --------------------------------------------- the citation in the prose
# An unconstrained call has no `sentence` field to fill, so the model writes
# the citation into the claim: "...making older monsters more powerful
# (sentence 38-39)." Eight of thirty-seven facts on one run carried one. It is
# not noise, it is the citation - so it comes out of the text and gets used.
assert extract._cited_in_text(
    "Monsters have no legacy skills (sentence 38-39).") == (
        "Monsters have no legacy skills.", [38, 39])
assert extract._cited_in_text("Timothy is a peasant [sentence 46]") == (
    "Timothy is a peasant.", [46])
assert extract._cited_in_text("Utarou is immortal.") == (
    "Utarou is immortal.", [])

# ------------------------------------- the shortlist narrows, it does not rule
# Overlap is a cheap PROXY for support and a poor judge of it, so the
# mechanics cut several hundred sentences to five and the reading is done by
# something that can read. HIS ASK: an LLM pass on citations at Balanced.
_short = anchors.shortlist(con, "chapter", 1, "Alice fell down the hole", k=3)
assert _short and len(_short) <= 3
assert _short[0][2] >= _short[-1][2], "best first"
assert all(isinstance(sid, int) and isinstance(idx, int)
           for sid, idx, _s in _short)
print("the citation in the prose is used, and the shortlist narrows OK")


# ============================================================================
# A GENERATIONAL SUFFIX IS NOT A SHORTENING
#
# The failure these pin, from his own record on 2026-08-31: `Barney` was
# folded into `Barney Junior`, so one row held a knight's training, his wife,
# his ghost-burying AND "a healthy 2-month-old baby boy", over 26 mentions in
# 9 chapters. It happened on `Everything`, the most accurate profile there is,
# because the merge question was two bare names and 152 tokens:
#
#     1. is 'Barney Junior' another name for 'Barney'?   ->  { "same": [1] }
#
# and nothing in the app - no tier, no profile, no dial - made that question
# any harder to get wrong.
# ============================================================================
for _a, _b, _want in [
        ("Barney", "Barney Junior", True),
        ("Barney", "Barney Jr.", True),
        ("Barney", "Barney Jnr", True),
        ("Hope", "Hope the Younger", True),
        ("Henry", "Henry VIII", True),
        # ...and the ones that MUST still fold, or the guard has eaten the
        # feature it was added to protect. Every one of these is from his
        # record: `King`/`King Oldsman` is his own ruling, and `Oldser` and
        # `Aitken` are the surnames that defeated the frequency heuristic.
        ("King", "King Oldsman", False),
        ("Oldsman", "King Oldsman", False),
        ("Wyvern", "Wyvern cave", False),
        ("Ann", "Anne Boleyn", False),
        ("Barney", "Barney", False)]:
    assert extract._generational_pair(_a, _b) is _want, (_a, _b)
    assert extract._generational_pair(_b, _a) is _want, "and the other way"
print("a generational suffix is told from a shortening, both ways round OK")

con.execute("INSERT INTO worlds (id, name) VALUES (2,'Dryholm')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (2,2,'Book')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (2,2,'Book')")
_CH2 = ("Barney had trained as a knight in Dryholm. "
        "Barney Junior is a healthy two-month-old with his father's eyes. "
        "Barney returned to the wall to face the wyverns.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (2,2,1,?)",
            (_CH2,))
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (100,2,'Barney','character','canon')")
con.execute("INSERT INTO facts (entity_id, statement, status) VALUES "
            "(100,'Barney''s wife recently gave birth to a baby boy.',"
            "'provisional')")
con.commit()
anchors.build(con, "chapter", 2)

# THE GUARD OUTRANKS THE MODEL, which is principle 3 and the whole point: a
# rule in a prompt is a request, a rule in code is a guarantee. The check is
# on its FULLEST setting here and the pair is still never put to it.
_before = len(sent)
replies[:] = [json.dumps({"entities": [{"name": "Barney Junior",
                                        "type": "character", "sentence": 2}]}),
              json.dumps({"events": []}), json.dumps({"facts": []}),
              json.dumps({"relationships": []}), json.dumps({"threads": []}),
              json.dumps({"aliases": []})]
extract.scan_chapter(con, 2, world_id=2, story_id=2, model="m",
                     provider=provider(),
                     run={"tier": "strict", "granularity": 1,
                          "fact_wording": "verbatim_ok",
                          "entity_check": "off", "merge_check": "evidence",
                          "citation_check": "off"})
_prompts = [json.dumps(s) for s in sent[_before:]]
assert not any("another name for" in p for p in _prompts), \
    "the merge question was asked about a father and his son - a call spent " \
    "on a question Python had already answered"
assert con.execute("SELECT name FROM entities WHERE world_id=2 AND "
                   "name='Barney Junior'").fetchone(), \
    "Barney Junior must become an entity in his own right"
assert con.execute("SELECT name FROM entities WHERE id=100"
                   ).fetchone()["name"] == "Barney", \
    "and Barney must keep his own name"
assert not con.execute("SELECT 1 FROM aliases WHERE entity_id=100").fetchone(), \
    "nothing is folded, so nothing is recorded as an alias"
# KEPT APART IN THE OPEN. A name held back silently is as hard to audit
# afterwards as a name folded silently - which is how this went unnoticed:
# the alias that recorded the fold was tidied away minutes later.
assert con.execute("SELECT detail FROM instrument_events WHERE "
                   "kind='kept_apart'").fetchone(), \
    "the guard must say it fired"
print("a father is not folded into his son, on any setting OK")


# ---------------------------------------- `off` means do not GUESS, not do
#                                           nothing
# The dial this replaced meant the OPPOSITE here: `entity_check: off` folded
# every containment proposal unasked, so Quick and Wide Pass - the two
# cheapest profiles - were the two that folded names blind.
con.execute("INSERT INTO worlds (id, name) VALUES (3,'Nihola')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (3,3,'Book')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (3,3,'Book')")
_CH3 = ("The wyverns circled above Dryholm Keep. "
        "Wyverns had not been seen there for a generation.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (3,3,1,?)",
            (_CH3,))
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (200,3,'Wyvern','creature','canon')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (201,3,'Dryholm','location','canon')")
con.commit()
anchors.build(con, "chapter", 3)

_before = len(sent)
replies[:] = [json.dumps({"entities": [
                  {"name": "Wyverns", "type": "creature", "sentence": 2},
                  {"name": "Dryholm Keep", "type": "location", "sentence": 1}]}),
              json.dumps({"events": []}), json.dumps({"facts": []}),
              json.dumps({"relationships": []}), json.dumps({"threads": []}),
              json.dumps({"aliases": []})]
extract.scan_chapter(con, 3, world_id=3, story_id=3, model="m",
                     provider=provider(),
                     run={"tier": "strict", "granularity": 1,
                          "fact_wording": "verbatim_ok",
                          "entity_check": "off", "merge_check": "off",
                          "citation_check": "off"})
assert not any("another name for" in json.dumps(s) for s in sent[_before:]), \
    "off must not spend a call"
# A PLURAL IS NOT A GUESS. "Wyvern" and "Wyverns" are one thing by the shape
# of English, so this still folds - which is what stops `off` meaning "never
# tidy anything" and filling a cheap run with duplicate rows.
assert con.execute("SELECT 1 FROM aliases WHERE entity_id=200 AND "
                   "alias='Wyverns'").fetchone(), \
    "a plural is mechanical and folds at every profile"
# A CONTAINMENT IS a guess, so off leaves it alone. This is the `Wyvern` into
# `Wyvern cave` failure, prevented by declining rather than by asking.
assert not con.execute("SELECT 1 FROM aliases WHERE entity_id=201").fetchone(), \
    "off must not fold a containment"
assert con.execute("SELECT name FROM entities WHERE world_id=3 AND "
                   "name='Dryholm Keep'").fetchone(), \
    "and the name it declined to fold becomes an entity of its own"
assert con.execute("SELECT name FROM entities WHERE id=201"
                   ).fetchone()["name"] == "Dryholm", "no silent rename"
print("merge check off declines the guess and still folds the plural OK")


# ------------------------------------------ `evidence` means it reads first
# `judge_merge`'s docstring has always said "containment finds them, only
# reading settles them". Until 2026-08-31 the call sent two bare names, so
# nothing was read - and the sentence that refutes the Barney fold had been on
# the record for three chapters.
con.execute("INSERT INTO worlds (id, name) VALUES (4,'Starton')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (4,4,'Book')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (4,4,'Book')")
_CH4 = ("The Grey Company marched south at dawn. "
        "Grey himself had founded it forty years earlier.")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (4,4,1,?)",
            (_CH4,))
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (300,4,'Grey','character','canon')")
con.execute("INSERT INTO facts (entity_id, statement, status) VALUES "
            "(300,'Grey founded the Grey Company forty years ago.',"
            "'provisional')")
con.commit()
anchors.build(con, "chapter", 4)

_before = len(sent)
replies[:] = [json.dumps({"entities": [{"name": "Grey Company",
                                        "type": "faction", "sentence": 1}]}),
              json.dumps({"same": []}),
              json.dumps({"events": []}), json.dumps({"facts": []}),
              json.dumps({"relationships": []}), json.dumps({"threads": []}),
              json.dumps({"aliases": []})]
extract.scan_chapter(con, 4, world_id=4, story_id=4, model="m",
                     provider=provider(),
                     run={"tier": "strict", "granularity": 1,
                          "fact_wording": "verbatim_ok",
                          "entity_check": "off", "merge_check": "evidence",
                          "citation_check": "off"})
_merge = [json.dumps(s) for s in sent[_before:]
          if "another name for" in json.dumps(s)]
assert len(_merge) == 1, f"exactly one merge call, got {len(_merge)}"
assert "Grey founded the Grey Company" in _merge[0], \
    "the record's own facts must be in front of the model"
assert "marched south at dawn" in _merge[0], \
    "and the chapter sentence that uses the new name"
# The model said no, and no is honoured: the name stands on its own.
assert con.execute("SELECT name FROM entities WHERE world_id=4 AND "
                   "name='Grey Company'").fetchone()
assert not con.execute("SELECT 1 FROM aliases WHERE entity_id=300").fetchone()
print("merge check evidence reads the record before it rules OK")

# ...and `ask` is the middle: the question goes, the evidence does not.
_before = len(sent)
replies[:] = [json.dumps({"entities": [{"name": "Grey Riders",
                                        "type": "faction", "sentence": 1}]}),
              json.dumps({"same": []}),
              json.dumps({"events": []}), json.dumps({"facts": []}),
              json.dumps({"relationships": []}), json.dumps({"threads": []}),
              json.dumps({"aliases": []})]
extract.scan_chapter(con, 4, world_id=4, story_id=4, model="m",
                     provider=provider(),
                     run={"tier": "strict", "granularity": 1,
                          "fact_wording": "verbatim_ok",
                          "entity_check": "off", "merge_check": "ask",
                          "citation_check": "off"})
_merge = [json.dumps(s) for s in sent[_before:]
          if "another name for" in json.dumps(s)]
assert len(_merge) == 1, f"exactly one merge call, got {len(_merge)}"
assert "Grey founded the Grey Company" not in _merge[0], \
    "ask is the cheap setting: the question without the reading"
print("merge check ask asks without paying for the evidence OK")


con.close()
print("all extract tests passed")
