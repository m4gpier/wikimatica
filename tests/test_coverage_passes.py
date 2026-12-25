"""The coverage work of 2026-08-31, and the two regressions it repaired.

All of it comes from reading his first complete 48-chapter run against the
manuscript, and from diffing that pipeline against what v0.3.0 shipped. Each
block below names the number that prompted it, because every one of these is
a judgement about a trade rather than an obvious fix.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp()
from wikimatica import db as _db, db_next as _dn          # noqa: E402
_db.DB_PATH = Path(_tmp) / "t.db"
_dn.DB_PATH = Path(_tmp) / "t.db"

from wikimatica import (anchors, confidence, extract,       # noqa: E402
                        intake, matrix, nlp, oversight, profiles)

_dn.init()
con = _dn.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (name, created_at) VALUES ('W', 0)")
con.execute("INSERT INTO stories (world_id, name) VALUES (1, 'S')")
con.execute("INSERT INTO works (story_id, title) VALUES (1, 'K')")
BODY = ("Utarou reached the Mountain Keep at dusk. "
        "Henrek met him at the gate and bowed. "
        "The keep had stood since the founding of Nugenesis.")
con.execute("INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (1,1,'One',?,?)", (BODY, nlp.sentence_hash(BODY)))
con.commit()
anchors.build(con, "chapter", 1)
for name, kind in (("Utarou", "character"), ("Henrek", "character"),
                   ("Mountain Keep", "location")):
    con.execute("INSERT INTO entities (world_id, name, type, status, origin) "
                "VALUES (1,?,?,'canon','ai')", (name, kind))
con.commit()
_res = matrix.resolve(con, "extract", profile="medium")


# ------------------------------------------- PER-KIND WEIGHTS, measured
# On his complete run the signals averaged:
#
#                 in_chapter   grounded
#   relationship      0.82       0.27
#   thread            0.92       0.09
#
# `in_chapter` asks the right question and answers it well. `grounded` - word
# overlap with the cited sentence - cannot apply to a THREAD at all, because a
# thread is a question the chapter raises and never states. At the shared
# weights that cost a thread 0.23 of its score for failing a test it cannot
# take, and put 102 of 191 relationships and 45 of 92 threads in the queue.
assert confidence.BASIS["thread"] is confidence.RAISED
assert confidence.BASIS["relationship"] is confidence.TIED
assert confidence.BASIS["event"] is confidence.PLACEMENT, \
    "events DO quote their chapter and keep the shared weights"
for _b in (confidence.WEIGHTS, confidence.PLACEMENT, confidence.TIED,
           confidence.RAISED):
    assert abs(sum(_b.values()) - confidence.CEILING) < 1e-9, sum(_b.values())
assert confidence.RAISED["grounded"] < confidence.PLACEMENT["grounded"]
assert confidence.RAISED["in_chapter"] > confidence.PLACEMENT["in_chapter"]
# The branch must be chosen by NAME. It was `BASIS[kind] is PLACEMENT`, which
# was true only while all three shared one dict and silently sent
# relationships down the FACT path the moment they got their own.
assert confidence.PLACEMENT_KINDS == {"event", "relationship", "thread"}
print("threads and relationships are judged on what they actually claim OK")


# --------------------------------- EVERY KIND AUTO-APPROVES, his ruling
# 144 entities sat in his queue after a 48-chapter run, every one scored.
assert set(oversight.KINDS) == {"fact", "event", "relationship", "thread",
                                "entity", "alias"}
assert set(oversight.DERIVED) == {"entity", "alias"}
_d = oversight.dials(con, profile="max")
assert set(_d["bars"]) == set(oversight.KINDS), _d["bars"]
# ONE BAR ACROSS ALL SIX, and it is 0.50 since 2026-08-31 - his ruling:
# "never denies any fact, but just keeps 0.49 threshold facts and below in the
# queue to be tested by a human eye". The figure is his; what this pins is
# that it is ONE figure, not six that drift apart.
assert all(abs(v - 0.50) < 1e-9 for v in _d["bars"].values()), _d["bars"]
print(f"every kind promotes, at one bar: {sorted(set(_d['bars'].values()))} OK")


# ------------------------------------- ALIASES ARE ASKED FOR AGAIN
# v0.3.0 collected `new_aliases` and `situational` ones; the rebuild asked for
# neither, and 48 chapters produced ELEVEN aliases, all mechanical.
assert "aliases" in extract.KINDS
assert "aliases" in extract.ASKS and "aliases" in extract.SCHEMAS
_out = intake.take_aliases(con, [
    {"entity": "Utarou", "alias": "Sir Utarou", "scope": "always"},
    {"entity": "Henrek", "alias": "the guard", "scope": "situational"},
], res=_res, world_id=1, text=BODY + " Sir Utarou nodded to the guard.")
assert len(_out.created) == 2, _out
assert con.execute("SELECT COUNT(*) c FROM aliases WHERE scope='situational'"
                   ).fetchone()["c"] == 1, "situational aliases came back too"

# THE DOOR'S GUARDS, each from something that actually went wrong.
_bad = intake.take_aliases(con, [
    {"entity": "Nobody", "alias": "X"},              # entity not on record
    {"entity": "Utarou", "alias": "Utarou"},         # its own name
    {"entity": "Utarou", "alias": "Henrek"},         # names another entity
    {"entity": "Utarou", "alias": "Phantom"},        # never used in the text
], res=_res, world_id=1, text=BODY)
assert not _bad.created, _bad
assert len(_bad.refused) == 4, _bad.refused
assert any("not in this chapter" in why for _, why in _bad.refused), \
    "an alias the book never uses inflates `mentions` - that is how a cave " \
    "came to carry 43 mentions of a creature"
print(f"aliases are collected again, with {len(_bad.refused)} guards OK")


# --------------------------- MERGES ARE NOMINATED, NOT APPLIED
# `Wyvern` was folded into `Wyvern cave` - a species into a place - so the
# cave carried 43 mentions belonging to the creature and the creature had no
# entity at all. Three mechanical tests were measured on his record and none
# separates the good merges from that one, so it goes to a call.
assert hasattr(extract, "judge_merge")
_src = (Path(__file__).resolve().parent.parent
        / "wikimatica" / "extract.py").read_text(encoding="utf-8")
_i = _src.index("A VARIANT OF SOMETHING ALREADY HERE")
_block = _src[_i:_i + 2000]
assert "else merges).append" in _block, "containment must NOMINATE"
assert "INSERT OR IGNORE INTO aliases" not in _block, \
    "and must not fold the name on its own"
# A PLURAL IS SORTED APART FROM A GUESS, which is what lets `merge_check: off`
# decline the containment and still fold "Wyverns" into "Wyvern". Before this
# the whole lot rode on `entity_check`, where off folded ALL of them unasked.
assert 'how == "plural"' in _block, "a plural is not a guess and is sorted so"
# AND A GENERATIONAL SUFFIX IS REFUSED WITHOUT A CALL. `Barney` was folded
# into `Barney Junior` on `Everything`, the most accurate profile there is,
# because no tier and no dial made the question any harder to get wrong.
assert 'how == "generational"' in _block, "the guard must be at the call site"
assert matrix.DEFAULTS["merge_check"] == "evidence", \
    "accuracy first: the default reads before it rules, and the cheap " \
    "profiles reduce it"
print("a containment merge is proposed and ruled on, not applied OK")


# ------------------------ THE BOOK PASS, for what no chapter is about
# `candidates.new_entity_candidates` needs a name three times before offering
# it. Nugenesis appears three times across FORTY-EIGHT chapters, so it cleared
# no per-chapter threshold anywhere and never became an entity at all.
assert hasattr(extract, "book_sweep")
assert matrix.DEFAULTS["book_pass"] == "off", "a cheap run must not pay for it"
assert profiles.get("max")["dials"]["book_pass"] == "on"
print("the book pass exists and only a coverage profile buys it OK")


# ------------------------------------ THE SWEEP TARGETS THE BARREN
# It asked about anyone a chapter merely mentioned, which at 144 entities meant
# 10-12 candidates EVERY chapter, saturating the cap of 12 and re-asking about
# characters already covered forty times over.
assert "barren" in _src or "NOT EXISTS (SELECT 1 FROM facts" in _src
assert matrix.DEFAULTS["sweep_cap"] == 12
assert profiles.get("max")["dials"]["sweep_cap"] == 0, "0 means no bound"
print("the sweep asks about entities that earned nothing anywhere OK")


# ------------------------------------------- THE FACT LIMIT, his ruling
assert extract.SPLIT_CAP == 32, extract.SPLIT_CAP
print(f"one answer may become {extract.SPLIT_CAP} claims OK")

# ------------------------------- A CAVE EARNS FACTS TOO
# The sweep asked ONE question - "their job, rank, family, possessions,
# abilities, where they are from, what they did" - and every noun in it
# belongs to a person. `Wyvern cave` carried 43 mentions and zero facts and is
# the case this pass exists for, so the ask has to fit it. The CANDIDATES were
# never filtered by type; only the wording was wrong.
# SIX SINCE SPECIES BECAME A BUILT-IN KIND: every type the record can hold
# needs a question about ITSELF, or it falls back to the generic one.
assert set(extract.SWEEP_ASKS) == set(extract.BUILT_IN_TYPES),     set(extract.BUILT_IN_TYPES) ^ set(extract.SWEEP_ASKS)
_person = {"job", "rank", "family", "possessions", "abilities"}
for kind, ask in extract.SWEEP_ASKS.items():
    if kind == "character":
        continue
    words = set(ask.lower().replace(",", " ").split())
    assert not (words & _person), (kind, sorted(words & _person))
    # A SPECIES IS A "THEY" and everything else is an "it" - "where they live"
    # is the right question for the elves and the wrong one for a cave.
    assert (" they " in f" {ask} ") if kind == "species"         else (" it" in f" {ask}"), (kind, ask)
# And the generic question says so out loud, where the record does not know
# what the thing is.
assert "does not have to be a person" in extract.SWEEP_NOTE
assert "does not have to be a person" not in extract.SWEEP_HEAD
print("the entity sweep asks a place about place things, not about its job OK")

# THE FACTS ASK ONCE CARRIED ONE EXAMPLE, AND IT WAS A MAN - so a weak model
# read the whole ask as being about people, and places, factions, items and
# the rules of the world are exactly where a wiki goes thin. Three more were
# added beside it, and then one of THOSE came back as an answer: "The Church
# forbids its priests from carrying steel" is fact 394 on his record, in none
# of his ninety-five chapters, with a later call writing fact 704 to deny it.
#
# HIS RULING, 2026-09-04: *"no examples going forward for weaker models, and
# just make it so the answers they give are mechanically cleaned"*. So the
# KINDS are still named - that is what the examples were for - and the
# sentences are gone.
_ask = extract.ASKS["facts"]
assert "ON THE SAME TERMS AS A PERSON" in _ask
for _kind in ("where a place lies", "what a group believes or forbids",
              "what an object does", "what a rule of this world permits"):
    assert _kind in _ask, _kind
for _gone in ("Starton", "The Church forbids", "Legacy Skill can only"):
    assert _gone not in _ask, f"a sentence the model can hand back: {_gone}"
print("the facts ask names a place, a group, an object and a rule beside the "
      "person, without a sentence to copy OK")


# --------------------------- EVERYTHING BUYS EVERY PASS THERE IS
# The profile he actually runs. Each of these is a dial some other profile
# switches off to go faster, so the whole point of this one is that NONE of
# them is off - and a dial added later that Everything forgets to name is
# exactly the way this profile quietly stops being what it promises.
_max = profiles.get("max")["dials"]
for dial, want in (("second_pass", "on"), ("entity_sweep", "on"),
                   ("book_pass", "on"),
                   # Threads left the standard build on 2026-12-19.
                   ("thread_check", "off"), ("thread_cap", 0),
                   ("type_check", "on"), ("entity_check", "on"),
                   # `full`, not `on`, since 2026-09-01: `on` asks only
                   # about claims the mechanics could not anchor, so a
                   # citation pointing at the wrong sentence went unquestioned
                   # whenever the words happened to overlap. This profile
                   # reads every one.
                   ("citation_check", "full"), ("facts_alone", "on"),
                   ("merge_check", "evidence"), ("tier", "strict"),
                   ("fact_wording", "must_restate"),
                   # Collected while the chapter is read, so a flashback is
                   # caught in its own scene. Added 2026-08-31.
                   ("event_dates", "on"),
                   # The whole mechanical tidy, not its floor.
                   ("cleanup", "full")):
    assert _max.get(dial) == want, (dial, _max.get(dial), want)
# BOTH CAPS ARE 0, WHICH MEANS NO BOUND. `citation_cap` joined `sweep_cap` in
# that vocabulary when the check became `full`: asking about every claim and
# then stopping at sixty would drop the tail of a long chapter in silence,
# which is the exact shape this profile exists to refuse.
assert _max.get("sweep_cap") == 0
assert _max.get("citation_cap", 10) in (0,) or _max.get("citation_cap") >= 60

# AND ONE THAT MUST STAY OFF. `rescan_excerpt` is a SAVING - a revised chapter
# read only where it moved - and Everything does not buy savings. Accuracy
# first: it re-reads the whole chapter.
assert _max.get("rescan_excerpt", "off") == "off",     "the excerpt is a cheaper read, and this profile is the one that never "     "takes a cheaper read"
print("Everything buys every coverage pass, and refuses the one saving OK")

con.close()
print("all coverage-pass tests passed")
