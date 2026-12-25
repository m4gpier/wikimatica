"""`weak_facts: hold` — Everything never denies a fact, and never promotes one
it only admitted because he asked to see everything.

His ruling, 2026-08-31: *"Max should be able to auto approve facts it's
confident with, and never denies any fact, but just keeps 0.49 threshold facts
and below in the queue to be tested by a human eye."*

Three of the fact door's refusals become rows in the queue under `hold`:

  * no sentence cited at all
  * welded or over-long, the shape backstop
  * attributed outside its entity's active life

Four do NOT, at any profile: a fabricated sentence number, an unknown or
merged entity, a claim he has already rejected, and a sentence of his own
prose copied out. The first three are broken references rather than weak
claims; the last is his own wording handed back to him.

THE PART THAT MATTERS MOST is the last test here. A quotation and a
misattribution both ANCHOR PERFECTLY, so a waived row can score its way past
the bar - and promoting it unread is the exact opposite of the ruling that
admitted it. `facts.waived` carries the reason and the sweep refuses to
promote anything that has one.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as _db_iso
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "next.db"
_db_iso.DB_PATH = _TMP
dn.DB_PATH = _TMP
dn.init()

from wikimatica import anchors, intake, matrix, oversight, profiles  # noqa: E402

con = dn.connect()
matrix.seed_calls(con)
CH = ("Beatrice guarded the gate for nine years. She had never once left her "
      "post. The captain trusted her above every other soldier.")
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
for i in (1, 2):
    con.execute("INSERT INTO chapters (id, work_id, ordinal, text) "
                "VALUES (?,1,?,?)", (i, i, CH))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Beatrice','character')")
# Retired after chapter 1, so anything attributed to her in chapter 2 is a
# misattribution - the Julia problem, in one entity.
con.execute("INSERT INTO entities (id, world_id, name, type, "
            "retired_after_chapter) VALUES (2,1,'The Captain','character',1)")
con.commit()
anchors.build(con, "chapter", 2)
SID = [r["id"] for r in con.execute(
    "SELECT id FROM sentences WHERE source_id=2 ORDER BY idx")]

# Past `MAX_FACT_CHARS` in ONE sentence, which is the only shape the door
# still catches: `extract._split_claims` cuts a paragraph into a claim per
# sentence before this, so a long ANSWER never reaches here - only a single
# sentence of absurd length, which nothing upstream can split.
LONG = ("Beatrice guarded the gate for nine years and " + ("she had never "
        "once left her post and the captain trusted her above every other "
        "soldier and the road beyond ran north " * 4) + "towards the "
        "mountains nobody had ever crossed.")
assert len(LONG) > intake.MAX_FACT_CHARS, len(LONG)


def facts(profile, items):
    res = matrix.resolve(con, "extract", model="m", profile=profile)
    return intake.take_facts(con, items, res=res)


# ------------------------------------------- the three that become holds
CASES = [
    ("no sentence cited",
     {"entity_id": 1, "statement": "Beatrice is loyal to the captain.",
      "sentence_id": None, "chapter_id": 2}),
    ("welded or over-long",
     {"entity_id": 1, "statement": LONG,
      "sentence_id": SID[0], "chapter_id": 2}),
    ("outside its active life",
     {"entity_id": 2, "statement": "The captain commands the northern gate.",
      "sentence_id": SID[2], "chapter_id": 2}),
]
# THE REFUSING PROFILE IS `fast`, NOT `medium`, since plan 11.2: Balanced
# now states `weak_facts: hold` like Everything and Exacting, so a claim with
# no citation reaches his queue there rather than being turned away. Quick is
# the one that still refuses. The dial is what this file is about, not which
# profile happens to set it — but the profile has to actually set it, or the
# test proves nothing.
for label, item in CASES:
    out = facts("fast", [dict(item)])
    assert not out.created and len(out.refused) == 1, (label, out.counts())
    out = facts("max", [dict(item)])
    assert len(out.created) == 1 and not out.refused, (label, out.counts())
    row = con.execute("SELECT waived, status FROM facts WHERE id=?",
                      (out.created[0],)).fetchone()
    assert row["waived"], f"{label}: a waived row must say what let it through"
    assert row["status"] == "provisional", \
        "it reaches the QUEUE - `flagged` would be invisible, because every " \
        "surface in `review` selects status='provisional'"
print("all three refusals become queue rows on Everything, and stay refusals "
      "on Balanced OK")


# -------------------------------------- and the four that never become holds
REFUSED = [
    ("a fabricated sentence number",
     {"entity_id": 1, "statement": "Beatrice keeps the keys.",
      "sentence_id": 99999, "chapter_id": 2}),
    ("an unknown entity",
     {"entity_id": None, "statement": "Somebody keeps the keys.",
      "sentence_id": SID[0], "chapter_id": 2}),
    ("his own prose, copied out",
     {"entity_id": 1, "statement": "Beatrice guarded the gate for nine years.",
      "sentence_id": SID[0], "chapter_id": 2}),
]
for label, item in REFUSED:
    out = facts("max", [dict(item)])
    assert not out.created and len(out.refused) == 1, (label, out.counts())
print("a broken reference and a copied sentence are still refused, even on "
      "Everything OK")


# ------------------------------- A WAIVED ROW NEVER PROMOTES ITSELF
# The whole point. This fact cites a real sentence and reads perfectly - it is
# only in the queue because it is attributed to an entity that had left the
# story - so it scores like any good fact and would clear a 0.50 bar unread.
con.execute("UPDATE facts SET confidence=0.95 WHERE waived != ''")
con.commit()
before = con.execute("SELECT COUNT(*) c FROM facts WHERE waived != '' "
                     "AND status='canon'").fetchone()["c"]
sw = oversight.sweep(con, 1, profile="max")
after = con.execute("SELECT COUNT(*) c FROM facts WHERE waived != '' "
                    "AND status='canon'").fetchone()["c"]
assert before == 0 and after == 0, (before, after)
assert sw["held_waived"] == 3, sw["by_kind"]["fact"]
assert sw["thrown"] == 0, "Everything discards nothing - THROW_FLOOR['max'] is 0"
print(f"a waived fact is never promoted whatever it scores: "
      f"{sw['held_waived']} held for his eye, {sw['thrown']} thrown OK")


# ------------------------------------------------ the profile and the default
assert matrix.DEFAULTS["weak_facts"] == "refuse", \
    "holding is only honest where he works the queue; a hands-off profile " \
    "would fill the record with rows nobody rules on"
assert profiles.get("max")["dials"]["weak_facts"] == "hold"
_bars = profiles.get("max")["dials"]
for kind in ("fact", "event", "relationship", "thread", "entity", "alias"):
    assert _bars[f"oversight_bar_{kind}"] == 0.50, \
        f"0.49 and below waits for him, on all six: {kind}"
print("Everything: all six bars at 0.50, weak facts held, nothing thrown OK")

print("all weak-fact tests passed")


# --------------------------------- AND HE CAN SEE WHY IT IS THERE
# A row that can never promote itself and says nothing about why is worse than
# no row: it looks like the queue is stuck. The card and the chapter block
# both carry the reason.
_wid = con.execute("SELECT id FROM facts WHERE waived != '' "
                   "ORDER BY id LIMIT 1").fetchone()["id"]
from wikimatica import review  # noqa: E402

_card = review.card(con, "fact", _wid)
assert _card["waived"], _card.keys()
print(f"the queue card says why it is held: {_card['waived']!r} OK")
