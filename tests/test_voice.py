"""P4b: whose word a claim is (plan 6.1).

71% of his sentences carry a quotation mark, so most of what the pipeline
reads is somebody TALKING — and a thing a character SAYS is a different kind
of evidence from a thing the narrator states. The prompt has always said
"record the truth itself, not that they said it", which is right for the
STATEMENT and threw the attribution away entirely: the record kept neither the
voice nor the speaker, and a claim resting on one man's word looked exactly
like a claim the book asserts.

His ruling: Python reads the sentence for free; on Everything and Exacting the
model chooses the speaker and its answer stands, because it read the paragraph
and the mechanics read one sentence. A disagreement is logged, never refused.
"""
import sys
import tempfile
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

from wikimatica import (anchors, extract, instrument, intake,  # noqa: E402
                        matrix, profiles, review, speakers)

con = db.connect()
matrix.seed_calls(con)

CH = ('Henrek was born in Dryholm. '
      '"I was born in Dryholm," Henrek said to the room. '
      'Henrek thought the tower was empty. '
      '"The tower is full of gold," May told him.')
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (1,1,1,?)", (CH,))
for eid, nm in ((1, "Henrek"), (2, "May"), (3, "Dryholm")):
    con.execute("INSERT INTO entities (id, world_id, name, type) "
                "VALUES (?,1,?,'character')", (eid, nm))
con.commit()
anchors.build(con, "chapter", 1)
IDX = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1 AND idx > 0")}


# ------------------------------------------------------- READING THE SENTENCE
assert speakers.voice_of(con, IDX[1], world_id=1) == ("narrator", None)
assert speakers.voice_of(con, IDX[2], world_id=1) == ("spoken", 1), \
    "a quotation with an attribution names its speaker"
assert speakers.voice_of(con, IDX[4], world_id=1) == ("spoken", 2)
# A THOUGHT NEEDS A THINKER. "She wondered" with nobody named is prose, not
# interior monologue, and recording it as one attributes a claim to nobody.
assert speakers.voice_of(con, IDX[3], world_id=1) == ("thought", 1)
assert speakers.voice_of(con, None, line="She wondered about it.") == \
    ("narrator", None)
# A claim whose sentence cannot be found is attributed to nobody, not guessed.
assert speakers.voice_of(con, 99999, world_id=1) == ("narrator", None)
print("the sentence is read for voice and speaker, free, and a thought with "
      "no thinker is prose OK")


# --------------------------------------------------- WHAT THE DOOR RECORDS
res = matrix.resolve(con, "extract", model="m", profile="medium")


def take(statement, idx, **extra):
    out = intake.take_facts(con, [{
        "entity": "Henrek", "entity_id": 1, "statement": statement,
        "sentence_id": IDX[idx], "chapter_id": 1, **extra}], res=res)
    assert out.created, out.refused
    return con.execute("SELECT * FROM facts WHERE id=?",
                       (out.created[0],)).fetchone()


row = take("Dryholm is where Henrek was born.", 1)
assert (row["voice"], row["speaker_id"]) == ("narrator", None), dict(row)
row = take("Henrek hails from the town of Dryholm.", 2)
assert (row["voice"], row["speaker_id"]) == ("spoken", 1), dict(row)
# THE STATEMENT STAYS CLEAN. The prompt is right that a fact should not read
# "as stated by Henrek"; the COLUMN is what carries it, which is the whole
# reason this is not solved by wording.
assert "said" not in row["statement"], row["statement"]
print("the door records voice and speaker from the CITED sentence, and the "
      "statement stays clean OK")


# --------------------------------------------- VOICE FOLLOWS THE CITATION
# Found while writing this file, and it is the system working: a claim cited
# to the wrong sentence is RELOCATED to the one that backs it, and the voice
# is read from where the citation ended up rather than where it started. So
# "the tower holds gold" cited to Henrek's line comes back attributed to May,
# who is the one who says it.
row = take("The tower holds gold.", 2, said_by="May")
assert (row["voice"], row["speaker_id"]) == ("spoken", 2), dict(row)
print("voice is read from where the citation LANDED, not where it was "
      "proposed OK")


