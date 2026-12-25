"""Confidence scoring (wikimatica/confidence.py).

Phase 4 of the LLM rebuild. The score is computed and explained here; it gates
nothing until phase 6. What these tests pin:

  * a well-cited fact outscores a badly-cited one, and the BREAKDOWN says why
  * the breakdown's contributions sum to the score - the drawer cannot disagree
    with the number it is explaining
  * an author's own fact scores 1.0, not bottom-of-the-queue
  * a drifted source costs confidence; a broken one costs more
  * python-derived scores rescore for free; model-derived ones are left alone
  * an entity is as confident as its MEDIAN fact
  * an alias is scored by how often it is used against the canonical name
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, confidence, db_next as dn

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
CH2 = "Alice fell down the rabbit hole again, much later."

con.execute("INSERT INTO worlds (id, name) VALUES (1, 'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1, 1, 'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1, 1, 'Book')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH1,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (2,1,2,?)",
            (CH2,))
con.execute("INSERT INTO entities (id, world_id, name) VALUES (1, 1, 'Alice')")
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)

s_fell = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=1"
                     ).fetchone()["id"]
s_again = con.execute("SELECT id FROM sentences WHERE source_id=2 AND idx=1"
                      ).fetchone()["id"]
s_hookah = con.execute("SELECT id FROM sentences WHERE source_id=1 AND idx=3"
                       ).fetchone()["id"]


def mkfact(fid, statement, stated=1, pred="fall", origin="ai"):
    con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
                "stated, origin) VALUES (?,1,?,'alice',?,'down the hole',?,?)",
                (fid, statement, pred, stated, origin))
    con.commit()


# ------------------------------------------------ a well-supported fact
mkfact(1, "Alice fell down the rabbit hole.")
anchors.cite(con, "fact", 1, s_fell, primary=True)
anchors.cite(con, "fact", 1, s_again)
good, gbreak = confidence.score(con, "fact", 1)

# ------------------------------------------------ an uncited one
mkfact(2, "Alice secretly owns a castle in France.")
bare, _ = confidence.score(con, "fact", 2)

# ------------------------------------------------ cited, but the sentence
#                                                   does not back the claim
mkfact(3, "Alice secretly owns a castle in France.")
anchors.cite(con, "fact", 3, s_hookah, primary=True)
mismatched, _ = confidence.score(con, "fact", 3)

assert good > mismatched >= bare, (good, mismatched, bare)
assert good > 0.7, good
assert bare == 0.0 or bare < 0.35, bare
print(f"well-cited {good} > mis-cited {mismatched} > uncited {bare} OK")

assert abs(sum(b["contributed"] for b in gbreak.values()) - good) < 1e-6, \
    "the drawer's working must add up to the number it explains"
assert set(gbreak) == set(confidence.WEIGHTS), \
    "every weighted signal must appear in the breakdown, or the drawer lies"
assert gbreak["anchored"]["value"] == 1.0
print("breakdown is complete and sums to the score OK")

# The curve currently agreed, 2026-08-29. TEMPORARY: his words, "not locked in
# until they are tested and approved in the final product" - phase 11 measures
# them and he approves them there.
#
# Asserted anyway, and the distinction matters: this guards against ACCIDENTAL
# drift, not against deliberate change. When phase 11 moves these numbers, this
# block is meant to be updated alongside them, not deleted.
# THE PER-RUNG TARGETS ARE OPEN AGAIN, 2026-08-30. The 0.75/0.80/0.85/0.90
# curve was set against a SIX-signal basis where `anchored` was a yes/no; it
# now has seven and `anchored` is graded by how the citation was made, so the
# old rungs describe a formula that no longer exists. What survives is what he
# actually ruled, and that is asserted here:
#
#   - 0.90 is the machine ceiling; 1.0 is the author's alone
#   - more sources never scores lower
#   - the fourth source is where corroboration saturates
#
# The rungs themselves belong to phase 11 with the other Lab numbers.
for _basis in (confidence.WEIGHTS, confidence.PLACEMENT):
    assert abs(sum(_basis.values()) - confidence.CEILING) < 1e-9,         f"every basis must total {confidence.CEILING}, got {sum(_basis.values())}"
_base = sum(v for k, v in confidence.WEIGHTS.items() if k != "support")
_curve = [_base + min(1.0, max(0, n - 1) / confidence.SUPPORT_STEP)
          * confidence.WEIGHTS["support"] for n in (1, 2, 3, 4, 9)]
assert _curve == sorted(_curve), f"more sources must never score lower: {_curve}"
assert abs(_curve[-2] - confidence.CEILING) < 1e-9,     "the fourth source saturates at the ceiling"
assert _curve[-1] == _curve[-2], "and the ninth adds nothing over the fourth"
print(f"the support curve is monotonic and tops out at {confidence.CEILING} OK")

# HIS FIVE BANDS, 2026-08-30, as fixed ranges on the score.
assert confidence.band(0.90) == "absolutely real"
assert confidence.band(0.75) == "absolutely real", "0.75 is the floor, inclusive"
assert confidence.band(0.61) == "probably real"
assert confidence.band(0.50) == "a coin toss"
assert confidence.band(0.30) == "maybe trash"
assert confidence.band(0.10) == "complete trash"
assert confidence.band(None) == "unscored"
# The slug is what a class name or a filter is built from, and it must never
# contain a space - the review card builds `t-{key}` from it.
for _v in (0.9, 0.7, 0.5, 0.3, 0.1, None):
    assert " " not in confidence.band_key(_v), confidence.band_key(_v)
print("the five bands and their slugs OK")


# ------------------------------------------------------ inference is weaker
mkfact(4, "Alice fell down the rabbit hole.", stated=0)
anchors.cite(con, "fact", 4, s_fell, primary=True)
anchors.cite(con, "fact", 4, s_again)
inferred, _ = confidence.score(con, "fact", 4)
assert inferred < good, (inferred, good)
print(f"an inferred fact scores below the same fact stated: {inferred} OK")


# ------------------------------------------- structure fallback costs a little
mkfact(5, "Alice fell down the rabbit hole.", pred="")
anchors.cite(con, "fact", 5, s_fell, primary=True)
anchors.cite(con, "fact", 5, s_again)
nostruct, _ = confidence.score(con, "fact", 5)
assert nostruct < good, "a fact whose S/P/O could not be derived is worth less"
print("failed structure derivation costs confidence OK")


# ------------------------------------------------------------ author facts
mkfact(6, "Alice is my protagonist.", origin="author")
assert confidence.apply(con, "fact", 6) == 1.0, \
    "his own facts are ground truth, not the bottom of a worst-first queue"
row = con.execute("SELECT * FROM facts WHERE id=6").fetchone()
assert row["origin"] == "author", \
    "the score cannot distinguish it from an earned 1.0 - origin is what does"
print("an author's fact scores 1.0, told apart by origin OK")


# ------------------------------------------------------------ drift costs
confidence.apply(con, "fact", 1)
before = con.execute("SELECT confidence FROM facts WHERE id=1").fetchone()[0]
con.execute("UPDATE citations SET anchor_state='drifted' WHERE target_id=1 "
            "AND target_kind='fact' AND sentence_id=?", (s_again,))
con.commit()
after, _ = confidence.score(con, "fact", 1)
assert after < before, (before, after)
con.execute("UPDATE citations SET anchor_state='broken' WHERE target_id=1 "
            "AND target_kind='fact' AND sentence_id=?", (s_again,))
con.commit()
broken, _ = confidence.score(con, "fact", 1)
assert broken < after, "a broken source must cost more than a drifted one"
print(f"drift {after} costs less than break {broken}, both below {before} OK")


# ------------------------------------------------------------- regimes
confidence.apply(con, "fact", 3, regime="python+selfreport", self_report=0.99)
r3 = con.execute("SELECT * FROM facts WHERE id=3").fetchone()
assert r3["model_self_report"] == 0.99
assert abs(r3["confidence"] - mismatched) < 1e-6, \
    "a self-report is RECORDED, never scored - that is what makes calibration " \
    "measurable later"

confidence.apply(con, "fact", 2, regime="model", model_score=0.95)
r2 = con.execute("SELECT * FROM facts WHERE id=2").fetchone()
assert r2["confidence"] == 0.95 and r2["confidence_regime"] == "model", \
    "under Freeform the model's own score IS the value"
print("regimes: self-report recorded not scored; model regime taken as given OK")


# ------------------------------------------------------------- rescore
n = confidence.rescore(con)
assert n >= 4
assert con.execute("SELECT confidence FROM facts WHERE id=2").fetchone()[0] == 0.95, \
    "a model-derived score must NOT be silently replaced by a mechanical one"
assert con.execute("SELECT confidence FROM facts WHERE id=6").fetchone()[0] == 1.0, \
    "an author row is not machine-rescored"
print(f"rescore recomputed {n} python-derived scores, left model and author OK")


# -------------------------------------------------- entities and aliases
con.execute("INSERT INTO aliases (id, entity_id, alias) VALUES (1, 1, 'Alice')")
con.execute("INSERT INTO aliases (id, entity_id, alias) VALUES (2, 1, 'the Caterpillar')")
con.execute("INSERT INTO aliases (id, entity_id, alias) VALUES (3, 1, 'Gwendolyn')")
con.commit()

vals = sorted(r[0] for r in con.execute(
    "SELECT confidence FROM facts WHERE entity_id=1 AND confidence IS NOT NULL"))
ent = confidence.entity_score(con, 1)
assert ent is not None and min(vals) <= ent <= max(vals), (ent, vals)
print(f"entity scores as the median of its facts: {ent} OK")

# AN ENTITY WITH NO FACTS FALLS BACK TO MENTIONS - his ruling 2026-08-30.
# Named once and never again is noise; named twenty times with nothing
# extracted is a GAP in extraction, and the two must not score the same.
_e2 = con.execute("INSERT INTO entities (world_id, name, type, status) "
                  "VALUES (1,'Starton','location','provisional')").lastrowid
_e3 = con.execute("INSERT INTO entities (world_id, name, type, status) "
                  "VALUES (1,'Kingsreach','location','provisional')").lastrowid
_e4 = con.execute("INSERT INTO entities (world_id, name, type, status) "
                  "VALUES (1,'Nowhere','location','provisional')").lastrowid
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?,1,1)", (_e2,))
con.execute("INSERT INTO mentions (entity_id, chapter_id, count) VALUES (?,1,20)", (_e3,))
con.commit()
_lone, _lots = confidence.entity_score(con, _e2), confidence.entity_score(con, _e3)
assert confidence.band(_lone) == "complete trash", (_lone,)
assert _lots > _lone, (_lone, _lots)
assert _lots <= confidence.MENTION_CAP, "no fact, so it can never be probably real"
assert confidence.band(_lots) == "a coin toss", (_lots,)
assert confidence.entity_score(con, _e4) == 0.0, "named nothing, said nothing"
print(f"a factless entity scores on mentions: 1 -> {_lone}, 20 -> {_lots} OK")

used = confidence.alias_score(con, 1)          # 'Alice' - the canonical name
rare = confidence.alias_score(con, 2)          # appears once
never = confidence.alias_score(con, 3)         # appears never
assert never == 0.0, never
assert rare is not None and rare < used, (rare, used)
print(f"alias by usage: name {used} > rare {rare} > unused {never} OK")

counts = confidence.refresh_derived(con, 1)
# FOUR ENTITIES, NOT ONE. Three of them have no facts and would have been
# skipped as unscorable before the mention fallback - which is the whole
# point of it: an entity nothing was said about now has a score, so it has a
# band, so it can reach the queue instead of falling out of the system.
assert counts == {"entities": 4, "aliases": 3}, counts
assert con.execute("SELECT confidence FROM aliases WHERE id=3").fetchone()[0] == 0.0
print("derived scores written for a whole world OK")

con.close()
print("all confidence tests passed")
