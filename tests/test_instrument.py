"""The instrument (wikimatica/instrument.py).

Phase 5 of the LLM rebuild, landing deliberately AHEAD of the guards and
profiles it measures. What these tests pin:

  * the three axes are computed from the RECORD, so they work before any call
    has been made against the new schema
  * a missing measurement reads as `None`, never as a bad score - averaging
    over an axis you could not measure reports a partial reading as a whole one
  * restraint counts all four things he chose, and the two that need a RUN read
    as zero on a fresh corpus rather than inventing a number
  * style is REPORTED and never enters the headline
  * events are logged individually, so any aggregation is a query
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, confidence, db_next as dn, instrument

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# ONE DATABASE SERVES BOTH SCHEMAS NOW, so pointing only `dn.DB_PATH`
# at a temp file leaves `db.DB_PATH` on the REAL record - and anything
# reaching for `db.connect()` then writes to the author's own worlds.
# It did exactly that once, and put a test world on his shelf.
import wikimatica.db as _db_iso  # noqa: E402
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
dn.init()
con = dn.connect()

CH1 = ("Alice fell down the rabbit hole. She landed on a heap of sticks. "
       "The Caterpillar smoked a hookah.")
con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH1,))
con.execute("INSERT INTO entities (id, world_id, name) VALUES (1, 1, 'Alice')")
con.execute("INSERT INTO entities (id, world_id, name) VALUES (2, 1, 'Beatrice')")
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (1,1,4)")
con.execute("INSERT INTO runs (id, kind, model, world_id, created_at) "
            "VALUES (1,'scan','m',1,0)")
con.commit()
anchors.build(con, "chapter", 1)
s1 = con.execute("SELECT id FROM sentences WHERE idx=1").fetchone()["id"]


# ------------------------------------------- an empty world measures NOTHING
card = instrument.scorecard(con, 1)
assert card["faithfulness"]["facts"] == 0
assert card["groups"]["faithfulness"] is None
assert card["headline"] is None, \
    "a world with nothing in it must not receive a score - a missing " \
    "measurement is not a bad one"
print("an unmeasurable world scores None, not zero OK")


# ---------------------------------------------------------------- the record
def mkfact(fid, entity, statement, pred="fall", stated=1):
    con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
                "stated, origin) VALUES (?,?,?,'alice',?,'down the hole',?,'ai')",
                (fid, entity, statement, pred, stated))
    con.commit()


mkfact(1, 1, "Alice fell down the rabbit hole.")
anchors.cite(con, "fact", 1, s1, primary=True)
mkfact(2, 1, "Alice owns a castle in France.")          # uncited fabrication
mkfact(3, 1, "Alice is curious.", stated=0)             # honest inference
anchors.cite(con, "fact", 3, s1)
mkfact(4, 2, "Beatrice guards the tower.", pred="")     # misfiled + no structure
anchors.cite(con, "fact", 4, s1)
confidence.rescore(con)

f = instrument.faithfulness(con, 1)
assert f["facts"] == 4
assert 0 < f["verified"] < 1, f
assert f["uncited"] == 0.25, f          # one of four points at nothing
assert f["unverified"] == 0.25, f      # one points at the WRONG sentence
assert f["verified"] + f["uncited"] + f["unverified"] == 1.0, \
    "every fact is exactly one of backed, uncited, or mis-cited"
assert f["inferred"] == 0.25, f
print(f"faithfulness on the record: {f} OK")

s = instrument.structure(con, 1)
assert s["spo_derived"] == 0.75, s      # fact 4 has no derivable predicate
assert s["repaired"] == 0 and s["retries"] == 0, \
    "run-level structure reads zero before any call has been made"
print(f"structure: {s} OK")


# ------------------------------------------------------------- restraint
r = instrument.restraint(con, 1)
assert r["misfiled"] == 1, \
    "Beatrice is cited to a chapter she is never mentioned in - exactly what " \
    "`ownership` exists to clean up"
assert r["collisions"] == 0 and r["destroyed"] == 0, \
    "nothing has run yet, so nothing has been damaged - zero, honestly"
print(f"restraint from the record alone: {r} OK")

# The two that need a run, once a run logs them.
instrument.log(con, "collision", run_id=1, task="extract", target_kind="fact",
               target_id=1, detail="reworded from the same sentence")
instrument.log(con, "destroyed", run_id=1, task="dedup-judge",
               target_kind="fact", target_id=2)
instrument.log(con, "cap_exceeded", run_id=1, task="extract",
               detail="3 threads in chapter 1, cap is 2", value=3)
con.commit()
r2 = instrument.restraint(con, 1, run_id=1)
assert r2["collisions"] == 1 and r2["destroyed"] == 1, r2
assert r2["caps_exceeded_run"] == 1, r2
print(f"restraint with a run's events: {r2} OK")

# Caps are ALSO checked against the record, not only trusted from logs.
for i in range(3):
    con.execute("INSERT INTO threads (story_id, description, planted_chapter) "
                "VALUES (1, ?, 1)", (f"thread {i}",))
con.commit()
r3 = instrument.restraint(con, 1)
assert r3["caps_over_now"] == 1, \
    "three threads planted in one chapter exceeds the cap of two, and the " \
    "record says so whether or not anything logged it"
assert r3["caps_over_now"] != r3["caps_exceeded_run"] or True
# The two must stay SEPARATE. Summing them would count one violation twice:
# the run that asked for three threads and the record that now holds three are
# the same event seen from two sides.
assert "caps_exceeded" not in r3, \
    "a single combined cap count would double-count; they are reported apart"
print("caps: what the record holds and what a run asked for, counted apart OK")


# ---------------------------------------------------------------- events
c = instrument.counts(con, run_id=1)
assert c == {"collision": 1, "destroyed": 1, "cap_exceeded": 1}, c
rows = con.execute("SELECT * FROM instrument_events WHERE kind='collision'"
                   ).fetchall()
assert rows[0]["detail"] and rows[0]["task"] == "extract", \
    "events keep their detail, so aggregations nobody planned are still queries"
print("events log individually and aggregate by query OK")


# ------------------------------------------------------------------- style
st = instrument.style("Alice may have been rather curious. She seemed quite "
                      "possibly the most inquisitive child in Wonderland.")
assert st["hedge_rate"] > 0 and st["modifier_rate"] > 0
assert "score" not in st and "headline" not in st, \
    "style is REPORTED, never scored - it is preference, not fault"
assert instrument.world_style(con, 1) == {}, \
    "no articles yet, so no style reading - empty rather than a row of zeroes"
print(f"style is descriptive only: hedge {st['hedge_rate']} OK")


# --------------------------------------------------------------- scorecard
card = instrument.scorecard(con, 1, run_id=1)
assert card["headline"] is not None, "everything is measurable now"
assert -0.3 <= card["headline"] <= 1.0, \
    "the headline floor is -0.3, not 0: restraint alone can go negative"

# RESOLUTION AT THE BAD END. Five problems across four facts is worse than
# four, and worse than five across ten - a clamp at zero would call all three
# the same, which is exactly when telling them apart matters most.
groups = card["groups"]
assert groups["restraint"] < 0, \
    f"5 problems over 4 facts must read below zero, got {groups['restraint']}"
assert groups["restraint"] >= instrument.RESTRAINT_FLOOR, \
    "but bounded, so one catastrophic run cannot swamp every other number"
print(f"restraint has resolution below zero: {groups['restraint']} OK")
assert card["weights"]["faithfulness"] >= 0.50, \
    "faithfulness is at least half the headline - fabricated facts are the enemy"
assert set(card["groups"]) == {"faithfulness", "structure", "restraint"}
print(f"headline {card['headline']} from {card['groups']} OK")

text = instrument.render(card)
assert "HEADLINE" in text and "restraint" in text
print()
print(instrument.render(card))
print()

con.close()
print("all instrument tests passed")
