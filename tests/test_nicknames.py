"""P2c: casing, and who a bare nickname means (plan 4.2 step 5, 4.3).

THE MEASURED PROBLEM. Barney Junior and Rhiney are both "Junior" to somebody.
His book says `Junior` in 91 sentences and puts both names in one sentence 19
times; every alias proposal in the call logs gave `Junior` to Barney Junior,
and the model twice proposed `Junior` as a new entity which the door absorbed
without a word. 71% of his sentences carry a quotation mark, so a nickname
here is nearly always something a PERSON SAYS - and who says it is most of the
answer.

His ruling (plan section 15, question 4): mechanical nomination from BOTH
cues, the model rules on Everything, nearest name on cheaper profiles.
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

from wikimatica import (anchors, extract, matrix, profiles,  # noqa: E402
                        speakers)
from wikimatica.web import display_name  # noqa: E402

con = db.connect()
matrix.seed_calls(con)


# ---------------------------------------------------------- 4.2: THE CASING
# The record stores the manuscript's own form, so every search, mention count
# and citation keeps matching the prose; only the DISPLAY is title-cased.
assert display_name("skill tree") == "Skill Tree"
assert display_name("wyvern cave") == "Wyvern Cave"
# A NAME THAT ALREADY OPENS WITH A CAPITAL IS THE AUTHOR'S OWN and is
# untouched - which is most of the safety of the rule.
for kept in ("Pinklia", "Duke of Dracons", "McDonald", "Ai-Megle"):
    assert display_name(kept) == kept, kept
# HIS RULING, 2026-09-04: *"ALL entries use their capitalized form ... nothing
# to do with how it's actually used, just a visual thing for my own sake"* -
# so a name that opens LOWER case gains a capital whatever follows it, and
# the cost is accepted and named here rather than discovered later: a
# deliberately lower-case opening reads capitalised.
assert display_name("eBay Inc") == "EBay Inc"
assert display_name("the Duke of Dracons") == "The Duke of Dracons"
# ...and the tail is never touched, so his own spelling is never rewritten.
assert display_name("Duke of DRACONS") == "Duke of DRACONS"
# Small words stay small unless they open the name.
assert display_name("the duke of dracons") == "The Duke of Dracons"
assert display_name("") == "" and display_name(None) == ""
import wikimatica.web as _web  # noqa: E402

# ONE SPELLING, AND IT IS A FILTER since 2026-09-04. It was a Jinja
# GLOBAL called from three templates out of twenty, which is how
# lower-case titles kept reaching the wiki: `{{ e.name }}` and
# `{{ display_name(e.name) }}` both read fine at a glance and only one
# is right. The global is gone so a template cannot use the old form,
# and `test_display_parity` fails on a name rendered without the
# filter at all.
assert _web.jinja_env.filters.get("named") is display_name, \
    "one function, reachable from every template"
assert "display_name" not in _web.jinja_env.globals, \
    "two ways to spell one rule is how the rule gets missed"
print("casing: the manuscript's form is stored, the display is cased, "
      "and his own spelling is never rewritten OK")


# ------------------------------------------------------ 4.3: THE ATTRIBUTION
assert speakers.attributed('"Junior is here," May said.') == "May"
assert speakers.attributed('May said, "Junior is here."') == "May"
assert speakers.attributed('"Where is Junior?" said Utarou.') == "Utarou"
assert speakers.attributed("Junior flew over the keep.") == ""
# A name said INSIDE the quotation has a speaker; one the narrator uses has
# none, and they are different evidence.
assert speakers.in_quotation('"Junior is here," May said.', "Junior")
assert not speakers.in_quotation("Junior flew over the keep.", "Junior")

# THE MAIN NAME IS THE MOST DISAMBIGUATED FORM (his ruling, 2026-09-02).
# `Barney Junior` is the son's main name, not `Barney`; `Rhinoplasty` is the
# wyvern's, not `Rhiney`. So an attribution reads the FULLEST name it is
# given rather than stopping at the first capitalised word - stopping short
# would attribute the son's line to his father.
assert speakers.attributed('"Mine," Barney Junior said.') == "Barney Junior"
assert speakers.attributed('Barney Junior said, "Mine."') == "Barney Junior"
assert speakers.attributed('"Mine," Barney said.') == "Barney"
print("attribution: both orders of English, inside a quotation vs out, and "
      "the fullest name rather than the first word OK")


# --------------------------------------------------------------- the fixture
CH1 = (
    'Barney Junior slept in the crib. '
    '"Junior is asleep at last," May said to the room. '
    'Rhinoplasty flew over the wall at dusk. '
    '"Junior went out hunting again," Utarou said, watching the sky. '
    'Barney Junior and Rhinoplasty were both in the yard when Junior cried. '
    'Nobody was there when Junior called out.'
)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name, ord) VALUES (1,1,'S',0)")
con.execute("INSERT INTO works (id, story_id, title, ord) VALUES (1,1,'B',0)")
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (1,1,1,'Chapter 1',?,'h')", (CH1,))
now = time.time()
for eid, name in ((1, "Barney Junior"), (2, "Rhinoplasty"), (3, "May"),
                  (4, "Utarou")):
    con.execute("INSERT INTO entities (id, world_id, name, type, status, "
                "created_at) VALUES (?,1,?,'character','canon',?)",
                (eid, name, now))
# ONE NICKNAME, TWO OWNERS. `UNIQUE(entity_id, alias)` allows it on purpose
# (P1): a name that only sometimes means somebody may mean two people, and an
# `always` alias may not.
con.execute("INSERT INTO aliases (id, entity_id, alias, scope, approved) "
            "VALUES (10,1,'Junior','situational',1)")
con.execute("INSERT INTO aliases (id, entity_id, alias, scope, approved) "
            "VALUES (11,2,'Junior','situational',1)")
con.commit()
anchors.build(con, "chapter", 1)


# ------------------------------- A SITUATIONAL ALIAS IS NEVER A MERGE KEY
# `_absorbs` folds `Junior` into `Barney Junior` by containment otherwise, and
# is then wrong about Rhiney for ever. Only SITUATIONAL: an `always` alias is
# unique per world, so it is as safe a key as the entity's own name.
eid, why, rename, how = extract._absorbs(con, 1, "Junior")
assert how == "", (eid, why, how)

# AND THE MAIN NAME IS THE MOST DISAMBIGUATED FORM. Where a fold IS allowed,
# it collapses toward the fuller name and RENAMES the row to it, because that
# is the name an article should carry and the one that tells two people apart.
con.execute("INSERT INTO entities (id, world_id, name, type, status, "
            "created_at) VALUES (9,1,'Oldsman','character','canon',?)", (now,))
con.commit()
_e, _w, rename_to, how_full = extract._absorbs(con, 1, "King Oldsman")
assert how_full == "containment" and rename_to == "King Oldsman",     (rename_to, how_full)
con.execute("DELETE FROM entities WHERE id=9")
con.commit()
con.execute("UPDATE aliases SET scope='always' WHERE id=11")
con.execute("DELETE FROM aliases WHERE id=10")
con.commit()
eid2, _w, _r, how2 = extract._absorbs(con, 1, "Junior")
assert how2 == "containment", (eid2, how2)
con.execute("UPDATE aliases SET scope='situational' WHERE id=11")
con.execute("INSERT INTO aliases (id, entity_id, alias, scope, approved) "
            "VALUES (10,1,'Junior','situational',1)")
con.commit()
print("a shared situational nickname is never folded by containment OK")


# ------------------------------------------------ CUE A: THE NEAREST NAME
got = speakers.resolve(con, 1, 1, profile="medium")
assert got["uses"] == 4, got          # four sentences say Junior
uses = {r["alias_id"]: r for r in con.execute(
    "SELECT * FROM alias_uses ORDER BY sentence_id")}
placed = con.execute(
    "SELECT a.entity_id, u.speaker_id, u.sentence_id FROM alias_uses u "
    "JOIN aliases a ON u.alias_id=a.id ORDER BY u.sentence_id").fetchall()
by_sentence = {r["sentence_id"]: (r["entity_id"], r["speaker_id"])
               for r in placed}
idx = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1 AND idx > 0")}

# Sentence 2 says Junior beside Barney Junior (sentence 1) — the nearest full
# name settles it, and May is recorded as the one who said it.
assert by_sentence.get(idx[2]) == (1, 3), by_sentence
# Sentence 4 sits beside Rhinoplasty (sentence 3), and Utarou said it.
assert by_sentence.get(idx[4]) == (2, 4), by_sentence
print("cue A: the nearest full name places the nickname, with its speaker OK")

# BOTH NAMES IN ONE SENTENCE IS NOT A CUE, IT IS THE AMBIGUITY. His book does
# this 19 times, and taking whichever matched first would be a coin toss
# wearing the word "nearest".
assert idx[5] not in by_sentence, "both owners named: nobody is nominated"
# And a line with no nearby name and no speaker is honestly unplaced.
assert idx[6] not in by_sentence
assert got["resolved"] == 2 and got["unsure"] == 2, got
print("both owners in one sentence, and no cue at all, are left unplaced OK")


# ---------------------------------------------------- CUE B: THE SPEAKER
# `alias_uses` is what this module writes, so the speaker cue fills as the
# book is read: "who does May mean when she says Junior" is a fact about the
# book that has to be observed before it can be used.
CH2 = ('The yard was quiet. '
       'Barney Junior and Rhinoplasty were both there. '
       '"Junior, come here," May said, holding out her arms.')
con.execute("INSERT INTO chapters (id, work_id, ordinal, title, text, "
            "content_hash) VALUES (2,1,2,'Chapter 2',?,'h2')", (CH2,))
con.commit()
anchors.build(con, "chapter", 2)
got2 = speakers.resolve(con, 1, 2, profile="medium")
i2 = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=2 AND idx > 0")}
owner = con.execute(
    "SELECT a.entity_id FROM alias_uses u JOIN aliases a ON u.alias_id=a.id "
    "WHERE u.sentence_id=?", (i2[3],)).fetchone()
assert owner and owner["entity_id"] == 1, \
    "May has called Barney Junior 'Junior' before, and both names are in " \
    "the sentence before, so the speaker is what breaks the tie"
print("cue B: the speaker's own history settles a line the nearest name "
      "cannot OK")


# ------------------------------------------------------------- THE DIALS
assert "alias_owner" in matrix.DIRECT and "alias_owner" in profiles.SETTABLE
assert matrix.DEFAULTS["alias_owner"] == "nearest"
for key in ("max", "strict", "medium", "fast", "draft", "thorough",
            "whoswho", "legacy"):
    mode = profiles.dials_of(key).get("alias_owner")
    assert mode in ("ask", "nearest", "off"), (key, mode)
# HIS RULING: the model rules on Everything, nearest name on cheaper profiles.
assert profiles.dials_of("max")["alias_owner"] == "ask"
assert profiles.dials_of("medium")["alias_owner"] == "nearest"
assert profiles.dials_of("fast")["alias_owner"] == "nearest"

# `off` writes nothing at all.
con.execute("DELETE FROM alias_uses")
con.commit()
matrix.set_dial(con, "profile", "medium", "alias_owner", "off")
assert speakers.resolve(con, 1, 1, profile="medium")["uses"] == 0
assert not con.execute("SELECT 1 FROM alias_uses").fetchone()
matrix.set_dial(con, "profile", "medium", "alias_owner", "")
print("alias_owner is a real dial: ask, nearest, or nothing at all OK")


# -------------------------------------------------- `ask`: THE MODEL RULES
class _Fake:
    supports_schema = True
    seen: list = []

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        _Fake.seen.append(prompt)
        return {"text": """{"picks": [
            {"n": 1, "of": "Rhinoplasty"},
            {"n": 2, "of": "unsure"},
            {"n": 3, "of": "Somebody Else Entirely"}
        ]}""", "input_tokens": 1, "output_tokens": 1, "estimated": False}


con.execute("DELETE FROM alias_uses")
con.commit()
res = matrix.resolve(con, "entity-check", model="m", profile="max")
asked = speakers.resolve(con, 1, 1, model="m", provider=_Fake(), res=res,
                         profile="max")
assert asked["asked"] == 1, asked
assert "could mean:" in _Fake.seen[0], "the candidates reach the prompt"
assert "Barney Junior" in _Fake.seen[0] and "Rhinoplasty" in _Fake.seen[0]
ruled = con.execute(
    "SELECT a.entity_id FROM alias_uses u JOIN aliases a ON u.alias_id=a.id "
    "WHERE u.sentence_id=?", (idx[5],)).fetchone()
assert ruled and ruled["entity_id"] == 2, "the model settled the line the " \
                                          "cues could not"
# `unsure` IS A REAL ANSWER and is accepted as one, and a name the line was
# never offered is dropped rather than written.
assert not con.execute(
    "SELECT 1 FROM alias_uses WHERE sentence_id=?", (idx[6],)).fetchone()
print("ask: the model settles what the cues cannot, and its answer is "
      "checked OK")


# A FAILED CALL LEAVES THE USES UNPLACED — an unavailable check is an absent
# check, and this one writes nothing rather than guessing.
class _Broken:
    supports_schema = True

    def complete(self, *a, **k):
        raise RuntimeError("the backend fell over")


con.execute("DELETE FROM alias_uses")
con.commit()
broke = speakers.resolve(con, 1, 1, model="m", provider=_Broken(), res=res,
                         profile="max")
assert broke["asked"] == 0 and broke["resolved"] == 2, broke
print("a failed nickname check leaves those uses unplaced OK")


# ---------------------------------------------- IT WRITES NOTHING BUT USES
# The whole blast radius: no entity created, renamed, merged or retyped, so
# this needs no queue and no approval at any profile.
assert con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=1"
                   ).fetchone()["n"] == 4
assert {r["name"] for r in con.execute(
    "SELECT name FROM entities WHERE world_id=1")} == {
    "Barney Junior", "Rhinoplasty", "May", "Utarou"}
assert con.execute("SELECT COUNT(*) n FROM aliases").fetchone()["n"] == 2
print("nickname resolution writes alias_uses and nothing else OK")

con.close()
print("all nickname tests passed")
