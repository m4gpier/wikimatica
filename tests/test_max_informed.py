"""What the max profile is TOLD — his ruling of 2026-09-04.

*"Make sure scanning max profile is optimized for BEST information possible,
not handicapped by machine guarding for weak models."* Three faults, one
shape: a mechanical bound deciding what the model may rule on, in the profile
whose whole promise is that nothing goes unrecorded.

1. `known_facts: full` WAS UNREACHABLE FROM EVERY PROFILE. It is carried by
   the TIER, `strict` says `digest`, and `extract` floors at strict — so the
   facts call has never once been shown the record whole, on any profile,
   since the matrix was written. `matrix.resolve` step 2 has always let a more
   specific layer override a tier-carried rule; the missing half was the
   profile's right to STATE it (`profiles.SETTABLE`), which is the same trap
   the six cost dials fell into on 2026-09-04 and `verify_batch` fell into
   this morning.

   MEASURED ON HIS RECORD, world 1, 48 chapters: the block goes 1,912 ->
   2,933 tokens (mean per chapter) against a configured num_ctx of 24,576,
   where the chapter itself is 1,768 and the worst is 2,978. So the whole
   record costs about a thousand tokens of a window that is nowhere near
   full. 35 of his 121 entities hold more than the digest's six facts, and
   133 of his 820 statements (16%) are cut mid-sentence at 120 characters.

2. THE CITATION CHECK OFFERED FIVE SENTENCES, hardcoded at both call sites.
   On max `citation_check: full` pays for a reading of EVERY claim — and then
   let `anchors.rank` decide which five the reading was allowed to choose
   between. The mechanics nominating is the design; the mechanics bounding
   what the model may rule on is the thing the design exists to stop.

3. `census_batch: 20` on the profile whose four other batch dials all say 1.
   Measured on his book, the census rules 210 candidates to 102 mechanically
   and leaves FOUR for the model, so one name per call is four calls.

HIS RULING ON THE FOURTH, recorded because it was asked and answered: 55 of
his 79 aliases are `scope != 'always'` and reach no prompt at all. He ruled
they stay out — `speakers.py` resolves who a bare nickname means from the
chapter's own attributions, and putting a situational name in the roster
risks the misattribution that pass exists to prevent.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

import wikimatica.db as db
import wikimatica.db_next as dn

_TMP = Path(tempfile.mkdtemp()) / "next.db"
db.DB_PATH = _TMP
dn.DB_PATH = _TMP
db.init()
dn.init()

from wikimatica import anchors, dials, extract, matrix, profiles  # noqa: E402

PROFILES = Path(__file__).resolve().parent.parent / "wikimatica" / "profiles"

con = dn.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1,1,1,'Beatrice guarded the gate. She had held it nine years.')")
con.execute("INSERT INTO entities (id, world_id, name, type, status) "
            "VALUES (1,1,'Beatrice','character','canon')")
# TEN facts, so the digest's six bites; and one over 120 characters, so its
# width bites too. Both are the shape of his own record, not invented ones.
LONG = ("Beatrice has held the gate for nine years without relief, through "
        "two sieges and one winter in which the garrison ate its horses, and "
        "she has never once asked to be replaced.")
assert len(LONG) > 120
for i in range(9):
    con.execute("INSERT INTO facts (id, entity_id, statement, status) "
                "VALUES (?,1,?,'canon')", (i + 1, f"Beatrice fact {i + 1}."))
con.execute("INSERT INTO facts (id, entity_id, statement, status) "
            "VALUES (10,1,?,'canon')", (LONG,))
con.commit()
anchors.build(con, "chapter", 1)


# ------------------------------------------- 1. THE DIAL IS REACHABLE AT LAST
# Stated as the LAYER that won, not just the value: `tier:strict` would mean
# the profile had been ignored again and the answer merely happened to match.
seen = {}
for key in ("max", "medium", "fast", "minimal"):
    profiles.choose(con, key, world_id=1)
    r = matrix.resolve(con, "extract", model="m", profile=key)
    seen[key] = (r.dials["known_facts"], r.won["known_facts"],
                 r.dials["citation_width"], r.dials["census_batch"])
assert seen["max"][0] == "full", seen["max"]
assert seen["max"][1] == "profile_file", (
    "the PROFILE must be what won it — a tier-carried answer is the bug")
for key in ("medium", "fast", "minimal"):
    assert seen[key][0] == "digest", (key, seen[key])
print("known_facts resolves to `full` on Everything and `digest` elsewhere, "
      "and the profile is what wins it OK")

assert seen["max"][2] == 10 and seen["medium"][2] == 5, seen
assert seen["max"][3] == 1, ("one name per call, as its four sibling batch "
                             "dials already say on this profile", seen["max"])
print("the citation check offers ten sentences on Everything and five "
      "elsewhere; the census asks about one name at a time OK")


# ------------------------------------------ 2. AND IT CHANGES WHAT IS IN VIEW
# The dial resolving is not the point; the model seeing more is.
def block(profile: str) -> str:
    res = matrix.resolve(con, "extract", model="m", profile=profile)
    return extract.build_prompt(con, "chapter", 1, 1, ("facts",), res=res)[0]


deep, thin = block("max"), block("medium")
assert deep.count("  - Beatrice: ") == 10, deep.count("  - Beatrice: ")
assert thin.count("  - Beatrice: ") == 6, thin.count("  - Beatrice: ")
assert LONG in deep, "the whole claim reaches the model at `full`"
assert LONG not in thin and LONG[:120] in thin, "and is cut at `digest`"
print("Everything is shown all ten claims whole; Balanced is shown six, cut "
      "at 120 characters OK")


# ------------------------------------------------- 3. THE WIDTH IS BOUNDED
# A dial read straight into a query length has to be safe against a stale
# profile naming nonsense.
assert extract._width(None) == 5
assert extract._width({"citation_width": 10}) == 10
assert extract._width({"citation_width": 900}) == 30, "bounded above"
assert extract._width({"citation_width": 0}) == 3, "and below"
assert extract._width({"citation_width": "lots"}) == 5, "and never raises"
print("the citation width is bounded and never raises OK")


# ------------------------------------- 4. DECLARED, DEFAULTED, STATED, SETTABLE
# The four halves a dial needs. Missing the fourth is what made `known_facts`
# unreachable for the life of the matrix, and it is invisible from the other
# three — `profiles._load_file` drops what it does not recognise in silence.
for name in ("known_facts", "citation_width"):
    assert name in dials.NAMES, name
    assert name in profiles.SETTABLE, (
        name, "a dial a profile cannot state is a dial no profile can set")
assert matrix.DEFAULTS["citation_width"] == 5
assert "known_facts" in matrix.TIER_TABLE["strict"], (
    "still tier-carried for anything that states nothing")

for f in sorted(PROFILES.glob("*.json")):
    d = json.loads(f.read_text(encoding="utf-8")).get("dials", {})
    if "citation_check" not in d:
        continue
    for name in ("known_facts", "citation_width"):
        assert name in d, (f.name, name, "every profile states every dial it "
                                         "may set")
    # HIS RULING WAS `max = 10`, and it is max that got it. Exacting and
    # Minimal Calls also set `citation_check: full` and are still at five —
    # width costs prompt tokens and no calls, so widening them is arguable and
    # HIS to rule, not a consistency this test should quietly enforce.
    assert d["citation_width"] == (10 if f.stem == "max" else 5), f.name
print("both dials are declared, defaulted, settable and stated by every "
      "profile OK")

con.close()
print("all max-informed tests passed")