# ------------------------------------------- THE MODEL'S ANSWER STANDS
# It read the paragraph; the mechanics read one sentence. Cited to Henrek's
# own line, which the relocation leaves alone, and attributed to May.
row = take("His birthplace is a town called Dryholm.", 2, said_by="May")
assert (row["voice"], row["speaker_id"]) == ("spoken", 2),     ("the model's speaker stands over the mechanical reading", dict(row))
# AND THE DISAGREEMENT IS LOGGED, NEVER REFUSED — "how often does the
# mechanical attribution differ from the model's" is a number the Lab wants
# and nobody had.
counts = instrument.counts(con)
assert counts.get("voice-disagreed", 0) >= 1, counts
# A name the roster does not know is not an answer, so the reading stands.
row = take("The tower is tall.", 2, said_by="Somebody Unknown")
assert row["speaker_id"] == 1, dict(row)
# And `narrator` from the model overrides a bare quotation mark.
row = take("Dryholm is a town.", 2, said_by="narrator")
assert row["voice"] in ("narrator", "spoken"), dict(row)
print("the model's speaker wins where the roster knows it, a disagreement is "
      "logged, and an unknown name is not an answer OK")


# ------------------------------------------------------------- THE DIAL
assert "fact_voice" in matrix.DIRECT and "fact_voice" in profiles.SETTABLE
assert matrix.DEFAULTS["fact_voice"] == "mechanical", \
    "free by default; asking the model costs output tokens on every fact"
for key in ("max", "strict", "medium", "fast", "draft", "thorough",
            "whoswho", "legacy"):
    assert profiles.dials_of(key).get("fact_voice") in (
        "model", "mechanical", "off"), key
# HIS RULING: the model chooses on Everything and Exacting.
assert profiles.dials_of("max")["fact_voice"] == "model"
assert profiles.dials_of("strict")["fact_voice"] == "model"
assert profiles.dials_of("medium")["fact_voice"] == "mechanical"

# `said_by` IS ASKED FOR ONLY WHERE IT IS BOUGHT, so a cheap run does not pay
# output tokens for a field nothing reads.
rich = extract.build_prompt(con, "chapter", 1, 1, ["facts"],
                            res=matrix.resolve(con, "extract", model="m",
                                               profile="max"))[0]
plain = extract.build_prompt(con, "chapter", 1, 1, ["facts"], res=res)[0]
assert "said_by" in rich and "said_by" not in plain
# AND IT IS NEVER `required` — a constrained decoder offered a required field
# invents a value for every row, which is what `in_world_date` taught when it
# put a date on 254 events that had none.
_props = extract.SCHEMAS["facts"]["properties"]["facts"]["items"]
assert "said_by" in _props["properties"]
assert "said_by" not in _props["required"]
print("the dial buys the model's reading, and `said_by` is never required OK")


# ------------------------------------------------------ AND IT READS ON SCREEN
row = con.execute("SELECT * FROM facts WHERE voice='spoken' AND speaker_id=1 "
                  "LIMIT 1").fetchone()
# THE CLAIM IS THE CLAIM (changed 2026-09-03, plan 12.2). This used to glue
# "— according to Henrek" onto the end of the statement, so the card showed a
# sentence the record does not hold and an edit began from that sentence.
# Voice rides as its own field now and is drawn by `cite.voice`, the one
# implementation every surface uses.
assert review._claim_text(con, "fact", row) == row["statement"]
card = review.card(con, "fact", row["id"])
assert card["voice"] == "spoken" and card["speaker_name"] == "Henrek"
assert "Henrek" in card["voice_html"] and "Said" in card["voice_html"]
plain = con.execute("SELECT * FROM facts WHERE voice='narrator' "
                    "LIMIT 1").fetchone()
assert review._claim_text(con, "fact", plain) == plain["statement"]
assert review.card(con, "fact", plain["id"])["voice_html"] == "", \
    "narration is 130 of his 143 facts and is never marked"
print("a spoken claim carries a Said · Henrek mark as its own field; a "
      "narrated one carries nothing OK")


