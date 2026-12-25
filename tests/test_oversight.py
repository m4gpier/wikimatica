"""Oversight (wikimatica/oversight.py) - what reaches him for a ruling.

What these tests pin:

  * the five named levels expand into the four mechanisms of 8.1, and any one
    of those dials can still be overridden on its own through the matrix
  * PER-KIND STRICTNESS: facts are held to a higher bar than events at the same
    level, without needing a separate level for it
  * the bar is ONE line doing two jobs - at or above it a row promotes, below
    it the row waits - so laziness can promote MORE but never promote something
    the bar was protecting
  * `maximum` promotes NOTHING and `off` promotes everything
  * PROTECTION IS A SECOND, HIGHER BAR (his ruling closing open item 5): a
    promoted row gains `no-destroy` only above it, and an existing protection
    is never relaxed
  * the SAMPLED AUDIT holds back a slice of otherwise-promotable rows, and is
    deterministic so a re-run picks the same slice
  * a sweep RECOMPUTES confidence rather than trusting a row written earlier in
    the run
  * `preview` reports exactly what a sweep would do, and changes nothing
  * the REVIEW GATE holds a chapter that left rows unruled and releases it once
    they are ruled
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import (anchors, confidence, db_next as dn, matrix, nlp,
                        oversight, review)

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

CH1 = ("Utarou carried a plain iron sword. He had bought it in the northern "
       "market. The innkeeper eyed the blade warily.")
CH2 = "Beatrice guarded the gate. She had held the post for nine years."

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH1,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (2,1,2,?)",
            (CH2,))
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (1,1,'Utarou','character')")
con.commit()
anchors.build(con, "chapter", 1)
anchors.build(con, "chapter", 2)
sent = {(r["source_id"], r["idx"]): r["id"] for r in con.execute(
    "SELECT id, source_id, idx FROM sentences")}


def mkfact(fid, statement, chapter, idx, stated=1):
    subj, pred, obj = nlp.structure(statement)
    con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, obj, "
                "stated, origin, model, tier) VALUES (?,1,?,?,?,?,?,'ai','m',"
                "'strict')", (fid, statement, subj, pred, obj, stated))
    con.commit()
    anchors.cite(con, "fact", fid, sent[(chapter, idx)], primary=True)
    confidence.apply(con, "fact", fid)


def mkevent(eid, description, chapter, idx):
    con.execute("INSERT INTO events (id, story_id, description, origin, model, "
                "tier) VALUES (?,1,?,'ai','m','strict')", (eid, description))
    con.commit()
    anchors.cite(con, "event", eid, sent[(chapter, idx)], primary=True)
    confidence.apply(con, "event", eid)


mkfact(1, "Utarou carried a plain iron sword.", 1, 1)
mkfact(2, "Utarou bought the sword in the northern market.", 1, 2)
mkfact(3, "The innkeeper distrusted Utarou.", 1, 3, stated=0)   # inferred
mkfact(4, "Beatrice guarded the gate.", 2, 1)
mkevent(1, "Utarou buys a sword in the northern market.", 1, 2)

SCORES = {f["id"]: f["confidence"] for f in con.execute(
    "SELECT id, confidence FROM facts ORDER BY id")}
print(f"fixture confidences: {SCORES}")


def status(kind, i):
    row = con.execute(
        f"SELECT status, protection FROM {review.TABLE[kind]} WHERE id=?",
        (i,)).fetchone()
    return row["status"], row["protection"]


def reset():
    for kind in ("fact", "event"):
        con.execute(f"UPDATE {review.TABLE[kind]} SET status='provisional', "
                    "protection='open'")
    con.commit()


# ---------------------------------------------------- the level and its dials
d = oversight.dials(con)
assert d["level"] == "medium", d
assert d["bars"]["fact"] > d["bars"]["event"], d["bars"]
print(f"default level {d['level']}, facts held higher than events: "
      f"fact {d['bars']['fact']} > event {d['bars']['event']} OK")

matrix.set_dial(con, "profile", "p", "oversight", "maximum")
d = oversight.dials(con, profile="p")
assert d["level"] == "maximum" and d["level_from"] == "profile", d
# `run` is never STORED - the dials table refuses the layer on purpose, since
# a run's choices last exactly as long as the run. It is passed in live.
d = oversight.dials(con, run={"oversight": "off"}, profile="p")
assert d["level"] == "off" and d["level_from"] == "run", d
print("the level resolves through the matrix, run over profile OK")

d = oversight.dials(con, run={"oversight": "medium", "oversight_audit": 0,
                              "oversight_bar_fact": 0.9})
assert d["audit"] == 0 and d["won"]["audit"] == "run", d
assert d["bars"]["fact"] == 0.9 and d["bars"]["event"] == 0.60, d["bars"]
print("each mechanism is individually overridable, the rest of the level "
      "standing OK")


# ------------------------------------------------------------ maximum and off
reset()
out = oversight.sweep(con, 1, run={"oversight": "maximum"})
assert out["promoted"] == 0, out
# SIX, NOT FIVE, since 2026-08-31: entities and aliases joined `KINDS` when he
# ruled that confident rows of ANY kind auto-approve, so the fixture's entity
# is now swept alongside the four claim kinds.
assert out["held_low"] == 6, out
assert status("fact", 1) == ("provisional", "open")
print(f"maximum promotes nothing: {out['held_low']} held, 0 promoted OK")

reset()
out = oversight.sweep(con, 1, run={"oversight": "off", "oversight_audit": 0})
assert out["promoted"] == 6, out   # five claims + the fixture's entity
assert out["held_low"] == 0 and out["held_audit"] == 0, out
print(f"off promotes everything: {out['promoted']} promoted OK")


# --------------------------------------------------- the bar is the same line
# The one guarantee that makes laziness safe: a lower bar promotes MORE, and
# every row a higher bar held back is a strict subset of what a lower one does.
promoted_at = {}
for level in ("maximum", "high", "medium", "low", "off"):
    reset()
    o = oversight.sweep(con, 1, run={"oversight": level, "oversight_audit": 0})
    promoted_at[level] = {
        (k, r["id"]) for k in ("fact", "event")
        for r in con.execute(
            f"SELECT id FROM {review.TABLE[k]} WHERE status='canon'")}
    assert o["held_audit"] == 0
order = ["maximum", "high", "medium", "low", "off"]
for a, b in zip(order, order[1:]):
    assert promoted_at[a] <= promoted_at[b], (a, b, promoted_at[a],
                                              promoted_at[b])
print("laziness is monotone - each level promotes a superset of the stricter "
      f"one: {[len(promoted_at[l]) for l in order]} OK")


# ------------------------------------------------------ protection is a second bar
reset()
out = oversight.sweep(con, 1, run={"oversight": "off", "oversight_audit": 0,
                                   "oversight_protect": 0.7})
protected = [i for i in SCORES if status("fact", i)[1] == "no-destroy"]
expected = [i for i, s in SCORES.items() if s >= 0.7]
assert protected == expected, (protected, expected, SCORES)
assert out["promoted"] > out["protected"], out
print(f"promotion is not protection: {out['promoted']} promoted, "
      f"{out['protected']} of them protected OK")

reset()
con.execute("UPDATE facts SET protection='locked' WHERE id=1")
con.commit()
oversight.sweep(con, 1, run={"oversight": "off", "oversight_audit": 0,
                             "oversight_protect": 0.0})
assert status("fact", 1) == ("canon", "locked"), status("fact", 1)
con.execute("UPDATE facts SET protection='open' WHERE id=1")
con.commit()
print("an existing protection is never relaxed by a sweep OK")


# ----------------------------------------------------------- the sampled audit
reset()
big = oversight.sweep(con, 1, run={"oversight": "off", "oversight_audit": 100})
assert big["promoted"] == 0 and big["held_audit"] == 5, big
print(f"a 100% audit holds everything back: {big['held_audit']} held OK")

first = [oversight.audited("fact", i, 50) for i in range(40)]
again = [oversight.audited("fact", i, 50) for i in range(40)]
assert first == again
assert 0 < sum(first) < 40, sum(first)
print(f"the audit is deterministic and spreads: {sum(first)}/40 of a 50% "
      "sample, identical on a re-run OK")


# ------------------------------------------------- the sweep recomputes the score
reset()
con.execute("UPDATE facts SET confidence=0.01 WHERE id=1")
con.commit()
oversight.sweep(con, 1, run={"oversight": "medium", "oversight_audit": 0})
fresh = con.execute("SELECT confidence FROM facts WHERE id=1").fetchone()[0]
assert abs(fresh - SCORES[1]) < 1e-6, (fresh, SCORES[1])
assert status("fact", 1)[0] == "canon", status("fact", 1)
print(f"a stale stored score is recomputed before it decides anything: "
      f"0.01 -> {fresh} OK")


# ------------------------------------------------------------------- preview
reset()
before = con.execute("SELECT COUNT(*) c FROM facts "
                     "WHERE status='canon'").fetchone()["c"]
p = oversight.preview(con, 1, run={"oversight": "low", "oversight_audit": 0})
after = con.execute("SELECT COUNT(*) c FROM facts "
                    "WHERE status='canon'").fetchone()["c"]
assert before == after == 0, (before, after)
real = oversight.sweep(con, 1, run={"oversight": "low", "oversight_audit": 0})
assert p["promoted"] == real["promoted"], (p, real)
assert p["by_kind"] == real["by_kind"], (p["by_kind"], real["by_kind"])
print(f"preview matches the sweep exactly and writes nothing: "
      f"{p['promoted']} promoted OK")


# ----------------------------------------------------------- the review gate
reset()
assert oversight.gate_holds(con, 1, 1)["holds"] is False
print("the gate is off unless something turns it on OK")

# THE GATE AND THE LEVEL MUST COMPOSE. The first version counted every
# provisional row, so it stopped a run on 45 items and the sweep that followed
# promoted 42 of them - interrupting him to rule on things oversight had
# already decided not to ask about.
raw = oversight.unruled_in(con, 1, 1)
gmax = oversight.gate_holds(con, 1, 1, run={"review_gate": "on",
                                            "oversight": "maximum"})
assert gmax["holds"] and gmax["waiting"] == raw, (gmax, raw)
print(f"at maximum the gate holds on everything: {gmax['waiting']}/{raw} OK")

goff = oversight.gate_holds(con, 1, 1, run={"review_gate": "on",
                                            "oversight": "off",
                                            "oversight_audit": 0})
assert goff["holds"] is False and goff["waiting"] == 0, goff
print("at off it never holds, because nothing will reach him OK")

gmed = oversight.gate_holds(con, 1, 1, run={"review_gate": "on",
                                            "oversight": "medium",
                                            "oversight_audit": 0})
assert 0 < gmed["waiting"] < raw, (gmed, raw)
print(f"at medium it holds only on what the sweep will leave: "
      f"{gmed['waiting']} of {raw} OK")

# The one row below the bar is the INFERRED fact - the doubtful one - which is
# the whole promise: laziness shows fewer, never less doubtful.
assert oversight.unruled_in(con, 1, 1, kinds=("fact",),
                            d=oversight.dials(con, run={"oversight": "medium",
                                                        "oversight_audit": 0})) == 1
print("and what it holds is the doubtful one, not an arbitrary one OK")

g2 = oversight.gate_holds(con, 1, 2, run={"review_gate": "on",
                                          "oversight": "maximum"})
assert g2["waiting"] == 1, g2
print(f"it counts per chapter, not per world: chapter 2 has {g2['waiting']} OK")

for i in (1, 2, 3):
    review.approve(con, "fact", i, world_id=1, propagate=False)
review.approve(con, "event", 1, world_id=1, propagate=False)
g3 = oversight.gate_holds(con, 1, 1, run={"review_gate": "on",
                                          "oversight": "maximum"})
assert g3["holds"] is False and g3["waiting"] == 0, g3
assert oversight.gate_holds(con, 1, 2, run={"review_gate": "on",
                                            "oversight": "maximum"})["holds"]
print("and releases once its chapter is ruled, while chapter 2 still holds OK")

# ---------------------------------------- what each profile throws, his ruling
# "Exacting keeps everything, balanced throws trash, quick throws everything
# less than 0.5". THROWN IS `obsolete`, NOT DELETED - nobody looked at these
# rows, so a scoring bug must not cost him real extractions silently. A human
# rejection still deletes, because a human looked.
assert oversight.throw_floor(con, 1, profile="strict") == 0.0
assert oversight.throw_floor(con, 1, profile="medium") == 0.25
assert oversight.throw_floor(con, 1, profile="fast") == 0.50
# The RUN's profile wins over the world's stored one, like every other dial.
assert oversight.throw_floor(con, 1, profile="fast")     != oversight.throw_floor(con, 1, profile="strict")
print("the throw floor follows the profile: keep all / trash / under a half OK")

print("all oversight tests passed")
