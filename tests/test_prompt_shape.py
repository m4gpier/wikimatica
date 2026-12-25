"""Prompt STRUCTURE: the faults that cost something here, as a standing test.

His ask, 2026-08-31: *"have a look for all this prompt structural issues while
you're at it"*. The audit found four, and every one of them had already cost a
run or a whole pass:

  1. THE PROMPT TAUGHT THE BUG. `extract.HEADER` rendered its shape as
     `{k: ["..."] for k in kinds}` - literally `{"facts": ["..."]}`, which says
     a fact is a STRING. The unconstrained retry duly returned bare strings and
     took his first overnight run down with `AttributeError: 'str' object has
     no attribute 'get'`. `_as_items` exists to survive that.
  2. SIX ASKS NEVER STATED A SHAPE AT ALL. They passed a schema, which is
     invisible under a grammar and ABSENT on the retry the ladder makes and on
     the three backends that cannot constrain decoding.
  3. TWO PASSES CONTRADICTED THEIR OWN PROMPT. `second_pass` and
     `sweep_entities` were handed the whole extraction prompt - "Report facts:
     ..." and all - and opened with "IGNORE THE INSTRUCTION ABOVE". A request,
     not a guarantee, made of the weakest thing in the pipeline.
  4. A PROMPT STATED A NUMBER THE CODE OVERRODE. The threads ask said "at most
     2" while `thread_cap` was a dial a profile raises to 6.

The fixes are structural rather than editorial: ONE shape, generated from the
schema, appended by `call.ask` at the very end of every prompt that carries
one; a body with no asks in it for the passes that bring their own; and the
cap read from the dial the door reads.
"""
import json
import re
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

from wikimatica import anchors, call, extract, matrix, threadcheck  # noqa: E402

WM = Path(__file__).resolve().parent.parent / "wikimatica"


# --------------------------------- 1. ONE SHAPE, AND IT COMES FROM THE SCHEMA
for name, schema in extract.SCHEMAS.items():
    shape = json.loads(call.shape_of(schema))
    assert list(shape) == list(schema["properties"]), (name, shape)
    body = shape[name][0]
    assert isinstance(body, dict), \
        f"{name}: the example must be an OBJECT - showing a list of strings is " \
        f"what taught the model to answer with bare strings"
    for field in schema["properties"][name]["items"]["required"]:
        assert field in body, (name, field)
print("the reply shape is rendered from the schema, and shows objects OK")

# Types survive the rendering, or the example teaches the wrong one.
_ex = json.loads(call.shape_of({
    "type": "object",
    "properties": {"answered": {"type": "boolean"},
                   "by": {"type": "array", "items": {"type": "integer"}},
                   "why": {"type": "string"}}}))
assert _ex == {"answered": False, "by": [0], "why": "..."}, _ex
print("booleans, integers and arrays each render as themselves OK")


# ----------------------------------- 2. EVERY SCHEMA'D PROMPT STATES ITS SHAPE
# At the END: the chapter text sits between the instructions and the reply, and
# a rule stated before ten thousand words of prose competes with them.
_p = call.with_shape("Do the thing.", extract.SCHEMAS["facts"])
assert _p.rstrip().endswith("}"), _p[-40:]
assert call.SHAPE_LINE in _p
# A prompt that already carries one is left alone - no second, disagreeing copy.
_own = "Do the thing.\n\n" + call.SHAPE_LINE + '\n{"x": 1}'
assert call.with_shape(_own, extract.SCHEMAS["facts"]) == _own
# And no schema means no shape line invented out of nothing.
assert call.with_shape("Just prose please.", None) == "Just prose please."
print("the shape is appended once, at the end, and never twice OK")


# --------------------------------- 3. NO PROMPT ARGUES WITH ITSELF
for path in sorted(WM.glob("*.py")):
    src = path.read_text(encoding="utf-8")
    assert "IGNORE THE INSTRUCTION" not in src, path.name
print("no prompt tells the model to ignore its own prompt OK")

# The passes get a body with no asks in it, which is why they no longer have to.
con = dn.connect()
matrix.seed_calls(con)
con.execute("INSERT INTO worlds (id, name) VALUES (1,'W')")
con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'S')")
con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'B')")
con.execute("INSERT INTO chapters (id, work_id, ordinal, text) VALUES "
            "(1,1,1,'Beatrice guarded the gate. She had held it nine years.')")
con.commit()
anchors.build(con, "chapter", 1)
res = matrix.resolve(con, "extract", model="m", profile="max")

full, _ = extract.build_prompt(con, "chapter", 1, 1, ("facts",), res=res)
bare, _ = extract.build_prompt(con, "chapter", 1, 1, ("facts",), res=res,
                               asks=False)