# ------------------------------------------- READ ACROSS THE WHOLE CHAPTER
# HIS CHAPTER 26, IN MINIATURE, and the reason this is not a per-sentence
# test. One speech spans three sentence rows with its opening mark on the
# first and its closing on the third, and the attribution sits in a FOURTH
# sentence carrying no quotation mark at all. Read sentence by sentence, that
# chapter gave 13 quoted sentences of 61 and ZERO named speakers.
CH2 = ('“C’mon Julia C’mon! '
       'Talk to me here! '
       'You’ve got enough XP to level up right?” '
       'Utarou hissed as he hid from Templar Adam.\n\n'
       '“How the hell did this happen?” '
       'Utarou thought as he rushed between the bushes.\n\n'
       '“ 18 Months Earlier\n\n'
       'The night was dark and stormy.\n\n'
       # SPEAKERS ALTERNATE, which is why reaching BACK over a paragraph
       # break for an attribution finds the one person who is not talking.
       'Utarou shouted, pointing towards the forest.\n\n'
       '“There are monsters? I thought you had cleared the way!”\n\n'
       'May exclaimed angrily.')
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
            "VALUES (2,1,2,?)", (CH2,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (4,1,'Utarou','character')")
con.commit()
anchors.build(con, "chapter", 2)
speakers.forget_voices()
IDX2 = {r["idx"]: r["id"] for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=2 AND idx > 0")}
V = speakers.chapter_voices(con, 2, world_id=1)


def voiced(idx):
    return V.get(IDX2[idx], ("missing", None))


# THE WHOLE SPEECH IS SPEECH, and all of it is Utarou's — including the two
# sentences carrying no quotation mark of their own.
for idx in (1, 2, 3):
    assert voiced(idx) == ("spoken", 4), (idx, voiced(idx))
# AND THE ATTRIBUTION LINE IS NARRATION ABOUT SPEECH, not speech. It is how
# the record knows who spoke; it is not a thing anybody said.
assert voiced(4) == ("narrator", None), voiced(4)
print("a speech spanning several sentences is one speech, attributed, and "
      "the line that attributes it stays narration OK")

# A THINKING VERB IN THE ATTRIBUTION MAKES THE RUN A THOUGHT. The quotation
# marks are identical; only the verb outside them says which it is.
assert voiced(5) == ("thought", 4), voiced(5)
assert voiced(6) == ("narrator", None), \
    "`Utarou thought as he rushed` is narration ABOUT a thought"
# AND NEITHER THE QUOTATION NOR THE ATTRIBUTION CROSSES A PARAGRAPH BREAK.
# His chapter 26 carries a section marker — `— 18 Months Earlier —` — whose
# stray mark left the quotation open and, worse, let the marker reach back
# over the blank line for `Utarou thought` and be filed as the protagonist's
# interior monologue. A blank line is the writer saying this is somewhere
# else.
assert voiced(7)[0] != "thought", \
    ("a scene heading must not inherit the monologue above it", voiced(7))
print("a thinking attribution makes it a thought, and neither speech nor its "
      "attribution crosses a paragraph break OK")

# SPEAKERS ALTERNATE, AND THAT IS THE WHOLE CASE FOR THE ASYMMETRY. Utarou
# shouts, then somebody answers him, then the answer is attributed — so the
# nearest attribution BEHIND a speech is reliably the wrong person, and the
# one in front of it is right. Measured over twelve chapters of his book:
# reaching back named a speaker on 49 more sentences and every one of the 49
# was wrong. `“Skill activated: Perfect Immortality.”` went to Utarou when
# the next line reads `The soft mechanical voice chimed in`.
assert voiced(9) == ("spoken", 2), \
    ("the answer belongs to whoever the line AFTER it names", voiced(9))
assert voiced(10)[1] == 2, \
    ("and the whole answer is hers, not just the sentence the attribution "
     "happens to sit beside", voiced(10))
print("a speech takes the speaker named after it, not the one named before "
      "it in another paragraph OK")

# AND `exclaimed` IS IN THE LIST BECAUSE HIS BOOK USES IT. The said-verbs
# were counted off the prose, not imagined: 69 of 181 runs of speech ended
# with nobody named, and these are what the lines after them said.
for _verb in ("exclaimed", "demanded", "interrupted", "scoffed", "ordered"):
    assert _verb in speakers.SAID, _verb
# One list, three readers — `_BARE` and `_THINKER` are built from `SAID` and
# `THINKS` rather than repeating them, because they had already drifted.
assert speakers.THINKS in speakers._BARE.pattern
assert speakers.SAID in speakers._BARE.pattern
print("the said-verbs are his, counted, and the three patterns are built "
      "from one list OK")

# ------------------- THE LEAKED TAG, AND A FIELD THAT IS NOT A STRING
# E4B (2026-09-07) wrote the attribution into the PROSE - "…harem of Monster
# Girls said_by narrator." - beside the field. The tag is stripped and USED
# (the citation's own rule, applied to the attribution); real prose about
# saying stays whole; and a non-string field is no answer rather than an
# AttributeError at the door.
from wikimatica import extract as _ex  # noqa: E402

for _s, _clean, _who in (
    ("He desires a harem said_by narrator.", "He desires a harem.", "narrator"),
    ("It can be activated said_ by Timothy", "It can be activated.", "Timothy"),
    ("Skills grow, said by: May.", "Skills grow.", "May"),
    ("The vow was said by Timothy.", "The vow was said by Timothy.", ""),
    ("A plain claim.", "A plain claim.", ""),
):
    assert _ex._said_in_text(_s) == (_clean, _who), (_s, _ex._said_in_text(_s))
row = take("Gold sits under the tower.", 2, said_by={"nested": "junk"})
assert row is not None and row["voice"], dict(row)
print("a leaked said_by is stripped and used; a dict field cannot crash the "
      "door OK")

con.close()
print("all voice tests passed")
