"""Old-scan parity: everything v0.3.0's scan could do, the rebuilt one can too.

The 2026-08-31 audit compared `extraction.build_prompt` + `apply_extraction`
against `extract.scan_chapter` + `intake` and found six things the rebuild had
lost or never wired. His rulings, and what each test below pins:

  * IN-WORLD DATES are a per-profile dial. Off keeps v0.3.0's other
    arrangement, where a dedicated timeline pass is the only thing that asks
    about time; on collects the marker while the chapter is being read
  * THE DISAMBIGUATION BLOCK RENDERS AT EVERY LEVEL, with the old cues back -
    his own notes, the debut, the retirement window
  * THE MECHANICAL CLEANUPS run at the end of a scan again, per profile, with
    relationship consolidation universal
  * A MUTUAL TIE JOINS TWO OF A KIND, refused at the door rather than pruned
    afterwards. `has` is the one exemption
  * A REVISED CHAPTER is re-numbered before it is re-read, and may be read
    only where it changed
  * the `has` guard is written once
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Run on its own, this would reach a real backend: the end-of-scan passes are
# given no stand-in and would ask the configured backend.
import _offline  # noqa: E402,F401
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, db_next as dn, extract, intake, matrix, scan

# THE SHIPPED STAND-IN, not a second one - the same choice `test_scan_next`
# made, and for the same reason: a stand-in that answers every kind whatever
# was asked gets its facts refused and looks like a bug in the door.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

_TMP_DB = Path(tempfile.mkdtemp()) / "next.db"
# BOTH MODULE PATHS, or `db.connect()` reaches the author's own record - the
# cleanup pass below calls straight into `extraction`, which uses it.
import wikimatica.db as _db_iso  # noqa: E402
_db_iso.DB_PATH = _TMP_DB
dn.DB_PATH = _TMP_DB
_db_iso.init()
dn.init()
con = dn.connect()
matrix.seed_calls(con)

CH = ("Julia crossed the bridge at dawn. She had not seen the tower in years. "
      "The guard waved her through without a word. "
      "Julia climbed the stair to the room at the top.")

con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (1,1,1,?)",
            (CH,))
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES (2,1,2,?)",
            ("A later chapter nobody reads.",))
# The Julia problem, in miniature: two entities, one name, both of them alive
# in this chapter - the elder with a retirement ahead of her, the younger with
# a debut the author set himself.
con.execute("INSERT INTO entities (id, world_id, name, type, summary, "
            "clarifier, retired_after_chapter) "
            "VALUES (1,1,'Julia','character','The elder Julia.','the elder',2)")
con.execute("INSERT INTO entities (id, world_id, name, type, summary, "
            "debut_chapter) "
            "VALUES (2,1,'Pink Julia','character','Her successor.',1)")
con.execute("INSERT INTO aliases (entity_id, alias, scope) "
            "VALUES (2,'Julia','always')")
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (3,1,'The Tower','location')")
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (4,1,'Stair-climbing','concept')")
con.execute("INSERT INTO notes (world_id, target_kind, target_id, type, body, "
            "created_at) VALUES (1,'entity',1,'disambiguation',"
            "'The elder Julia wears grey.',?)", (dn.now(),))
con.commit()
anchors.build(con, "chapter", 1)


# ------------------------------------------------ 1. in-world dates, per profile
off = matrix.resolve(con, "extract", run={"event_dates": "off"})
on = matrix.resolve(con, "extract", run={"event_dates": "on"})

p_off, s_off = extract.build_prompt(con, "chapter", 1, 1, ("events",), res=off)
p_on, s_on = extract.build_prompt(con, "chapter", 1, 1, ("events",), res=on)

assert "TIME ANCHOR" not in p_off
assert "in_world_date" not in s_off["properties"]["events"]["items"]["properties"]
assert "TIME ANCHOR" in p_on, p_on[:400]
assert "in_world_date" in s_on["properties"]["events"]["items"]["properties"]
# OPTIONAL, always: `required` would have a constrained decoder invent a date
# for every event, which is worse than collecting none.
assert "in_world_date" not in s_on["properties"]["events"]["items"]["required"]
assert matrix.DEFAULTS["event_dates"] == "off", \
    "off is v0.3.0's other arrangement, and the default until he sets one"
print("in-world dates: asked for only when the profile says so, and never "
      "required OK")

# And what comes back is written. The old pipeline's column was never filled by
# the rebuild at all - 254 events, not one date.
got = intake.take_events(con, [{"description": "Julia crossed the bridge.",
                                "sentence_id": None, "chapter_id": 1,
                                "in_world_date": "three months earlier"}],
                          res=on, story_id=1)
row = con.execute("SELECT in_world_date FROM events WHERE id=?",
                  (got.created[0],)).fetchone()
assert row["in_world_date"] == "three months earlier", dict(row)
# An empty string is not a date: it reads as "one was recorded" everywhere
# downstream, and the timeline then has an event it cannot place.
got = intake.take_events(con, [{"description": "The guard waved.",
                                "sentence_id": None, "chapter_id": 1,
                                "in_world_date": ""}],
                          res=on, story_id=1)
row = con.execute("SELECT in_world_date FROM events WHERE id=?",
                  (got.created[0],)).fetchone()
assert row["in_world_date"] is None, dict(row)
print("a date the model states is stored, and an empty one is not OK")


# ------------------------------- 2. the disambiguation block, at every level
for res in (matrix.resolve(con, "extract", run={"disambiguate": "off",
                                                "entity_windows": "off"}),
            matrix.resolve(con, "extract", run={"disambiguate": "on"})):
    prompt, _ = extract.build_prompt(con, "chapter", 1, 1, ("facts",), res=res)
    assert "DISAMBIGUATION" in prompt, \
        "a profile cannot switch off knowing that two entities share a name - " \
        "that is not a cheaper answer, it is a wrong one"
    assert "The elder Julia wears grey." in prompt, "his own ruling comes first"
    assert "retired after Ch 2" in prompt, prompt
    assert "first appears Ch 1 (author-set)" in prompt, prompt
print("the disambiguation block renders at every level, with his notes, the "
      "debut and the retirement window OK")


# --------------------------------------- 3. a mutual tie joins two of a kind
def _rel(a, b, rtype):
    return intake.take_relationships(
        con, [{"entity_a": a, "entity_b": b, "type": rtype, "note": "",
               "sentence_id": None, "chapter_id": 1}], res=off)


# CHANGED BY P4 (plan section 7), and the change is the point. A cross-type
# mutual tie used to be REFUSED; twenty of his fifty refusals were that rule
# turning a real relationship away because the vocabulary had nowhere to put
# it. It is RETYPED to `other` now, carrying its note — the model committed to
# a relationship, and filing it imprecisely beats losing it (rule 4).
_placed = _rel(2, 3, "ally")
assert not _placed.refused, "a tie is no longer lost to the vocabulary"
assert _placed.retyped == 1, _placed.counts()
assert con.execute("SELECT type FROM relationships WHERE id=?",
                   (_placed.created[0],)).fetchone()["type"] == "other"
# `has` STILL JOINS A CHARACTER TO A THING, which is what it is for — entity
# 4 is a concept. It no longer takes a LOCATION at `b`: a character's tie to a
# place is `is_from`, `lives_in`, `leads` or `located_in` now, which is most
# of what the widening was for.
assert len(_rel(2, 4, "has").created) == 1, "`has` joins a character to a thing"
assert _rel(2, 3, "has").retyped == 1, \
    "and a character does not `has` a location — that is `lives_in` or kin"
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (5,1,'The Guard','character')")
con.commit()
assert len(_rel(2, 5, "ally").created) == 1, "two of a kind still admitted"
print("a tie the table cannot place is retyped, never dropped; `has` keeps "
      "its own job OK")

# AND THE TABLE IS THE ONE AUTHORITY. The two hand-rolled guards it replaced —
# "`has` is for things, not people" and "a mutual tie joins two of a kind" —
# are gone from the door, so there is nowhere left for a second copy to drift.
src = (Path(__file__).resolve().parent.parent / "wikimatica"
       / "intake.py").read_text(encoding="utf-8")
# CODE, NOT PROSE: the comment describing the removed guard still names it,
# and should — the phrase is how anyone searching for the old rule finds out
# where it went.
_code = "\n".join(ln for ln in src.splitlines()
                  if not ln.lstrip().startswith("#"))
assert "is for things, not people" not in _code, \
    "the hand-rolled guard survived the table that replaced it"
assert "a mutual tie joins two of a kind" not in _code
assert "ties.place(" in src, "the door asks the table"
from wikimatica import ties as _ties  # noqa: E402
assert _ties.place("ally", "character", "location")[0] == "other"
assert _ties.place("is_from", "location", "character")[1] is True, \
    "ends given the wrong way round are swapped, not refused"


# ------------------------------------------- 4. an excerpt of a revised chapter
whole = extract.numbered(con, "chapter", 1)
part = extract.numbered(con, "chapter", 1, only={1, 4})
assert whole.count("[...]") == 0
assert part.count("[...]") == 1, part
# THE NUMBERS ARE THE REAL ONES, or a citation from an excerpt points at the
# wrong sentence of the whole chapter.
assert part.startswith("[1] Julia crossed"), part
assert "[4] Julia climbed" in part, part
assert "[2]" not in part and "[3]" not in part
prompt, _ = extract.build_prompt(con, "chapter", 1, 1, ("facts",), res=off,
                                 only={1, 4})
assert "CHANGED part of a revised chapter" in prompt
assert matrix.DEFAULTS["rescan_excerpt"] == "off", \
    "accuracy first: whole is the default and the saving is the reduction"
print("an excerpt keeps the real sentence numbers, marks its holes, and says "
      "what it is OK")


# --------------------------------------- 5. a revised chapter is re-numbered
REVISED = CH.replace("The guard waved her through without a word.",
                     "The guard barred the way. She showed him the seal.")
con.execute("UPDATE chapters SET text=?, content_hash='new', "
            "last_extracted_hash='old' WHERE id=1", (REVISED,))
con.commit()
before = {r["idx"]: anchors.text_of(con, r["id"]) for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1 AND idx > 0")}
assert before[3] != "The guard barred the way.", \
    "before the rebase the stored spans slice the NEW text at the OLD offsets " \
    "- which is the bug: every line shown to the model cut in the wrong place"

from scan_next import FakeModel as Fake  # noqa: E402

out = scan.run(con, 1, [1], model="m",
               provider_for=lambda cid: Fake(con, cid),
               overrides={"cleanup": "rels"})
after = {r["idx"]: anchors.text_of(con, r["id"]) for r in con.execute(
    "SELECT id, idx FROM sentences WHERE source_id=1 AND idx > 0")}
assert after[3] == "The guard barred the way.", after
assert len(after) == len(before) + 1, (len(before), len(after))
print("a revised chapter is re-numbered before it is re-read, so the spans and "
      "the text agree again OK")


# ------------------------------------------- 6. the cleanups run after a scan
assert out["cleanup"]["level"] == "rels"
assert "rel_merged" in out["cleanup"] and "cross_type_rels" in out["cleanup"]
assert matrix.DEFAULTS["cleanup"] == "rels", \
    "relationship consolidation is universal, his ruling; the rest is per profile"
# AN UNKNOWN LEVEL IS THE FLOOR, not a crash and not silence.
out2 = scan.run(con, 1, [], model="m",
                provider_for=lambda cid: Fake(con, cid),
                overrides={"cleanup": "nonsense"})
assert out2["cleanup"]["level"] == "nonsense"
assert "rel_merged" in out2["cleanup"]
# And the fullest level is reachable by name.
out3 = scan.run(con, 1, [], model="m",
                provider_for=lambda cid: Fake(con, cid),
                overrides={"cleanup": "full"})
assert "dup_pairs" in out3["cleanup"], out3["cleanup"]
print("the mechanical cleanups run at the end of a scan again, at the level "
      "the profile names OK")

for name in ("event_dates", "rescan_excerpt", "cleanup"):
    assert name in matrix.DIRECT, name
    import wikimatica.profiles as _p
    assert name in _p.SETTABLE, name
print("all three dials are settable from a profile OK")

# ------------------------------- THE WORLD'S OWN KINDS ARE FIRST-CLASS
# Monster Girls keeps `skill` and had 38 entities under it. A custom kind was
# already OFFERED in the enum by `allowed_types` - but being allowed and being
# EXPLAINED are different things, and every prompt that named the five built-in
# kinds and stopped there taught the model that a skill is a `concept`, which
# is the bucket the type check exists to empty.
con.execute("INSERT INTO entity_types (world_id, key, label, color) "
            "VALUES (1,'skill','skill','#6b5b95')")
con.execute("INSERT INTO entities (id, world_id, name, type) "
            "VALUES (9,1,'Perfect Immortality','skill')")
con.commit()

assert extract.custom_types(con, 1) == [("skill", "skill")]
assert "skill" in extract.allowed_types(con, 1)
_p, _schema = extract.build_prompt(con, "chapter", 1, 1, ("entities",), res=off)
# NOT "a {label}": his label may be plural or capitalised - "Skills" - and
# "a Skills" reads as a mistake the model then has to interpret.
assert "`skill` (he calls these: skill)" in _p, _p[-400:]
assert "WINS over `concept`" in _p
assert "skill" in _schema["properties"]["entities"]["items"]["properties"]["type"]["enum"]

# The sweep asks a skill about itself rather than about its family.
_asked = {}


class _Fake:
    supports_schema = True

    def complete(self, prompt, model, timeout=600, run_id=None, schema=None,
                 sample=None, think=None):
        _asked["p"] = prompt
        return {"text": '{"facts": []}', "input_tokens": 1,
                "output_tokens": 1, "estimated": False}


extract.sweep_entities(con, 1, 1, names=["Perfect Immortality"],
                       prompt_body="BODY", model="m", provider=_Fake(),
                       res=off)
assert "this world files it under: skill" in _asked["p"], _asked["p"][-300:]
assert "job, rank, family" not in _asked["p"]
print("a world's own kind reaches the entities ask, the enum and the sweep OK")

# AND IT CROSSES OVER WITH THE TEXT. `carry_manuscripts` moved worlds, stories,
# works and chapters; the vocabulary he invented stayed behind in the old file,
# so the rebuilt record did not offer the word `skill` at all.
assert "entity_types" in scan.MANUSCRIPT_TABLES

print("all scan parity tests passed")