assert "Report facts:" in full and "Report facts:" not in bare
assert "--- CHAPTER ---" in bare, "the body itself must survive"
assert "Now report" not in bare
print("a body can be built WITHOUT its asks, for a pass that brings its own OK")

# THE ASK IS RESTATED AFTER THE TEXT on the ordinary call, because that is
# where a weak model looks last.
assert full.rindex("Now report") > full.rindex("--- CHAPTER ---"), \
    "the instruction must not be buried above the chapter"
print("and the ordinary call restates its ask after the chapter OK")


# ------------------------- 4. A PROMPT MAY NOT STATE A NUMBER THE CODE OVERRIDES
two, _ = extract.build_prompt(con, "chapter", 1, 1, ("threads",),
                              res=matrix.resolve(con, "extract", model="m",
                                                 run={"thread_cap": 2}))
six, _ = extract.build_prompt(con, "chapter", 1, 1, ("threads",),
                              res=matrix.resolve(con, "extract", model="m",
                                                 run={"thread_cap": 6}))
# THE FIGURE IS STILL THE DOOR'S, and it is no longer phrased as a
# target: 22 of his 42 scanned chapters produced EXACTLY the cap while
# the ask read "At most 6 from this chapter" (2026-09-04). The ceiling
# is stated, the goal is not.
# THE FIGURE IS THE CHAPTER'S LENGTH, capped by the profile (his ruling
# 2026-09-04). This fixture's chapter is short, so both resolve to one - and
# what matters is that the prompt states the number the DOOR will enforce,
# which is the fault this block was written for.
from wikimatica import intake as _intake  # noqa: E402

_want = _intake.thread_cap(con, 1, matrix.resolve(
    con, "extract", model="m", run={"thread_cap": 2}))
assert f"At most {_want} from this chapter" in two, two[-400:]
_want6 = _intake.thread_cap(con, 1, matrix.resolve(
    con, "extract", model="m", run={"thread_cap": 6}))
assert f"At most {_want6} from this chapter" in six, \
    "the ask said 'at most 2' while a coverage profile had raised the cap"
# THE CAP SUPPRESSES; THE PROMPT NO LONGER DOES IT TWICE (2026-09-04).
# "Most chapters plant NONE" beside a length-derived cap of one to four
# was two suppressions for one job, and against his own framing of the
# feature: *"a reader asking ANY questions they might have"*.
for shown in (two, six):
    assert "Most chapters plant NONE" not in shown
    assert "fewer where the chapter genuinely leaves less open" in shown, \
        "the ceiling still has to read as a limit rather than a target"
assert "at most 2" not in extract.ASKS["threads"].lower(), \
    "and the figure must not be written into the ask itself again"
print("the cap in the prompt is the cap the door enforces OK")

# The threads ask also warns off the shape that cannot be answered.
assert "ONE QUESTION EACH" in extract.ASKS["threads"]
# THE RULE, NOT THE WORDS TO JOIN WITH. It named `"and how"` and `"and what"`
# until 2026-09-04, when his ruling took every quoted phrase out of every ask
# - and `intake._compound` enforces the join mechanically anyway, so the
# prompt naming them bought nothing it did not already have.
assert "never two questions joined" in extract.ASKS["threads"]
assert "can never be answered" in extract.ASKS["threads"]
print("and it tells the model why a two-part question is unanswerable OK")


# --------------------------------- the payoff prompt asks something answerable
assert "by" in threadcheck.PAYOFF_SCHEMA["properties"]
assert threadcheck.PAYOFF_SCHEMA["properties"]["by"]["type"] == "array", \
    "demanding the ONE sentence that settles it makes a two-part thread " \
    "unanswerable by construction"
# THE READER FRAMING, 2026-09-04. "IN SUBSTANCE" was the old bar; the ask
# now puts the model in the reader's chair, which is what his own
# description of the feature asks for.
assert "READER who asked it" in threadcheck.PAYOFF_PROMPT
assert "answered by the story SHOWING" in threadcheck.PAYOFF_PROMPT
print("the payoff question can be answered by more than one line OK")

# ------------------------------------------- THE SHARED PREFIX (plan 5.1.2)
# The six calls of one chapter share everything up to and including the
# chapter text, so a backend holding a KV cache re-evaluates only what changes
# after it. Anything specific to ONE kind sitting ABOVE the chapter moves the
# divergence point to the top and throws the whole prompt away five times a
# chapter — 4 to 8 seconds each on his 14B, sixteen to thirty-two minutes over
# forty-eight chapters.
#
# This asserts the PROPERTY rather than a list of blocks, so a per-kind block
# added later cannot quietly break it.
_built = {}
for _kinds in (["entities"], ["facts"], ["events"], ["threads"],
               ["relationships"], ["aliases"]):
    _built[_kinds[0]] = extract.build_prompt(con, "chapter", 1, 1, _kinds, res=res)[0]
_marker = chr(10) + "--- CHAPTER ---" + chr(10)
_prefixes = {k: v.split(_marker)[0] for k, v in _built.items()}
_first = next(iter(_prefixes.values()))
for _k, _pre in _prefixes.items():
    assert _pre == _first, (
        f"the {_k} call diverges from the shared prefix BEFORE the chapter; "
        "a per-kind block belongs in `after`, below it")
for _k, _whole in _built.items():
    assert _marker in _whole, _k
print("every kind's call shares one prefix up to the chapter text, so the "
      "KV cache holds across a chapter OK")

# And the per-kind material really is still there, below it — moving a block
# out of the prompt entirely would also make the check above pass.
_facts = extract.build_prompt(con, "chapter", 1, 1, ["facts"], res=res)[0]
_threads = extract.build_prompt(con, "chapter", 1, 1, ["threads"], res=res)[0]
# The ask itself is the largest per-kind block, and it is what would otherwise
# keep the prefix broken however much else moved.
assert "Report facts:" in _facts.split(_marker)[1],     "the facts ask moved below the chapter, not out of the prompt"
assert "Report threads:" in _threads.split(_marker)[1]
# Nothing per-kind may sit ABOVE it either — the prefix check proves that for
# the blocks this fixture happens to produce, and this states the rule for the
# two largest by name so a reader knows which side they belong on.
for _phrase in ("Report facts:", "Already on record about these entities"):
    assert _phrase not in _facts.split(_marker)[0], _phrase
for _phrase in ("Report threads:", "Plot threads already open"):
    assert _phrase not in _threads.split(_marker)[0], _phrase
# And the lead-in still introduces them, after the text.
assert _facts.rindex("Now report") > _facts.rindex("--- CHAPTER ---")
print("and the per-kind blocks are below the chapter rather than gone OK")

# ---------------- NO ASK SHOWS A WEAK MODEL A SENTENCE IT CAN HAND BACK
# HIS STANDING RULE, 2026-09-04: *"Let's no give any examples going forward
# for weaker models, and just make it so the answers they give are
# mechanically cleaned."*
#
# MEASURED, and it is why. Four times an example in a prompt came back as an
# answer, the last two on his own record after run 8:
#
#   ASKS["facts"]    "The Church forbids its priests from carrying steel."
#                    -> fact 394, no chapter, in NONE of his 95 chapters,
#                       and fact 704 in chapter 39 written to deny it
#   ASKS["threads"]  "Who left the sealed letter?"
#                    -> recorded as a thread of chapter 1
#
# The linter's messages and the article prompt had already been stripped for
# the same reason; each time the NEXT prompt written kept an example. So this
# checks every ask rather than the one that just bit.
#
# THREE WORDS IS THE LINE. A quoted enum value and a quoted single term carry
# the vocabulary and cannot be mistaken for an answer; a quoted phrase of
# three words or more is a sentence, and a sentence is an answer.
_copyable = {}
for _k, _ask in extract.ASKS.items():
    _long = [q for q in re.findall(r'"[^"]{6,120}"', _ask)
             if len(q.strip('"').split()) >= 3]
    if _long:
        _copyable[_k] = _long
assert not _copyable, (
    "a sentence quoted in an ask is a sentence the model reports back: "
    + str(_copyable))

# AND NOTHING OF HIS BOOK IS IN ANY OF THEM.
for _k, _ask in extract.ASKS.items():
    for _name in ("Timothy", "Starton", "Oldsman", "Utarou", "Henrek",
                  "Julia", "Avoisan", "Pinklia"):
        assert _name not in _ask, f"{_k} names his own book: {_name}"

# THE OTHER HALF OF HIS RULE: the shape is CORRECTED rather than requested.
# A label, a bullet, a number and wrapping quotes come off at every door.
from wikimatica import intake as _intake  # noqa: E402

assert _intake.tidy("Fact: Timothy is a peasant.") == "Timothy is a peasant."
assert _intake.tidy('"Who left the letter?"') == "Who left the letter?"
assert _intake.tidy("1. Thread: Where did she go?") == "Where did she go?"
# IT NEVER CHANGES WHAT WAS SAID, and never empties a value.
assert _intake.tidy("Utarou is a knight.") == "Utarou is a knight."
assert _intake.tidy(_intake.tidy('Fact: "X happened."')) == "X happened."
assert _intake.tidy("") == "" and _intake.tidy(None) == ""
_door = (Path(__file__).resolve().parent.parent / "wikimatica"
         / "intake.py").read_text(encoding="utf-8")
assert _door.count("= tidy(item.get(") >= 5, (
    "every door tidies its text, or the ask has to teach the shape again")
print(f"none of the {len(extract.ASKS)} asks shows a sentence to copy, and "
      "every door cleans the answer instead OK")

print("all prompt-structure tests passed")
