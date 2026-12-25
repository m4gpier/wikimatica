"""Reading a chapter: the one step that touches manuscript text.

Python assembles the smallest context that permits the judgement, asks for one
job at a time (or several, if the tier allows), and hands whatever comes back to
`intake` - which decides what actually enters the record. This module never
writes to the record itself.

THE SENTENCES ARE NUMBERED BEFORE THE MODEL SEES THEM, and citing one is a
small integer. That is the smallest possible ask: no counting characters, no
repeating a quotation that can drift into paraphrase, and Python owns the exact
span because Python made the numbering.

GRANULARITY splits the work. `extract` has five output kinds; a tier of strict
asks for ONE per call, freeform asks for all five at once. Entities always come
first regardless, because facts refer to them by name and those names have to
resolve to rows before anything can be filed.
"""
import json
import re
import sqlite3
import time

from . import anchors, call, candidates, db_next, instrument, intake, matrix, ties
from . import runlog

# In dependency order. Entities first, always: everything after refers to them.
KINDS = ("entities", "facts", "events", "relationships", "threads", "aliases")

SCHEMAS = {
    "entities": {
        "type": "object",
        "properties": {"entities": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "type": {"type": "string"},
                           "sentence": {"type": "integer"}},
            "required": ["name", "sentence"]}}},
        "required": ["entities"]},
    "facts": {
        "type": "object",
        "properties": {"facts": {"type": "array", "items": {
            "type": "object",
            "properties": {"entity": {"type": "string"},
                           "statement": {"type": "string"},
                           "sentence": {"type": "integer"},
                           "stated": {"type": "boolean"},
                           # WHOSE WORD IT IS (plan 6.1). NEVER `required`: a
                           # constrained decoder offered a required field
                           # invents a value for every row, which is what
                           # `in_world_date` taught - it put a date on 254
                           # events that had none.
                           "said_by": {"type": "string"}},
            "required": ["entity", "statement", "sentence"]}}},
        "required": ["facts"]},
    "events": {
        "type": "object",
        "properties": {"events": {"type": "array", "items": {
            "type": "object",
            "properties": {"description": {"type": "string"},
                           "sentence": {"type": "integer"}},
            "required": ["description", "sentence"]}}},
        "required": ["events"]},
    "relationships": {
        "type": "object",
        "properties": {"relationships": {"type": "array", "items": {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"},
                           "type": {"type": "string",
                                    "enum": list(ties.TYPES)},
                           "note": {"type": "string"},
                           "sentence": {"type": "integer"}},
            "required": ["a", "b", "type", "sentence"]}}},
        "required": ["relationships"]},
    "threads": {
        "type": "object",
        "properties": {"threads": {"type": "array", "items": {
            "type": "object",
            "properties": {"description": {"type": "string"},
                           "sentence": {"type": "integer"}},
            "required": ["description", "sentence"]}}},
        "required": ["threads"]},
    # ALIASES CAME BACK, 2026-08-31. v0.3.0 asked the model for these - as
    # `new_aliases` on each known entity, and `situational` ones beside them -
    # and the rebuild dropped the ask entirely. Over 48 chapters that left
    # ELEVEN aliases, every one from mechanical name-containment and not one
    # situational, in a book full of nicknames and renames. It is why
    # "Rhinosurgery" and "Rhinoplasty" are one dragon under two names with
    # nothing joining them.
    "aliases": {
        "type": "object",
        "properties": {"aliases": {"type": "array", "items": {
            "type": "object",
            "properties": {"entity": {"type": "string"},
                           "alias": {"type": "string"},
                           "scope": {"type": "string",
                                     "enum": ["always", "situational"]},
                           "sentence": {"type": "integer"}},
            "required": ["entity", "alias"]}}},
        "required": ["aliases"]},
}

NL = chr(10)

# Appended when a reply came back empty, before asking again.
AGAIN = (NL * 2 + "Your previous reply was empty. This chapter does "
         "contain material: read it and report what is there.")

ASKS = {
    "entities": ("people, places, factions, concepts and items that APPEAR "
                 "here. A NAME, not a role and not a label: "
                 # NAMED IN THE ABSTRACT, for the reason `facts` below now
                 # is: both examples here were his - a character of his book
                 # and a term of his world - and a model shown its own
                 # author's names hands them straight back.
                 "the name a person is called is an entity and the rank in "
                 "front of it is not; a word the text uses for a CATEGORY "
                 "of thing is not a thing. If it only ever appears "
                 "attached to something else - a rank before a name, a "
                 "word before a number - it is not an entity"),
    "facts": ("what stays TRUE about those entities after this chapter ends "
              "- what someone or something IS, where they come from, what "
              "they can do, how the world works. ONE SENTENCE EACH, one "
              # NO WORKED EXAMPLE. One of the four this ask carried - "The
              # Church forbids its priests from carrying steel" - is on his
              # record as fact 394, with no chapter, and appears in NONE of
              # his ninety-five. A later call then wrote fact 704 denying it.
              # Fourth time a prompt's example came back as an answer.
              "claim per sentence, naming the thing it is about. "
              # THE EXAMPLES CARRY THE RULE. One example, and it was a man,
              # so a weak model reads the whole ask as being about people -
              # and places, factions, items and the rules of the world are
              # where a wiki is actually thin. Three more, one per kind that
              # was going unserved.
              "A PLACE, A GROUP, AN OBJECT OR A RULE OF THE WORLD EARNS "
              "FACTS ON THE SAME TERMS AS A PERSON: where a place lies and "
              "what it is like, what a group believes or forbids, what an "
              "object does, what a rule of this world permits or costs. "
              "Report as MANY separate facts as the chapter supports "
              "rather than one long one. Never quote the prose, never "
              "include dialogue or a speech tag, and never write what "
              "merely happens - that is an event. When a character "
              "states a general truth about the world, record the TRUTH "
              "itself, not that they said it"),
    "events": ("what HAPPENS at a moment in this chapter, in the order it "
               "happens. If it is still true after the scene moves on, it "
               "is a fact, not an event"),
    # THE VOCABULARY IS RENDERED FROM THE TABLE, never restated here. It said
    # seven types while the door accepted seven; it now says sixteen because
    # the door accepts sixteen, and the two cannot drift - which is the fault
    # the threads cap had, where the prompt named a number the dial overrode.
    "relationships": ("how two named entities stand to each other. `a` and "
                      "`b` must both be names from the roster or from the "
                      "entities you just reported. `type` is exactly one of "
                      "these, and the arrow matters where one is shown:" + NL
                      + ties.for_prompt() + NL
                      + "Put the specific wording in `note`. If none of "
                        "these is right, use `other` and say what it is - a "
                        "wrong type is worse than an honest `other`"),
    # THE CAP IS NOT WRITTEN IN HERE ANY MORE. It said "at most 2" while
    # `thread_cap` was a dial the profile could raise to 6, so on Everything
    # the prompt asked for one number and the door enforced another - the
    # model was being told something untrue about the run it was in.
    # `build_prompt` appends the resolved figure.
    # THE SHAPE RULE IS NEW, 2026-09-04, and it is the same rule the door
    # enforces. Six stems produced 173 of his 204 open threads on the first
    # complete run - significance, reason, nature, extent, impact,
    # implications - and not one of them can ever be closed, because the
    # story states outcomes and leaves interpretation to the reader.
    # NO WORKED EXAMPLE. It read `"Who left the sealed letter?" is a thread`
    # and his run produced "What is the sealed letter?" as a thread of his
    # book - the third time an example in the answer's own shape has been
    # copied into the answer. The rule is stated instead, in the abstract.
    #
    # AND IT ASKS AFTER, NOT DURING (his ruling, 2026-09-04). "Questions the
    # chapter RAISES" invites a reader's running commentary - every unnamed
    # thing, every half-seen motive. "What is still open now you have read
    # it, and know what it established" is a different question and a much
    # smaller one.
    "threads": ("the biggest questions still open AFTER reading this whole "
                "chapter - not the ones you had while reading it. You have "
                "been shown what this chapter established above; a question "
                "those facts and events already answer is not a thread, and "
                "neither is anything the chapter itself settles before it "
                "ends. ONE QUESTION EACH, short enough to say in a breath, "
                "and never two questions joined together - a "
                "question in two parts can never be answered, because "
                "answering half of it leaves the other half open. Every "
                "question must name who or what it is about; never open one "
                "with \"it\" or \"they\". ASK ONLY FOR SOMETHING THE STORY "
                "CAN LATER STATE - an outcome, an identity, a place, a "
                "choice, a fate. Never ask what something MEANS: a question "
                "about the significance, reason, nature, extent, impact or "
                "implications of anything is a reader's question and will be "
                "refused, because the book never answers it. Only questions "
                "central to the plot"),
    "aliases": ("OTHER NAMES this chapter uses for entities already on the "
                "roster - a nickname, a title, a shortening, a rename, a "
                "misspelling the text itself makes. `entity` must be the "
                "roster name; `alias` is the other form. `scope` is "
                "\"always\" for a name that always means this entity, and "
                "\"situational\" for one that only means them in "
                "context, such as a family word or a rank. Report "
                "nothing if the "
                "chapter uses only the names already on the roster"),
}

# THE SHAPE IS NO LONGER STATED HERE, and this one was actively harmful.
# It rendered `{k: ["..."] for k in kinds}` - literally `{"facts": ["..."]}` -
# which says a fact is a STRING. The unconstrained retry then returned bare
# strings and took his first overnight run down with
# `AttributeError: 'str' object has no attribute 'get'`; `_as_items` exists to
# survive exactly that. The prompt was teaching the bug.
#
# `call.ask` now appends ONE shape, rendered from the real schema, at the very
# end of every prompt that carries one. Two hand-written shapes cannot
# disagree with each other if there are not two of them.
HEADER = """You are reading one chapter of a manuscript.

Every sentence is numbered. When you report something, cite the number of the
ONE sentence that says it. Do not quote the text; give the number.
A claim you cannot point at a sentence for should not be reported at all.
"""


def numbered(con: sqlite3.Connection, source_kind: str, source_id: int,
             only: set | None = None) -> str:
    """The source with its sentences numbered, exactly as they are stored.

    Read back from the offsets rather than re-split, so what the model is shown
    and what a citation resolves to can never disagree.

    `only` is a set of sentence idxs - the changed part of a revised chapter.
    THE NUMBERS ARE THE REAL ONES either way: a citation the model gives back
    resolves against the whole chapter, so an excerpt costs coverage and never
    correctness. Omitted stretches are marked, so the model knows it is being
    shown a chapter with holes in it rather than a very short chapter.
    """
    text = anchors.source_text(con, source_kind, source_id)
    rows = con.execute(
        "SELECT id, idx, start_char, end_char FROM sentences WHERE "
        "source_kind=? AND source_id=? AND idx > 0 ORDER BY idx",
        (source_kind, source_id)).fetchall()
    lines, prev = [], None
    for r in rows:
        if only is not None and r["idx"] not in only:
            continue
        if prev is not None and r["idx"] > prev + 1:
            lines.append("[...]")
        lines.append(f"[{r['idx']}] {text[r['start_char']:r['end_char']]}")
        prev = r["idx"]
    return "\n".join(lines)


def roster(con: sqlite3.Connection, world_id: int, text: str) -> list[dict]:
    """Entities whose names actually appear in this text, and nothing else.

    Mechanical: Python pre-scans for known names and aliases, so the model is
    shown a short list of who is plausibly present rather than the whole cast.
    Nothing here costs a call.
    """
    out = []
    for e in con.execute(
            "SELECT id, name, type, summary FROM entities WHERE world_id=?",
            (world_id,)).fetchall():
        names = [e["name"]] + [a["alias"] for a in con.execute(
            "SELECT alias FROM aliases WHERE entity_id=? AND scope='always'",
            (e["id"],)).fetchall()]
        # Word-boundary matched, so "Ann" is not present in "planning" -
        # the same discipline `mentions` uses, and the reason a roster can be
        # trusted to be SHORT rather than merely plausible.
        if any(re.search(rf"\b{re.escape(n)}\b", text)
               for n in names if n and len(n.strip()) >= 2):
            out.append({"id": e["id"], "name": e["name"], "type": e["type"],
                        "summary": (e["summary"] or "").strip(),
                        # Aliases and summary are what let the model MATCH a
                        # known entity instead of inventing a near-duplicate.
                        # Handing it bare names produced "Monster Girls" and
                        # "Monster Girls (concept)" as two entities.
                        "aliases": [n for n in names[1:] if n]})
    return out


# Kinds that always get a call to themselves, whatever the packing says.
#
# `entities` because everything after them refers to entities BY NAME, and
# those names must resolve to rows before anything can be filed against them.
#
# `facts` because they LOSE. Asked for in the same reply as events, the model
# fills events and leaves facts empty - four runs, every time. The worst was
# 48 events and 3 facts across five chapters, with three of those chapters
# giving the call a full half minute, returning a dozen events each, and no
# facts at all. That is not flakiness, it is what the model does when the two
# compete for one reply. The one kind that has NEVER come back empty is the
# one that was already alone.
SOLO = ("entities", "facts")


# Where each kind keeps the words a person would recognise it by.
CLAIM_FIELD = {"facts": "statement", "events": "description",
               "relationships": "note", "threads": "description"}


def _refusals(say, kind: str, out) -> None:
    """Say what was turned away, and why, one line each.

    HIS RULING: maximum logging. A count was never enough - "refused 9" with
    no account of what or why sent me to the database three times in one
    session, and once to a conclusion that was wrong. The reason and the words
    are both already in hand at this point; not saying them was the only thing
    missing.
    """
    for item, why in getattr(out, "refused", []):
        text = ""
        if isinstance(item, dict):
            text = str(item.get(CLAIM_FIELD.get(kind, "statement"))
                       or item.get("statement") or item.get("description")
                       or item.get("note") or "")
        text = " ".join(text.split())
        say(f"    refused ({why})"
            + (f": {text[:120]}" if text else ""))
    if getattr(out, "collided", None):
        say(f"    {len(out.collided)} collided with something already on "
            "the record")
    if getattr(out, "capped", 0):
        say(f"    {out.capped} over the cap for this kind")


def _trace(usage) -> str:
    """The numbers that tell a real answer from an empty one, and the file
    holding the exact prompt and reply.

    An all-empty reply and a full one look identical in a run log until you
    see the OUTPUT TOKENS: roughly ten against several hundred. `call_logs/`
    has held the prompt and the response all along, with nothing to say which
    file belongs to which chapter and kind - so the one number that settles it
    was a directory listing away.
    """
    if not isinstance(usage, dict):
        return ""
    bits = []
    if usage.get("input_tokens") is not None:
        bits.append(f"{usage['input_tokens']:,} in")
    if usage.get("output_tokens") is not None:
        bits.append(f"{usage['output_tokens']:,} out")
    if usage.get("log_name"):
        bits.append(str(usage["log_name"]))
    return ("  [" + " · ".join(bits) + "]") if bits else ""


def _snippet(usage, limit: int = 160) -> str:
    """What the model actually said, when what it said was nothing useful."""
    if not isinstance(usage, dict):
        return "(no reply recorded)"
    text = " ".join(str(usage.get("text") or "").split())
    return (text[:limit] + "…") if len(text) > limit else (text or "(empty)")


def _pack(kinds, granularity: int, solo=SOLO) -> list[tuple]:
    """Group the output kinds into calls, honouring the packing number.

    Each `solo` kind gets its own call, in KINDS order, before the rest are
    packed together up to `granularity` per call.
    """
    alone = [k for k in kinds if k in solo]
    rest = [k for k in kinds if k not in solo]
    groups = [(k,) for k in alone]
    n = max(1, int(granularity))
    for i in range(0, len(rest), n):
        groups.append(tuple(rest[i:i + n]))

    # EVENTS BEFORE FACTS, when events get a call of their own (granularity 1,
    # which is what Everything runs). His ruling of 2026-08-31: the facts call
    # should be shown this chapter's events, because telling a standing truth
    # from a thing that merely happened is the distinction it most often gets
    # wrong - and it cannot be shown them if it is asked first.
    #
    # ONLY WHEN THE MOVE IS FREE. At granularity 4 events ride in a packed
    # group with relationships and threads; splitting them out to put them
    # first would buy the context at the price of another call per chapter on
    # every profile, which is a cost he has not asked for. There, the facts
    # call sees whatever events the record already holds for the chapter.
    if ("events",) in groups and ("facts",) in groups:
        groups.remove(("events",))
        groups.insert(groups.index(("facts",)), ("events",))
    return groups


# A statement's opening pronoun, and what it needs to become. A split piece
# is read on its own, far from the sentence it was joined to, so "She has
# cat-like eyes" has to say WHO.
_LEADING = {"he": "", "she": "", "it": "", "they": "",
            "his": "'s", "her": "'s", "its": "'s", "their": "'s"}

# How many claims one proposed fact may become. A 16,015-character answer
# split into 77, and a model that writes an essay is not owed 77 rows on the
# record - but the first dozen are usually the substance.
# HIS RULING, 2026-08-31: raised from 12. This is the only limit on how many
# facts a chapter can yield - one long answer becomes at most this many claims
# - and on a coverage profile a cap that low silently threw away the tail of
# every paragraph the model wrote well.
SPLIT_CAP = 32

# How many EXISTING concepts one chapter may re-check the type of, beside the
# names it created. The shortlist is already mechanical - filed `concept`,
# named here, and with a cue in this chapter's text - so this is a bound on
# prompt size rather than on cost: they all ride in the one type call.
RETYPE_CAP = 12

# How many times to resample an empty answer. Each failed try is ~14
# output tokens and about three seconds; the chapter is what is lost by
# stopping early.
EMPTY_RETRIES = 3


# How much of a name's use may be lowercase before it is a COMMON NOUN
# rather than a name. Measured over five real chapters: the junk sat at 0.30
# to 0.66 (`Skill` 37 lowercase against 19 capitalised), while the worst real
# entity was `Hope` at 0.02 - one "hope" the noun against forty-four the
# character. Nothing lands between 0.14 and 0.30, so the threshold is not on
# a knife edge.
COMMON_NOUN_RATIO = 0.25

# ...AND AT LEAST THIS MANY LOWERCASE USES. The ratio alone condemned
# "Mountain Keep", a real fortress: three capitalised uses against ONE
# lowercase, which is the author writing "the mountain keep" once. The COUNT
# is the far cleaner separator on real prose - the junk was used lowercase
# 5 to 37 times, and every genuine name exactly once:
#
#   Skill 37   Cat 8   Legacy 6   Legacy Skill 5      <- common nouns
#   Mountain Keep 1   Blessed Being 1   Hope 1        <- names
#
# Both tests must agree, so a name has to be BOTH mostly-lowercase and
# lowercase repeatedly before it is turned away.
COMMON_NOUN_MIN = 3


ENTITY_CHECK_SCHEMA = {
    "type": "object",
    "properties": {"keep": {"type": "array", "items": {"type": "string"}},
                   "drop": {"type": "array", "items": {"type": "string"}},
                   # HOW SURE, per name, OPTIONAL - exactly as
                   # `judge_citation` asks. Never required: a constrained
                   # decoder offered a required field invents a value.
                   "sure": {"type": "object"}},
    "required": ["keep", "drop"],
}

# The one line every judgement ask carries for it, stated once so the four
# prompts cannot drift on the wording.
SURE_LINE = ("You may also add `sure`: an object mapping each answer to how "
             "certain you are of it, from 0 to 1. Leave it out if unsure "
             "how.")


def _self_reports(con, parsed, names, *, run_id, call_kind,
                  task="entity-check") -> None:
    """Store the model's own stated certainty, where it offered one.

    RECORDED, NEVER SCORED (2026-09-04, his ruling on data collection - the
    same word `model_self_report` carries in the schema): phase 11 wants the
    distribution before anything weighs it. `sure` is OPTIONAL everywhere it
    appears; a model that answers without it is not failing. Keys are
    matched case-insensitively against what was ASKED - anything else is the
    model wandering and is dropped, the discipline every checked answer has.
    """
    got = parsed.get("sure") if isinstance(parsed, dict) else None
    if not isinstance(got, dict):
        return
    asked = {str(n).strip().lower(): str(n) for n in names}
    wrote = False
    for k, v in got.items():
        name = asked.get(str(k).strip().lower())
        if name is None:
            continue
        try:
            value = max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            continue
        instrument.log(con, "self_report", run_id=run_id, task=task,
                       detail=f"{call_kind}: {name}", value=value)
        wrote = True
    if wrote:
        # Committed here, not left to the caller: an open write transaction
        # held across the next model call is the `new_entity` tombstone
        # hazard again.
        con.commit()


def _self_report_one(con, parsed, *, run_id, call_kind, label,
                     task="thread-check") -> None:
    """The scalar half of `_self_reports`, for a judgement whose reply is one
    object rather than a list - same rules: optional, clamped, recorded and
    never scored."""
    try:
        value = float((parsed or {}).get("sure"))
    except (TypeError, ValueError):
        return
    instrument.log(con, "self_report", run_id=run_id, task=task,
                   detail=f"{call_kind}: {label[:100]}",
                   value=max(0.0, min(1.0, value)))
    con.commit()

ENTITY_CHECK_HEAD = """Some names were pulled out of this chapter that may not
be things this world would give their own article to.

For each one, answer keep or drop.

KEEP a kind of being, a place, a group, a named skill, an item, or a concept
the story states rules about - anything this world treats as a thing.
DROP a common word used in passing, a title already covered by a character, or
a way of referring to someone already named.

Each entry gives the name, why a mechanical scan doubted it, and the lines the
chapter uses it in. The notes are evidence, not answers.

Answer only with names from this list.
"""


FACTS_SCHEMA_ONLY = {
    "type": "object",
    "properties": {"facts": {"type": "array", "items": {
        "type": "object",
        "properties": {"entity": {"type": "string"},
                       "statement": {"type": "string"},
                       "sentence": {"type": "integer"}},
        "required": ["statement"]}}},
    "required": ["facts"],
}

# How many entities one chapter may buy a sweep question for. A bound, not a
# budget: a chapter naming forty people has a different problem.
SWEEP_CAP = 12

SECOND_PASS_HEAD = """This is a SECOND look at a chapter that has already
been read once.

You already pulled these facts out of it:

{have}

Read the chapter again and report ONLY what those miss. The things most often
missed, in order:

  - NAMES OF THINGS said once in passing: the world, a country, a city, a
    village, an organisation, a species, a title. If the text names it, it
    matters.
  - RULES about how this world works, stated in dialogue - how something is
    inherited, what a skill can do, what is forbidden. These are usually said
    once, briefly, by someone explaining to someone else.
  - FACTS ABOUT PEOPLE WHO ARE NOT THE MAIN CHARACTER. A guard captain, a
    merchant, a servant - their rank, their job, their family, what they own.
  - LIMITS AND EXCEPTIONS: what something cannot do, what it does not protect
    against, what is missing.

Do not repeat anything in the list above, even reworded. If the chapter has
nothing else worth recording, report an empty list.
"""

# WHAT TO ASK ABOUT, BY WHAT IT IS. The sweep used to ask one question -
# "their job, rank, family, possessions, abilities, where they are from, what
# they did" - and every noun in it belongs to a PERSON. Asked that about a
# cave, a weak model has nothing to answer with and returns an empty list, or
# invents a job for it. `Wyvern cave` carried 43 mentions and zero facts and
# is the case this pass exists for, so the ask has to fit it.
#
# The candidates were never filtered by type; only the wording was wrong.
SWEEP_ASKS = {
    "character": ("their job, rank, family, allegiances, possessions, "
                  "abilities, where they are from, what they did"),
    "location": ("where it is, what is in it, who holds or lives there, what "
                 "happens there, what it is part of, what it is like"),
    "faction": ("who leads it, who belongs to it, what it wants, who it "
                "opposes, where it operates, what it controls"),
    "item": ("what it does, who holds it, where it came from, what it is "
             "made of, what it is worth, what it cannot do"),
    "concept": ("how it works, what its rules are, who or what it applies "
                "to, what it costs, what its limits and exceptions are"),
    "species": ("what these creatures are like, where they live, what they "
                "can do, how they behave, who they serve or fight, what is "
                "known about them as a kind"),
}
SWEEP_FALLBACK = ("what it is, what it does, who or what it belongs to, "
                  "where it comes from, what its limits are")

SWEEP_HEAD = """One question about this chapter, and only this one.

This chapter mentions {name}, and nothing was recorded about {name} from it.

Report what THIS CHAPTER states about {name} - {ask}. Only what the text
says; if it says nothing durable about {name}, report an empty list.{note}
"""

# Only where the record does not KNOW what the thing is. Told a location's own
# question, a model needs no reminder that a cave is not a person; told the
# generic one, it does.
SWEEP_NOTE = ("""

{name} does not have to be a person. A place, a group, an object, a skill or a
rule of this world earns facts on exactly the same terms.""")


def second_pass(con, chapter_id: int, *, kept: list, prompt_body: str,
                model, provider, res, run_id=None, say=None) -> list:
    """A second look at the same chapter, shown what the first one found.

    HIS ASK, 2026-08-31: a profile that *"sacrifices time and free form to
    make sure the most information is included as possible."* Time is what
    this spends - one more call per chapter - and it buys the class of fact a
    single pass reliably drops.

    MEASURED ON HIS FIRST FIVE CHAPTERS. Chapter 1 kept four facts and lost
    the legacy-skill system, that skills branch, that a normal person has an
    XP bar, that Blessed Being is what people like Utarou are called, that
    Starton is a farming village, that this world has Elves, and that
    immortality does not stop hunger. Chapter 2 kept five and lost THE NAME OF
    THE WORLD - "the nightmare world of Nugenesis" - and that Gareth is
    Captain of the Guard, which the text says outright.

    The pattern is not that the model is careless. It is that chapters 4 and 5
    EXPLAIN their systems at length and scored twelve and fifteen facts, while
    1 and 2 deliver theirs in three lines of dialogue between jokes. A second
    read that already knows what was found asks a much easier question than
    the first read did.
    """
    if not kept:
        listing = "  (nothing)"
    else:
        listing = NL.join(f"  - {c}" for c in kept[:60])
    # THE ASK GOES LAST, AFTER THE CHAPTER. `build_prompt` ends with the
    # chapter text, so prepending put this instruction in front of the
    # standard "Report facts:" one - and the model answered the standard one,
    # which it had already answered, and returned nothing. Measured on his
    # first overnight run: the second pass proposed 0 on chapter 2, and the
    # entity sweep proposed 0 across seven names and forty-seven seconds.
    prompt = prompt_body + NL + NL + SECOND_PASS_HEAD.format(have=listing)
    try:
        parsed, _, _ = call.ask(con, "extract", prompt, schema=FACTS_SCHEMA_ONLY,
                                model=model, provider=provider, run_id=run_id,
                                res=res, chapter_id=chapter_id,
                                call_kind="second-pass")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    second pass unavailable ({type(e).__name__})",
                runlog.PROBLEM)
        return []
    out = [it for it in (parsed.get("facts") or []) if isinstance(it, dict)]
    for it in out:
        # WHICH PASS PROPOSED IT, carried on the item so the door can stamp
        # the row - one take_facts call mixes the passes together.
        it["via"] = "second-pass"
    if say:
        say(f"    second pass over the chapter: {len(out)} more proposed")
    return out


SWEEP_BATCH_HEAD = (
    "Now report, from the chapter above, the durable facts it states about "
    "EACH of the names below - what stays true after the chapter ends. One "
    "list; every fact names in `entity` the name it is about, exactly as "
    "written here. A name the chapter says nothing durable about gets no "
    "facts. The names, and what to look for:")


def sweep_entities(con, world_id: int, chapter_id: int, *, names: list,
                   prompt_body: str, model, provider, res, run_id=None,
                   say=None) -> list:
    """One small question per entity the chapter names and said nothing about.

    THE CLEAREST MISS ON HIS RUN, and the easiest to name: Gareth is called
    "Captain of the Guard" in plain text and finished the run with ZERO facts.
    So did Clive, Lucian, Richerson and King Oldsman. The main pass writes
    about whoever the chapter is ABOUT; everyone else it merely mentions.

    Mechanical candidates, one small question each, the same door afterwards -
    his standing shape. A name nobody is missing facts for never costs a call.
    """
    out = []
    cap = SWEEP_CAP
    try:
        cap = int(res.get("sweep_cap", SWEEP_CAP))
    except (TypeError, ValueError):
        pass
    if cap <= 0:
        cap = len(names)          # 0 means "no bound" - a coverage profile
    labels = dict(custom_types(con, world_id))

    def _ask_for(name: str) -> tuple:
        kind = (con.execute(
            "SELECT type FROM entities WHERE world_id=? AND name=? "
            "COLLATE NOCASE", (world_id, name)).fetchone()
            or {"type": ""})["type"]
        if kind in SWEEP_ASKS:
            return SWEEP_ASKS[kind], ""
        if kind in labels:
            # A KIND THIS WORLD INVENTED. Nothing here knows what a `skill`
            # is, so the question says the word and asks the general
            # questions - which beats asking a skill about its family.
            return ("what it is, what it does, who or what has it, where it "
                    "comes from, what it costs, and what it cannot do "
                    f"(this world files it under: {labels[kind]})"), ""
        return SWEEP_FALLBACK, SWEEP_NOTE.format(name=name)

    # BATCHING IS A DIAL (`sweep_batch`; 0 means every name in one call).
    # The same question for each name, every fact filed under the name it is
    # about, and a fact filed under a name that was not asked about is the
    # model wandering - dropped, as it always was.
    try:
        batch = int(res.get("sweep_batch", 1))
    except (TypeError, ValueError):
        batch = 1
    todo = names[:cap]
    if batch <= 0:
        batch = len(todo) or 1
    if batch <= 1:
        groups = [[n] for n in todo]
    else:
        groups = [todo[i:i + batch] for i in range(0, len(todo), batch)]
    for bunch in groups:
        if len(bunch) == 1:
            name = bunch[0]
            ask, note = _ask_for(name)
            prompt = prompt_body + NL + NL + SWEEP_HEAD.format(
                name=name, ask=ask, note=note)
        else:
            lines = []
            for name in bunch:
                ask, note = _ask_for(name)
                lines.append(f"- {name}: {ask}" + (f" {note}" if note else ""))
            prompt = (prompt_body + NL + NL + SWEEP_BATCH_HEAD
                      + NL + NL.join(lines))
        try:
            parsed, _, _ = call.ask(con, "extract", prompt,
                                    schema=FACTS_SCHEMA_ONLY, model=model,
                                    provider=provider, run_id=run_id, res=res,
                                    chapter_id=chapter_id, call_kind="sweep")
        except Exception as e:                                # noqa: BLE001
            if say:
                say(f"    sweep for {', '.join(bunch)} unavailable "
                    f"({type(e).__name__})", runlog.PROBLEM)
            continue
        got = [it for it in (parsed.get("facts") or []) if isinstance(it, dict)]
        # The answer is CHECKED: a sweep asked about these names and anything
        # it files against another is the model wandering, not an answer.
        wanted = {n.lower(): n for n in bunch}
        kept = []
        for it in got:
            owner = wanted.get(str(it.get("entity") or "").strip().lower())
            if owner is None and len(bunch) == 1:
                owner = bunch[0]            # one name asked: it is about that
            if owner is None:
                continue
            it["entity"] = owner
            it["via"] = "sweep"
            kept.append(it)
        out.extend(kept)
        if say and kept:
            by: dict = {}
            for it in kept:
                by[it["entity"]] = by.get(it["entity"], 0) + 1
            for name, n in by.items():
                say(f"    swept {name}: {n} fact(s) the main pass missed")
    if say:
        say(f"    entity sweep over {len(names[:cap])} name(s): "
            f"{len(out)} proposed")
    return out


TYPE_CHECK_HEAD = """Say what KIND of thing each of these is, in this story.

Choose exactly one of: {types}

Judge the THING, not the words. A person with a rank in their name is still a
person. A place with a creature in its name is still a place. A KIND of
creature - the elves, wyverns, hydras - is a species; one NAMED member of that
kind is a character. A species is not a faction: a faction is organised and
can be joined, a species is what something IS. Only call something a concept
when it is genuinely an idea, a system or a rule rather than a person, a
creature, a place, a group or an object.
{own}
Each name is given with sentences it appears in, and with what a mechanical
scan noticed about how the text USES it. Those notes are evidence, not
answers: weigh them against the sentences and decide. A name that means an
abstract thing in ordinary English - Hope, Fortune, Grace - is very often a
PERSON in a story, and the sentences will say which.

Answer with an object mapping each name to its kind. Use the names exactly as
given.
"""


MERGE_HEAD = """Some names in this story look like they might be other names
for something already recorded. For each pair, say whether they are THE SAME
THING.

  same     a nickname, a shortening, a title with the name, a surname, a
           rename, a spelling the book itself varies
  differ   two things whose names merely share a word - a creature and a
           place named after it, a family and one of its members, a father
           and the son named after him, a general word and a specific thing
           that contains it

Where a pair carries indented lines beneath it, those are what the record and
this chapter already say about the two names. READ THEM BEFORE ANSWERING.
They outrank how alike the names look: two names can be nearly identical and
still belong to two people, and the lines are where that shows.

Answer with the numbers of the pairs that are the SAME thing. If none are,
answer with an empty list.
"""

MERGE_SCHEMA = {
    "type": "object",
    "properties": {"same": {"type": "array", "items": {"type": "integer"}},
                   # Optional per-pair certainty, keyed by pair number.
                   # Recorded, never scored - see `_self_reports`.
                   "sure": {"type": "object"}},
    "required": ["same"],
}


def judge_merge(con, pairs: list, *, model, provider, res, run_id=None,
                say=None, evidence: dict | None = None) -> set:
    """Which proposed merges are real. Indices into `pairs`, checked.

    NO MECHANICAL TEST DOES THIS, and three were measured on his own 48-chapter
    record before this was written:

        type            `King` (title) into `King Oldsman` (person) must fold
                        on his own ruling, and crosses types to do it
        frequency       `Wyvern` is 59x its compound and WRONG; `Oldser` is
                        13x and `Aitken` 11x and both are RIGHT
        lower-case use  catches `Body` at 0.97 and `Church` at 0.63, but
                        `Wyvern` sits at 0.19 - under any bar that keeps the
                        other two

    The failure that prompted it: `Wyvern` was folded into `Wyvern cave`, so a
    place carried 43 mentions of a creature and the creature had no entity at
    all. Of the eleven merges that run made, eight were right - which is why
    the answer is to ASK about them rather than to stop making them.

    One call for a whole chapter's proposals. The answer is checked: only an
    index that was offered can be accepted.

    `evidence[i]` is what the record and the chapter already say about pair
    `i`, and it is the difference between this docstring being true and it
    being a wish. "Containment finds them, only reading settles them" was
    written above a call that sent two bare strings and 152 tokens - nothing
    was read, and the sentence that refuted the `Barney` fold ("Barney's wife
    recently gave birth to a baby boy") had been on the record for three
    chapters. `merge_check: evidence` is what fills this in.

    THE GENERATIONAL GUARD IS REPEATED HERE, and deliberately. `_absorbs`
    already refuses to nominate a Junior/Senior pair, so in the scan this
    never fires; it is here so that no future caller assembling its own pairs
    can reintroduce the fold by going round the nominator.
    """
    if not pairs:
        return set()
    asked, blocked = [], []
    for i, (a, b) in enumerate(pairs):
        (blocked if _generational_pair(a, b) else asked).append(i)
    if blocked and say:
        for i in blocked:
            say(f"    “{pairs[i][0]}” kept apart from "
                f"“{pairs[i][1]}” - the names differ only by a "
                "generational suffix")
    if not asked:
        return set()
    lines = []
    for n, i in enumerate(asked):
        a, b = pairs[i]
        lines.append(f"  {n + 1}. is {a!r} another name for {b!r}?")
        for line in (evidence or {}).get(i, ()):
            lines.append(f"       {line}")
    listing = NL.join(lines)
    prompt = (MERGE_HEAD + NL + listing + NL + NL
              + "You may also add `sure`: an object mapping each pair's "
                "number to how certain you are of your answer for it, from "
                "0 to 1." + NL)
    try:
        parsed, _, _ = call.ask(con, "entity-check", prompt,
                                schema=MERGE_SCHEMA, model=model,
                                provider=provider, run_id=run_id, res=res,
                                call_kind="merge-check")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    merge check unavailable ({type(e).__name__}); no names "
                "were folded", runlog.PROBLEM)
        return set()
    out = set()
    for n in (parsed.get("same") or []):
        try:
            k = int(n)
        except (TypeError, ValueError):
            continue
        # THE MODEL NUMBERS WHAT IT WAS SHOWN, not what was proposed. A
        # blocked pair is never listed, so the reply's `2` means the second
        # ASKED pair - mapping back through `asked` is what stops an
        # off-by-one folding a pair the guard had already refused.
        if 1 <= k <= len(asked):
            out.add(asked[k - 1])
    # THE STATED CERTAINTY, keyed by the same reply numbers and mapped back
    # the same way. Recorded, never scored (see `_self_reports`).
    got_sure = parsed.get("sure")
    if isinstance(got_sure, dict):
        wrote = False
        for k, v in got_sure.items():
            try:
                n = int(str(k).strip())
                value = max(0.0, min(1.0, float(v)))
            except (TypeError, ValueError):
                continue
            if not 1 <= n <= len(asked):
                continue
            a, b = pairs[asked[n - 1]]
            instrument.log(con, "self_report", run_id=run_id,
                           task="entity-check",
                           detail=f"merge-check: {a} / {b}", value=value)
            wrote = True
        if wrote:
            con.commit()
    if say:
        say(f"    merge check on {len(asked)} pair(s): {len(out)} folded, "
            f"{len(asked) - len(out)} kept apart"
            + (f" ({len(blocked)} never asked)" if blocked else ""))
    return out


def _fold_alias(con, m: dict, run_id=None, say=None) -> None:
    """Record one name as another's alias, renaming the row when the new name
    is the fuller one.

    ONE COPY, because the two callers do exactly the same thing once something
    has decided the names are the same: a plural, which is mechanically
    certain, and a containment the merge check approved. Two copies of this is
    how the two `entity_check` branches drifted into meaning opposite things.

    WHEN THE NEW NAME IS THE LONGER ONE the row takes it and the name it held
    becomes the alias, because the specific name is the one an article should
    carry - his ruling, "King and tier shouldn't be entities in of themselves".
    """
    alias = m["raw"]
    if m["rename_to"]:
        con.execute("UPDATE entities SET name=? WHERE id=?",
                    (m["rename_to"], m["owner"]))
        alias = m["held"]
    con.execute(
        "INSERT OR IGNORE INTO aliases (entity_id, alias, scope, origin, "
        "run_id, created_at) VALUES (?,?,'always','ai',?,?)",
        (m["owner"], alias, run_id, db_next.now()))
    instrument.log(con, "collision", run_id=run_id, task="extract",
                   target_kind="entity", target_id=m["owner"],
                   detail=f"“{alias}” recorded as an alias: {m['why']}")
    if say:
        say(f"    “{alias}” folded in as an alias - {m['why']}")


def _merge_evidence(con, chapter_id: int, raw: str, owner: int, held: str,
                    cap: int = 3) -> list:
    """What the record and this chapter already say about two names.

    Cheap on purpose - a few short lines per pair, and there are rarely more
    than a handful of pairs in a chapter. The two sources answer different
    halves of the question: the RECORD says who the held name already is, and
    the CHAPTER says how the new name is being used right now.

    Facts naming the other name come first, because a fact that mentions both
    is the one that settles it outright.
    """
    out = []
    rows = con.execute(
        "SELECT statement FROM facts WHERE entity_id=? AND status IN "
        "('canon','provisional') ORDER BY id", (owner,)).fetchall()
    said = [" ".join((r["statement"] or "").split()) for r in rows]
    said = [t for t in said if t]
    # WORD BOUNDARIES, for the reason `_common_noun` gives at length:
    # without them "Barney" matches inside "Barneys" and the evidence
    # sorts on a hit that is not one.
    pat = re.compile(rf"\b{re.escape(raw)}\b", re.I)
    said.sort(key=lambda t: 0 if pat.search(t) else 1)
    for t in said[:cap]:
        out.append(f"recorded of {held!r}: {t}")

    text = anchors.source_text(con, "chapter", chapter_id) if chapter_id else ""
    if text:
        want = re.compile(rf"\b{re.escape(raw)}\b")
        seen = 0
        for r in con.execute(
                "SELECT start_char, end_char FROM sentences WHERE "
                "source_kind='chapter' AND source_id=? AND idx > 0 "
                "ORDER BY idx", (chapter_id,)).fetchall():
            line = " ".join(text[r["start_char"]:r["end_char"]].split())
            if want.search(line):
                out.append(f"this chapter, of {raw!r}: {line}")
                seen += 1
                if seen >= cap:
                    break
    return out


BOOK_HEAD = """These names recur across the whole book and nothing has been
recorded about them.

Report what the BOOK establishes about {name} - what it is, where it is, what
it does, what rules govern it. Not what happens to it in one scene: what stays
true. If the name is not a thing this world contains, report an empty list.
"""

# THE SAME ASK OVER SEVERAL NAMES, one chapter of evidence, one call. The
# `entity` field carries which name each fact is about, exactly as the entity
# sweep's batched ask already does - and the answer is checked the same way.
BOOK_BATCH_HEAD = """These names recur across the whole book and nothing has
been recorded about them.

For EACH name below, report what the BOOK establishes about it - what it is,
where it is, what it does, what rules govern it. Not what happens to it in one
scene: what stays true. One list; every fact names in `entity` the name it is
about, exactly as written here. A name that is not a thing this world contains
gets no facts.

The names:
{names}
"""


def book_sweep(con, world_id: int, *, model, provider, res, run_id=None,
               say=None, cap: int = 24) -> dict:
    """Names the whole book uses that no single chapter was ever about.

    WHY A CHAPTER PASS CANNOT FIND THESE. `candidates.new_entity_candidates`
    needs a name three times before it will offer it, which is right for one
    chapter and wrong for a world: **Nugenesis is named three times across
    forty-eight chapters** - once or twice each - so it never reached the
    threshold anywhere and never became an entity at all. The name of his
    world was invisible to every per-chapter mechanism the pipeline has.

    The same is true of anything the book mentions steadily and is never ABOUT:
    an institution, a species, a country, a system. A chapter's facts call
    answers "what is this chapter about", and the answer is never the setting.

    So this runs ONCE, over the accumulated text, after the chapters. It
    proposes; `judge_entities` rules; only what survives is asked about.
    """
    from . import candidates
    rows = con.execute(
        "SELECT c.id, c.text FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? ORDER BY c.id",
        (world_id,)).fetchall()
    if not rows:
        return {"asked": 0, "created": 0, "facts": 0}
    whole = "\n\n".join(r["text"] or "" for r in rows)

    known = set()
    for e in con.execute("SELECT id, name FROM entities WHERE world_id=?",
                         (world_id,)).fetchall():
        known.add(e["name"])
        for a in con.execute("SELECT alias FROM aliases WHERE entity_id=?",
                             (e["id"],)).fetchall():
            known.add(a["alias"])

    # Whole-book counts, and the same mid-sentence test the second pass uses -
    # a name only ever capitalised at a sentence start is sentence case.
    names = [n for n in candidates.new_entity_candidates(whole, known)
             if proper_noun(whole, n)][:cap]
    if not names:
        if say:
            say("Book pass: no recurring name is missing from the record.",
                runlog.HEADLINE)
        return {"asked": 0, "created": 0, "facts": 0}

    doubts = {n: "used across the book and never recorded" for n in names}
    # AN UNAVAILABLE CHECK IS AN ABSENT CHECK, and this is the caller that did
    # not honour it. The comment here has always claimed an `or set(names)`
    # fallback and THE CODE NEVER HAD ONE: `judge_entities` returns None when
    # the check could not run — deliberately, so it is never confused with
    # "asked and told no" — and `name not in keep` then raised a TypeError
    # that the guard in `scan.finish` swallowed as "Book pass did not run".
    #
    # So one refused call cost the WHOLE book pass: the pass that exists
    # because the name of his own world never cleared a per-chapter threshold
    # and was invisible to every other mechanism. Found 2026-09-03 by running
    # the pipeline end to end for the first time; the other two callers of
    # `judge_entities` had handled None correctly all along.
    keep = (judge_entities(con, world_id, doubts, model=model,
                           provider=provider, res=res, run_id=run_id, say=say)
            if res.get("entity_check", "on") == "on" else set(names))
    if keep is None:
        keep = set(names)
    out = {"asked": len(names), "created": 0, "facts": 0}
    kept_names = [n for n in names if n in keep]
    for name in kept_names:
        if not _entity_id(con, world_id, name):
            if not new_entity(con, world_id, name, "concept", model=model,
                              tier=res.tier, profile=getattr(res, "profile", ""), run_id=run_id, say=say,
                              via="book-sweep"):
                continue
            out["created"] += 1
    # ONE CALL MAY SERVE SEVERAL NAMES (2026-09-04, the cost axis). Each
    # name's evidence is the chapter that uses it most - the one most likely
    # to say what it IS, and the only place a citation can point - and two
    # names whose best chapter is the SAME chapter were paying for that
    # chapter's whole prompt twice. Grouped by chapter, then chunked by
    # `sweep_batch`, the dial that already means "how many swept names share
    # a call"; at 1 this is exactly the old one-name-one-call pass.
    try:
        batch = int(res.get("sweep_batch", 1))
    except (TypeError, ValueError):
        batch = 1
    by_chapter: dict[int, list[str]] = {}
    for name in kept_names:
        if not _entity_id(con, world_id, name):
            continue        # the door refused it; nothing to file against
        best = max(rows, key=lambda r: (r["text"] or "").count(name))
        by_chapter.setdefault(best["id"], []).append(name)
    for ch_id, group in by_chapter.items():
        prompt, _ = build_prompt(con, "chapter", ch_id, world_id,
                                 ("facts",), res=res)
        ids = _sentence_ids(con, "chapter", ch_id)
        size = len(group) if batch <= 0 else max(1, batch)
        for i in range(0, len(group), size):
            bunch = group[i:i + size]
            ask_block = (BOOK_HEAD.format(name=bunch[0]) if len(bunch) == 1
                         else BOOK_BATCH_HEAD.format(
                             names=NL.join(f"  - {n}" for n in bunch)))
            try:
                parsed, _, _ = call.ask(
                    con, "extract", prompt + NL + NL + ask_block,
                    schema=FACTS_SCHEMA_ONLY, model=model, provider=provider,
                    run_id=run_id, res=res, constrain=False,
                    call_kind="book-sweep")
            except Exception as e:                            # noqa: BLE001
                if say:
                    say(f"    book pass on {', '.join(bunch)} failed "
                        f"({type(e).__name__})", runlog.PROBLEM)
                continue
            # CHECKED LIKE THE ENTITY SWEEP'S BATCH: a fact filed against a
            # name that was not asked about is the model wandering, and a
            # single-name ask is about that name whatever the field says.
            wanted = {n.lower(): n for n in bunch}
            payload = []
            for it in _as_items("facts", parsed.get("facts") or []):
                owner = wanted.get(str(it.get("entity") or "").strip().lower())
                if owner is None and len(bunch) == 1:
                    owner = bunch[0]
                if owner is None:
                    continue
                for claim in _split_claims(owner, it.get("statement", "")):
                    payload.append({
                        "entity_id": _entity_id(con, world_id, owner),
                        "statement": claim,
                        "sentence_id": ids.get(it.get("sentence")),
                        "anchor_only": it.get("sentence") is None,
                        "stated": True, "trigger_mention": owner,
                        "via": "book-sweep",
                    })
            if payload:
                got = intake.take_facts(con, payload, res=res, run_id=run_id)
                out["facts"] += len(got.created)
    if say:
        say(f"Book pass: asked about {out['asked']} recurring name(s), "
            f"created {out['created']}, recorded {out['facts']} fact(s).",
            runlog.HEADLINE)
    return out


# WHAT THE TEXT DOES WITH A NAME, in patterns rather than in meaning. Each
# entry is (label, regex around the name), and every one of them is a CUE for
# the model to weigh - never a decision. `{n}` is the escaped name.
#
# THIS IS THE MECHANICAL SUPPORT THE TYPE CHECK NEVER HAD. It was sent a bare
# LIST OF NAMES - no sentence, no context, nothing the text actually did with
# them - and asked what kind of thing each was. `Hope` came back a concept,
# `Wyvern cave` a concept, `Perfect Immortality` a concept: not because the
# model is weak but because "Hope" on its own IS an abstract noun. The
# judgement stays the model's; what changes is that it can see.
TYPE_CUES = (
    ("speaks or thinks — people do this",
     r"\b{n}\s+(?:said|says|asked|replied|answered|whispered|shouted|"
     r"muttered|thought|laughed|smiled|nodded|shrugged)\b"),
    ("acts with a body — walked, drew, ate",
     r"\b{n}\s+(?:walked|ran|stood|sat|drew|struck|ate|drank|slept|turned|"
     r"reached|grabbed|took|held)\b"),
    ("carries a title — Lord, King, Captain",
     r"\b(?:Lord|Lady|Captain|King|Queen|Prince|Princess|Sir|Dame|Doctor|"
     r"Dr\.|Master|Mistress|Sister|Brother|General|Templar|Saint)\s+{n}\b"),
    ("owns things — possessive form",
     r"\b{n}'s\b"),
    ("is somewhere you go — in, at, to, from",
     r"\b(?:in|at|to|from|near|outside|inside|towards|toward|through|"
     r"across)\s+(?:the\s+)?{n}\b"),
    ("is entered or left",
     r"\b(?:entered|left|reached|arrived at|departed|returned to)\s+"
     r"(?:the\s+)?{n}\b"),
    ("is learned, used or possessed — how a skill behaves",
     r"\b(?:learned|learnt|used|gained|acquired|activated|cast|unlocked|"
     r"has|had|possesses)\s+(?:the\s+)?{n}\b"),
    ("is called a skill or ability outright",
     r"\b{n}\s*(?:skill|ability|magic|technique)\b|"
     r"\b(?:skill|ability|magic|technique)\s+(?:called\s+)?{n}\b"),
    ("is a KIND of thing — 'a', 'one of the', or the plural",
     r"\b{n}s?\s+(?:were|are|have|attacked|gathered|marched)\b|"
     r"\bone of the\s+{n}s?\b|\ba\s+{n}\b"),
    ("is joined, led or served — how a faction behaves",
     r"\b(?:joined|led|leads|serves|served|belongs to|member of|"
     r"leader of)\s+(?:the\s+)?{n}\b"),
    ("is held, carried or worn — how an object behaves",
     r"\b(?:carried|held|wore|wielded|picked up|dropped|handed|gave)\s+"
     r"(?:the\s+|his\s+|her\s+|their\s+)?{n}\b"),
)


def type_evidence(text: str, name: str, limit: int = 2) -> tuple:
    """`(cues, examples)` — what the chapter DOES with this name.

    Free, and deliberately not a verdict: `candidates.guess_entity_type`
    returns one, and it defaults to `character` when nothing matches, which is
    a coin flip wearing a lab coat. A cue the model can weigh is worth more
    than a guess it has to either trust or ignore.
    """
    n = re.escape(name)
    cues = [label for label, pattern in TYPE_CUES
            if re.search(pattern.format(n=n), text, re.I)]
    examples = []
    for m in re.finditer(rf"[^.!?]*\b{n}\b[^.!?]*[.!?]", text):
        line = " ".join(m.group(0).split())
        if 20 <= len(line) <= 220:
            examples.append(line)
        if len(examples) >= limit:
            break
    return cues, examples


ANSWERED_HEAD = (
    "You are checking a plot question against a story's own record.\n\n"
    "A THREAD is a question the story RAISES and has NOT yet answered. If "
    "the facts below already answer the question, it is not an open "
    "question at all.\n\n"
    "Answer with the NUMBER of the one fact that answers it, or 0 if none "
    "of them does. A fact that is merely ABOUT the same person or place "
    "does not answer the question — it has to settle it. You may also add "
    "`sure`: how certain you are, from 0 to 1.\n\n"
    "The question: {question}\n\nThe facts on record:\n")


def judge_answered(con, question: str, facts: list, *, model, provider, res,
                   run_id=None, say=None):
    """The one fact that answers this question, or None.

    HIS RULING, 2026-09-02: **one question, one cited answer.** So this
    returns a single fact rather than a set — a question with two answers is
    a question that was not sharp enough, and the reread's sharpening check
    is where that gets fixed.

    ONE SMALL QUESTION with the candidates in front of it, which is the shape
    every paid check in this pipeline has: the mechanics shortlist by
    wording, and the model rules on meaning. It is CHECKED like the rest — a
    number outside the list it was shown is the model wandering, and 0 is a
    real and expected answer rather than a failure.

    Returns `None` where the check DID NOT HAPPEN as well as where the answer
    was no, and the caller treats those the same: an unavailable check is an
    absent check, and an absent check admits the thread as open, which is
    what happened before this existed.
    """
    if not question.strip() or not facts:
        return None
    listing = NL.join(f"  {i}. {f['statement']}"
                      for i, f in enumerate(facts, start=1))
    schema = {"type": "object",
              "properties": {"answered_by": {"type": "integer"},
                             "why": {"type": "string"},
                             "sure": {"type": "number"}},
              "required": ["answered_by"]}
    try:
        parsed, _, _ = call.ask(
            con, "thread-check",
            ANSWERED_HEAD.format(question=question) + listing + NL,
            schema=schema, model=model, provider=provider, run_id=run_id,
            res=res, call_kind="thread-answered")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    the answered check did not run ({type(e).__name__}: "
                f"{str(e)[:90]})", runlog.PROBLEM)
        return None
    _self_report_one(con, parsed, run_id=run_id, call_kind="thread-answered",
                     label=question)
    try:
        i = int((parsed or {}).get("answered_by", 0))
    except (TypeError, ValueError):
        return None
    if not 1 <= i <= len(facts):
        return None
    if say:
        say(f"    a question the record already answers: “{question[:60]}”",
            runlog.DETAIL)
    return facts[i - 1]


SAME_HEAD = (
    "Two plot questions were recorded while reading a manuscript, one "
    "earlier than the other.\n\n"
    "Are they the SAME question - would one answer from the story settle "
    "both? Two questions about the same person are not the same question "
    "if they want to know different things. You may also add `sure`: how "
    "certain you are, from 0 to 1.\n\n"
    "Earlier: {a}\nLater: {b}\n")


def judge_same(con, later: str, earlier: str, *, model, provider, res,
               run_id=None, say=None):
    """`True` if these are one question, `False` if two, `None` if the ruling
    did not run.

    THE DOOR NOMINATED THIS PAIR by sketch similarity (2026-09-04), and used
    to fold on that alone. Two short questions sharing a proper name share
    most of their sketch, so it merged "where is her brother" with "why did
    she leave". One small question with both wordings in front of it is the
    shape every paid check in this pipeline has, and the model rules.
    """
    if not (later or "").strip() or not (earlier or "").strip():
        return None
    schema = {"type": "object",
              "properties": {"same": {"type": "boolean"},
                             "why": {"type": "string"},
                             "sure": {"type": "number"}},
              "required": ["same"]}
    try:
        parsed, _, _ = call.ask(
            con, "thread-check", SAME_HEAD.format(a=earlier, b=later),
            schema=schema, model=model, provider=provider, run_id=run_id,
            res=res, call_kind="thread-same")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    the duplicate check did not run ({type(e).__name__}: "
                f"{str(e)[:90]})", runlog.PROBLEM)
        return None
    if not isinstance(parsed, dict) or "same" not in parsed:
        return None
    _self_report_one(con, parsed, run_id=run_id, call_kind="thread-same",
                     label=f"{earlier[:50]} / {later[:50]}")
    return bool(parsed.get("same"))


SHAPE_HEAD = (
    "Plot questions were recorded while reading a manuscript. A plot "
    "question asks for something the story can later STATE - an outcome, "
    "an identity, a place, a choice, a fate. A question about what "
    "something MEANS - its significance, the reason behind it, its nature, "
    "extent, impact or implications - is a reader's question, and no "
    "chapter of the book will ever settle it.\n\n"
    "These were marked as looking like the second kind. Answer with the "
    "NUMBERS of the ones that, despite the wording, ask for something the "
    "story can state. An empty list if none does.\n\n")


def judge_shape(con, questions: list, *, model, provider, res, run_id=None,
                say=None):
    """One bool per question - can the book answer it? - or `None` if the
    ruling did not run.

    THE SIX-WORD TEST NOMINATES (`thread_shape: ask`, 2026-09-04). It
    removed 170 of 204 junk questions on his record and is kept as the
    cue; what this buys is the model ruling on the cue rather than the cue
    ruling alone, in ONE question per chapter rather than one per candidate.
    """
    questions = [q for q in questions if (q or "").strip()]
    if not questions:
        return []
    listing = NL.join(f"  {i}. {q}" for i, q in enumerate(questions, start=1))
    schema = {"type": "object",
              "properties": {"answerable": {"type": "array",
                                            "items": {"type": "integer"}},
                             "why": {"type": "string"}},
              "required": ["answerable"]}
    try:
        parsed, _, _ = call.ask(
            con, "thread-check", SHAPE_HEAD + listing + NL, schema=schema,
            model=model, provider=provider, run_id=run_id, res=res,
            call_kind="thread-shape")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    the question-shape check did not run "
                f"({type(e).__name__}: {str(e)[:90]})", runlog.PROBLEM)
        return None
    raw = (parsed or {}).get("answerable")
    if not isinstance(raw, list):
        return None
    kept = set()
    for x in raw:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if 1 <= i <= len(questions):
            kept.add(i)
    return [i in kept for i in range(1, len(questions) + 1)]


def judge_types(con, world_id: int, names: list, *, model, provider, res,
                run_id=None, say=None, text: str = "") -> dict:
    """`{name: type}` for entities whose kind was guessed and probably wrong.

    THE MEASURED NEED: on his first complete 48-chapter run, **86 of 144
    entities came back `concept`** - 60% - against 39 characters, 14 locations
    and 5 factions. `King Oldsman` was a concept. `Templar Adam` and
    `Sir Aitken` were concepts. `Wyvern cave` was a CHARACTER.

    `concept` had become the bucket for anything the model felt unsure about
    while answering a question that was mostly about something else, and the
    cost is not cosmetic: every guard that could have keyed on type was
    useless. The containment rule folded the species `Wyvern` into the place
    `Wyvern cave` precisely because their types agreed - both wrong.

    One call for a whole chapter's new entities, not one per entity. The
    answer is CHECKED: a name that was not asked about keeps what it had, and
    a type outside the world's own list is ignored rather than written.
    """
    if not names:
        return {}
    allowed = allowed_types(con, world_id)
    blocks = []
    for n in names:
        cues, examples = type_evidence(text, n) if text else ([], [])
        block = [f"  - {n}"]
        for line in examples:
            block.append(f"      seen: {line}")
        # A NAME THAT CONTAINS AN ENTITY'S NAME IS ABOUT THAT ENTITY, and the
        # record already knows what that one is. `Henrek Porak` was typed
        # `concept` on a real run while `Henrek` sat beside it as a
        # `character`; nothing put the two facts in front of the model at
        # once. This is a cue like any other - it does not decide, and a
        # `Wyvern cave` that contains the species `Wyvern` is still a place.
        low = n.lower()
        for r in con.execute(
                "SELECT name, type FROM entities WHERE world_id=? AND "
                "status != 'obsolete'", (world_id,)):
            other = (r["name"] or "").strip()
            if other and other.lower() != low and (
                    low.startswith(other.lower() + " ")
                    or low.endswith(" " + other.lower())):
                block.append(f"      contains the {r['type']} “{other}”, "
                             "which this world already records")
                break
        if cues:
            block.append("      Python noticed: " + "; ".join(cues))
        blocks.append(NL.join(block))
    listing = NL.join(blocks)
    mine = custom_types(con, world_id)
    own = ("" if not mine else
           NL + "This story keeps its own kinds as well: "
           + "; ".join(f"`{k}` (he calls these: {lab})" for k, lab in mine)
           + ". Where one of them fits, it WINS over `concept` - `concept` is "
             "what is left when nothing more specific is true." + NL)
    prompt = (TYPE_CHECK_HEAD.format(types=", ".join(sorted(allowed)), own=own)
              + NL + listing + NL + NL + SURE_LINE + NL)
    schema = {"type": "object",
              "properties": {"types": {"type": "object"},
                             "sure": {"type": "object"}},
              "required": ["types"]}
    try:
        parsed, _, _ = call.ask(con, "entity-check", prompt, schema=schema,
                                model=model, provider=provider, run_id=run_id,
                                res=res, call_kind="type-check")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    type check unavailable ({type(e).__name__}); the "
                "proposed types stand", runlog.PROBLEM)
        return {}
    got = parsed.get("types")
    if not isinstance(got, dict):
        return {}
    asked = {n.lower(): n for n in names}
    out = {}
    for k, v in got.items():
        name = asked.get(str(k).strip().lower())
        kind = str(v).strip().lower()
        if name and kind in allowed:
            out[name] = kind
    _self_reports(con, parsed, names, run_id=run_id, call_kind="type-check")
    return out


def judge_entities(con, world_id: int, doubts: dict, *, model, provider,
                   # `-> set | None`: None is "not asked", not "asked and
                   # told no". See the failure branch below.
                   res, run_id=None, say=None, text: str = "") -> set:
    """Which doubtful names are real entities. One small question.

    THE HEURISTICS NOMINATE; THE MODEL JUDGES. His steer, and it is the shape
    already recorded as his standing rule: mechanical candidates, one small
    question, a mechanical check, then the Queue.

    Mechanics cannot settle this. "Monsters" and "city" are both always
    lowercase in this manuscript, appear a similar number of times, and read
    identically to every test I wrote - and one is a kind of being while the
    other is a way of saying Richerson. Four heuristics in a row got part of
    it and each needed a fifth. Whether something is a THING IN THE STORY is a
    semantic question, so it goes to the thing that can answer semantics.

    What the mechanics still do, and must: they decide WHAT TO ASK ABOUT. A
    name nobody doubts never reaches this call, so the question stays small -
    a handful of names, not a cast.

    The answer is CHECKED, not trusted: only names that were asked about can
    be kept, and a name the model says nothing about keeps whatever verdict
    the mechanics gave it.

    `text` IS THE CHAPTER, AND IT IS THE DIFFERENCE BETWEEN THIS DOCSTRING
    BEING TRUE AND IT BEING A WISH. Everything above says the question is
    semantic and that is why it goes to a model - written over a call that
    sent a bare list of words and their doubt reasons, and nothing else. It is
    the `judge_merge` fault of 2026-08-31 exactly: *"only reading settles
    them"* above a prompt with nothing to read, which folded `Barney` into his
    infant son. That one was fixed with `_merge_evidence` and `judge_types`
    was given `type_evidence` in the same pass; this call, the busiest of the
    three and the one that rules on every lowercase lore subject, was left
    answering from the word alone.

    So each name now carries the lines the chapter uses it in and what the
    chapter DOES with it - the same `type_evidence` the type check reads. The
    cues are named as cues in the prompt, because "Python noticed" is evidence
    to weigh and not a verdict to ratify.
    """
    if not doubts:
        return set()
    blocks = []
    for n, why in doubts.items():
        block = [f"  - {n} - {why}"]
        cues, examples = type_evidence(text, n) if text else ([], [])
        for line in examples:
            block.append(f"      seen: {line}")
        if cues:
            block.append("      Python noticed: " + "; ".join(cues))
        blocks.append(NL.join(block))
    listing = NL.join(blocks)
    prompt = ENTITY_CHECK_HEAD + NL + listing + NL + NL + SURE_LINE + NL
    try:
        parsed, _, usage = call.ask(con, "entity-check", prompt,
                                    schema=ENTITY_CHECK_SCHEMA, model=model,
                                    provider=provider, run_id=run_id, res=res)
    except Exception as e:                                    # noqa: BLE001
        # NONE MEANS "THE CHECK DID NOT HAPPEN", and it is not the same
        # answer as an empty set. This returned `set()` while SAYING "the
        # mechanical verdicts stand" - and an empty set drops every candidate,
        # taking with it any fact whose only subject was one of them. A
        # backend hiccup silently cost facts, and the log line said the
        # opposite of what the code did.
        #
        # AN UNAVAILABLE CHECK IS AN ABSENT CHECK, so every caller now treats
        # this exactly as it treats `entity_check: off` on a cheap profile:
        # admit unchecked, say so, and let the door and the queue rule.
        if say:
            say(f"    entity check unavailable ({type(e).__name__}); "
                "admitting unchecked, as a profile without the check would",
                runlog.PROBLEM)
        return None
    asked = {n.lower(): n for n in doubts}
    keep = {asked[str(k).strip().lower()] for k in (parsed.get("keep") or [])
            if str(k).strip().lower() in asked}
    _self_reports(con, parsed, list(doubts), run_id=run_id,
                  call_kind="entity-check")
    if say:
        dropped = sorted(set(doubts) - keep)
        say(f"    entity check on {len(doubts)}: kept "
            + (", ".join(sorted(keep)) or "none")
            + (f"; dropped {', '.join(dropped)}" if dropped else ""))
    return keep


CITATION_SCHEMA = {
    "type": "object",
    "properties": {"sentence": {"type": "integer"},
                   # HOW SURE, ASKED BECAUSE THE ANSWER IS USED. A model that
                   # picks a sentence it half believes in and one that picks
                   # the sentence it can see the claim in were scoring
                   # identically, and the model already knows the difference.
                   # Optional in the schema: an older or smaller model that
                   # answers with the number alone is not failing.
                   "sure": {"type": "number"}},
    "required": ["sentence"],
}

# How many claims in one chapter may buy a citation question. A bound, not a
# budget: a chapter where dozens of claims cannot be anchored has a problem
# no amount of asking will fix, and the exception list should say so.
CITATION_CHECK_CAP = 10

# HOW MANY SENTENCES THE READING CHOOSES BETWEEN (`citation_width`, his
# ruling 2026-09-04). Five was hardcoded at both call sites, so a profile
# paying for a reading of every claim still had the shortlist chosen for it by
# `anchors.rank` — the mechanics deciding what the model may rule on, which is
# the one thing they are not for. A cue is not a verdict, and neither is a
# ranking.
CITATION_WIDTH = 5


def _width(res) -> int:
    """`citation_width`, bounded. Never raises: a stale profile naming
    nonsense falls back to the shape this had before the dial existed."""
    try:
        n = int(res.get("citation_width", CITATION_WIDTH) if res else
                CITATION_WIDTH)
    except (TypeError, ValueError):
        return CITATION_WIDTH
    return max(3, min(30, n))

# The floor for the MECHANICAL fallback - his ruling: on a cheap run, anchor
# to the sentence sharing the most UNCOMMON words. Imperfect, and far better
# than nothing. Measured on real claims the plain-overlap bar had refused, the
# right sentence scored 0.23 to 0.40, so this only turns away a pick with
# almost nothing in common. It cannot separate a right pick from a wrong one -
# nothing mechanical can - which is why a fallback citation never VERIFIES,
# scores low, and waits in the queue for a person to confirm.
RARITY_FLOOR = 0.15


def _may_anchor(row) -> bool:
    """May this claim be given a fallback citation?

    ONLY WHERE NONE WAS NAMED, or where the one named is real but does not
    back the claim. A row whose `sentence_id` is None while `anchor_only` is
    False got there by naming a sentence that DOES NOT EXIST - a fabricated
    reference - and handing it a real sentence would launder the fabrication
    into evidence. That refusal predates all of this and must survive it.
    """
    return bool(row.get("anchor_only")) or row.get("sentence_id") is not None


def _idx_of(con, sentence_id: int) -> int | None:
    """A sentence's position in its own source, for the citation reach.

    The shortlist needs somewhere to work OUT from when shared vocabulary
    finds nothing, and the only honest starting point is where the proposer
    said the claim was.
    """
    row = con.execute("SELECT idx FROM sentences WHERE id=?",
                      (sentence_id,)).fetchone()
    return row["idx"] if row else None


def _rarity_pick(con, source_id: int, claim: str) -> int:
    """The sentence sharing the most uncommon words with a claim, or 0.

    The mechanical fallback, and the only anchoring a cheap run gets. It is a
    guess and is treated as one: it will not pass `anchors.verify`, so the
    fact scores 0 on anchoring and waits in the queue with a sentence beside
    it to confirm or correct. A plausible citation to check beats no citation,
    and beats the chapter's first sentence by a mile.
    """
    best = anchors.rank(con, "chapter", source_id, claim, k=1)
    return best[0][0] if best and best[0][2] >= RARITY_FLOOR else 0


def judge_citation(con, source_id: int, claim: str, *, model, provider, res,
                   run_id=None, say=None, near: int | None = None) -> tuple:
    """Which sentence states this claim. `(0, 0.0)` if none of them does.

    HIS ASK: an LLM pass on citations at Balanced. The mechanics narrow, the
    model reads - the same division as `entity-check`, for the same reason.
    Content-word overlap is a cheap PROXY for support: a claim distilled from
    a scene shares few words with any one sentence, `relocate` correctly
    refuses to move, and the claim is then left with no evidence at all.
    Eleven facts of thirty-seven on one run ended that way.

    The question is as small as it can be: one claim, five numbered sentences,
    answer with a number. The answer is CHECKED against the numbers offered -
    a sentence the model invents is not a citation.

    `near` IS THE REACH, and without it this call refused the very claims it
    was written for. `anchors.rank` drops any sentence sharing no content word
    with the claim, so a claim that REWORDS its source ranked nothing, the
    shortlist came back empty, and this returned 0 having asked nobody - the
    lexical test deciding, silently, that the model did not get a turn. Handed
    a position to work out from, the shortlist is topped up with that
    sentence's neighbours and the model reads them.

    AND IT SAYS HOW SURE IT IS. `confidence` multiplies the profile's weight
    for a read citation by this, so hedging costs something and conviction
    earns something; a model that does not answer the field is taken at 1.0,
    which is exactly the flat number this had before.
    """
    width = _width(res)
    picks = anchors.shortlist(con, "chapter", source_id, claim, k=width,
                              near=near)
    if not picks:
        return 0, 0.0
    listing = NL.join(f"  {idx}. {anchors.text_of(con, sid)[:220]}"
                      for sid, idx, _ in picks)
    prompt = (
        "Which of these sentences states the claim below?" + NL + NL
        + "CLAIM: " + claim + NL + NL
        + listing + NL + NL
        + "Answer with the number of the ONE sentence that states it. If none "
          "of them does, answer 0. Do not answer with any other number." + NL
        + "Also give `sure`: how certain you are, from 0 to 1." + NL)
    try:
        parsed, _, _ = call.ask(con, "citation-check", prompt,
                                schema=CITATION_SCHEMA, model=model,
                                provider=provider, run_id=run_id, res=res,
                                chapter_id=source_id, call_kind="citation-read")
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    citation check unavailable ({type(e).__name__})",
                runlog.PROBLEM)
        return 0, 0.0
    try:
        chosen = int(parsed.get("sentence") or 0)
    except (TypeError, ValueError):
        return 0, 0.0
    allowed = {idx: sid for sid, idx, _ in picks}
    if chosen not in allowed:
        return 0, 0.0           # invented, or an honest "none of these"
    # A MISSING FIELD IS NOT A ZERO. Answering the number and nothing else is
    # what a smaller model does, and scoring that as "no confidence at all"
    # would make the reach useless on exactly the machines this is built for.
    try:
        sure = float(parsed.get("sure"))
    except (TypeError, ValueError):
        sure = 1.0
    return allowed[chosen], max(0.0, min(1.0, sure))


CITATIONS_BATCH_SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {"claim": {"type": "integer"},
                       "sentence": {"type": "integer"},
                       "sure": {"type": "number"}},
        "required": ["claim", "sentence"]}}},
    "required": ["answers"]}


def parallel_of(provider) -> int:
    """How many calls this backend may have in flight at once.

    The provider's own `parallel` setting (plan 5.2) — a property of the
    MACHINE, set on its Settings card and recommended by the detector, never
    a profile dial. The shipped default is 1, which is serial and costs
    nothing anywhere. Public since 2026-09-06: the scan's opening headline
    and the runner's run stamp read it, so the runs screen can say when
    reads fan out.
    """
    try:
        return max(1, min(4, int((getattr(provider, "config", None) or {})
                                 .get("parallel") or 1)))
    except (TypeError, ValueError, AttributeError):
        return 1


def _side_by_side(workers: int, jobs: list) -> list:
    """Independent SAME-JOB calls, `workers` at a time (plan 5.2's pool).

    Each job is `fn(wcon) -> result` and runs against its OWN connection —
    the caller's connection never crosses a thread — and the CALLER stays
    the one writer that files what comes back, in the order it asked. A job
    that raises yields its exception AS its result, because every caller
    here treats a failed read as an absent check, never as a dead pass.

    A worker's database work is reads (the shortlist, and `anchors.rarity`,
    whose cache is keyed on the database file and lock-guarded so the pool
    shares it) plus `call.ask`'s own bookkeeping (the ledger, the instrument,
    the resolution), each short and the ledger already wrapped; WAL and the
    busy timeout serialise them, exactly as the legacy chapter pool has
    always run. The DOOR is never entered from here.

    WHY CITATION READS AND NOT THE KIND CALLS: a chapter's six kind calls
    share one prefix and the KV cache holds only while they run one after
    another on one slot (measured, §5.1.2) — running them side by side would
    spend the cache to buy the concurrency. A citation read is a small
    prompt of its own sentences, so here concurrency is pure gain.
    """
    from concurrent.futures import ThreadPoolExecutor

    results: list = [None] * len(jobs)

    def run_one(i: int):
        wcon = db_next.connect()
        try:
            return jobs[i](wcon)
        finally:
            wcon.close()

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futures = {pool.submit(run_one, i): i for i in range(len(jobs))}
        for f in futures:
            i = futures[f]
            try:
                results[i] = f.result()
            except Exception as e:                            # noqa: BLE001
                results[i] = e
    return results


def judge_citations(con, source_id: int, items: list, *, model, provider,
                    res, run_id=None, say=None) -> list:
    """`judge_citation` for several claims at once. `items` are dicts with
    `claim` and `near`; returns `[(sentence_id, sure)]` in the same order.

    BATCHING IS A DIAL (`citation_batch`, his ruling 2026-09-02). On a
    per-process backend the call is the cost: thirteen single-claim reads
    were 124 of chapter 2's 264 seconds. Several claims share one call - the
    SAME question each, never two jobs - with every claim numbered and its
    own shortlist named, and the door keeps only an answer whose sentence was
    offered for THAT claim. A model that muddles two claims loses an answer
    rather than misfiling one. At 1 this is exactly the single-claim read; at
    0 every claim shares one call.
    """
    try:
        batch = int(res.get("citation_batch", 1))
    except (TypeError, ValueError):
        batch = 1
    if batch <= 0:
        batch = len(items) or 1
    out = [(0, 0.0)] * len(items)
    par = parallel_of(provider)
    if batch <= 1:
        # THE POOL (plan 5.2): the single-claim reads are the paradigm case
        # of a chapter's independent calls — same job, no shared prefix, and
        # the caller files every answer afterwards, in order, on its own
        # thread. At `parallel: 1` this is byte-for-byte the loop it was.
        if par > 1 and len(items) > 1:
            if say:
                say(f"    reading {len(items)} citations, {par} at a time",
                    runlog.DETAIL)
            jobs = [
                (lambda it: (lambda wcon: judge_citation(
                    wcon, source_id, it["claim"], model=model,
                    provider=provider, res=res, run_id=run_id, say=say,
                    near=it.get("near"))))(it)
                for it in items]
            for i, got in enumerate(_side_by_side(par, jobs)):
                out[i] = got if isinstance(got, tuple) else (0, 0.0)
            return out
        for i, it in enumerate(items):
            out[i] = judge_citation(con, source_id, it["claim"], model=model,
                                    provider=provider, res=res, run_id=run_id,
                                    say=say, near=it.get("near"))
        return out

    def read_chunk(rcon, chunk: list) -> dict:
        """One batched read over `chunk`'s item indexes, on `rcon` — the
        caller's connection serially, or a worker's own in the pool.
        Returns {item index: (sentence_id, sure)}; {} when the call could
        not run, which every caller treats as an absent check."""
        allowed: dict = {}                 # claim number -> {idx: sid}
        seen: dict = {}                    # idx -> sid, the shared listing
        for n, i in enumerate(chunk, 1):
            picks = anchors.shortlist(rcon, "chapter", source_id,
                                      items[i]["claim"], k=_width(res),
                                      near=items[i].get("near"))
            allowed[n] = {idx: sid for sid, idx, _ in picks}
            for sid, idx, _ in picks:
                seen[idx] = sid
        if not seen:
            return {}
        listing = NL.join(f"  {idx}. {anchors.text_of(rcon, seen[idx])[:220]}"
                          for idx in sorted(seen))
        claims = NL.join(
            f"CLAIM {n}: {items[i]['claim']}" + NL
            + "  (choose from: "
            + ", ".join(str(x) for x in sorted(allowed[n])) + ")"
            for n, i in enumerate(chunk, 1) if allowed[n])
        prompt = (
            "For EACH claim below, which of these sentences states it?"
            + NL + NL + listing + NL + NL + claims + NL + NL
            + "Answer once per claim, with the claim number and the number "
              "of the ONE sentence that states it, chosen only from that "
              "claim's own list. If none of them does, answer 0 for that "
              "claim. Do not answer with any other number." + NL
            + "Also give `sure` for each: how certain you are, from 0 to 1."
            + NL)
        try:
            parsed, _, _ = call.ask(rcon, "citation-check", prompt,
                                    schema=CITATIONS_BATCH_SCHEMA, model=model,
                                    provider=provider, run_id=run_id, res=res,
                                    chapter_id=source_id,
                                    call_kind="citation-read")
        except Exception as e:                                # noqa: BLE001
            if say:
                say(f"    citation check unavailable ({type(e).__name__})",
                    runlog.PROBLEM)
            return {}
        answers = ((parsed.get("answers") or [])
                   if isinstance(parsed, dict) else [])
        got: dict = {}
        for ans in answers:
            if not isinstance(ans, dict):
                continue
            try:
                n = int(ans.get("claim") or 0)
                chosen = int(ans.get("sentence") or 0)
            except (TypeError, ValueError):
                continue
            if n not in allowed or chosen not in allowed[n]:
                continue          # invented, muddled, or an honest 0
            try:
                sure = float(ans.get("sure"))
            except (TypeError, ValueError):
                sure = 1.0
            got[chunk[n - 1]] = (allowed[n][chosen],
                                 max(0.0, min(1.0, sure)))
        return got

    chunks = [list(range(s, min(s + batch, len(items))))
              for s in range(0, len(items), batch)]
    if par > 1 and len(chunks) > 1:
        if say:
            say(f"    reading {len(chunks)} citation batches, {par} at a "
                "time", runlog.DETAIL)
        jobs = [(lambda c: (lambda wcon: read_chunk(wcon, c)))(c)
                for c in chunks]
        for got in _side_by_side(par, jobs):
            if isinstance(got, dict):
                for i, v in got.items():
                    out[i] = v
    else:
        for c in chunks:
            for i, v in read_chunk(con, c).items():
                out[i] = v
    return out


# A PROPOSED FACT THAT ECHOES ONE OF THE CHAPTER'S OWN EVENTS. Measured
# 2026-09-04 on his record: at 0.7 the matches are genuine restatements -
# several were the same sentence recorded once as an event and again as a
# fact ("Henrek knocked Joelson out cold with a chair", both kinds, word for
# word). 47 of 725 facts sat at or above this line. PLACEHOLDER like every
# other threshold in the rebuild; phase 11 sets it.
EVENT_ECHO = 0.7


def _event_echoes(con, chapter_id) -> list[tuple]:
    """`(event_id, sketch)` for this chapter's recorded events.

    The strongest durability cue is the record itself: at granularity 1 the
    events call runs BEFORE the facts call on purpose (see `_pack`), so a
    thing that merely happened is usually already an event by the time the
    facts reply arrives - and a "fact" restating one is a moment wearing the
    wrong kind.
    """
    from . import nlp
    if not chapter_id:
        return []
    return [(r["id"], nlp.sketch(r["description"] or ""))
            for r in con.execute(
                "SELECT id, description FROM events WHERE chapter_id=? "
                "AND status != 'obsolete'", (chapter_id,))]


def nominate_durability(con, chapter_id, statements: list) -> dict:
    """{index: (cues, echo_event_id)} for the claims worth one small question.

    MECHANICAL AND FREE, his standing shape: `nlp.durability_cues` reads the
    claim's own grammar and wording, and the echo test compares it against
    the chapter's recorded events. Every hit is a NOMINATION; the model
    rules, in `judge_durability`.
    """
    from . import nlp
    echoes = _event_echoes(con, chapter_id)
    out: dict = {}
    for i, st in enumerate(statements):
        cues = nlp.durability_cues(st)
        echo_id = None
        if echoes:
            sk = nlp.sketch(st)
            best, best_id = 0.0, None
            for eid, esk in echoes:
                s = nlp.similarity(sk, esk)
                if s > best:
                    best, best_id = s, eid
            if best >= EVENT_ECHO:
                cues.append("this chapter already records it as an event")
                echo_id = best_id
        if cues:
            out[i] = (cues, echo_id)
    return out


DURABILITY_SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {"claim": {"type": "integer"},
                       "verdict": {"type": "string",
                                   "enum": ["lasting", "momentary"]},
                       "sure": {"type": "number"}},
        "required": ["claim", "verdict"]}}},
    "required": ["answers"]}


def judge_durability(con, items: list, *, model, provider, res,
                     run_id=None, chapter_id=None, say=None) -> list:
    """Lasting truth, or a moment? One verdict per nominated claim.

    `items` are dicts with `claim` and `sentence_id`; returns verdicts in the
    same order, `None` where nothing answered - and an absent verdict changes
    NOTHING at the door, because a cue is never a verdict.

    ONE SMALL QUESTION, batched under `durability_batch` exactly as its five
    sibling dials batch. The claim is shown with the sentence it was drawn
    from, because "Utarou is naked" cited to a bath scene and cited to a
    curse being cast are different questions. Only claims that were asked
    about can be ruled; an answer naming any other number is dropped.
    """
    try:
        batch = int(res.get("durability_batch", 1))
    except (TypeError, ValueError):
        batch = 1
    if batch <= 0:
        batch = len(items) or 1
    out: list = [None] * len(items)
    for start in range(0, len(items), batch):
        chunk = list(range(start, min(start + batch, len(items))))
        listing = []
        for n, i in enumerate(chunk, 1):
            src = ""
            sid = items[i].get("sentence_id")
            if sid:
                src = anchors.text_of(con, sid)[:220]
            listing.append(
                f"CLAIM {n}: {items[i]['claim']}"
                + (NL + f"  drawn from: {src}" if src else ""))
        prompt = (
            "A wiki keeps two kinds of record. A FACT stays true about its "
            "subject after the scene ends; an EVENT happens at a moment and "
            "is then over. Each claim below was filed as a fact but reads "
            "like a moment." + NL + NL
            + NL.join(listing) + NL + NL
            + "For EACH claim, answer with its number and a verdict: "
              "`lasting` if it is still true about its subject after the "
              "scene moves on, `momentary` if it is only true at that point "
              "in the story. Judge the claim, not the sentence it was drawn "
              "from. Answer only about the claims listed." + NL
            + "Also give `sure` for each: how certain you are, from 0 to 1."
            + NL)
        try:
            parsed, _, _ = call.ask(con, "durability-check", prompt,
                                    schema=DURABILITY_SCHEMA, model=model,
                                    provider=provider, run_id=run_id, res=res,
                                    chapter_id=chapter_id,
                                    call_kind="durability")
        except Exception as e:                                # noqa: BLE001
            if say:
                say(f"    durability check unavailable ({type(e).__name__})",
                    runlog.PROBLEM)
            continue
        answers = ((parsed.get("answers") or [])
                   if isinstance(parsed, dict) else [])
        for ans in answers:
            if not isinstance(ans, dict):
                continue
            try:
                n = int(ans.get("claim") or 0)
            except (TypeError, ValueError):
                continue
            verdict = str(ans.get("verdict") or "").strip().lower()
            if not (1 <= n <= len(chunk)) or verdict not in ("lasting",
                                                             "momentary"):
                continue          # muddled, or wandered off the list
            out[chunk[n - 1]] = verdict
            # RECORDED, NEVER SCORED - the same bargain every other `sure`
            # in the app makes (his data-collection ruling of 2026-09-04).
            _self_report_one(con, ans, run_id=run_id, call_kind="durability",
                             label=items[chunk[n - 1]]["claim"],
                             task="durability-check")
    return out


def _common_noun(text: str, name: str) -> float:
    """How often this name appears lowercase in the source, as a fraction.

    `candidates.py` has always used this test to FIND names worth offering the
    model - recurring capitalised words that rarely appear lowercase. Nothing
    applied it to what the model sent BACK, which is the whole asymmetry: it
    was used to suggest entities and not to judge them, so `Skill`, `Cat`,
    `Legacy` and `Legacy Skill` walked in.
    """
    if not name or not text:
        return 0.0
    # WORD BOUNDARIES MATTER MORE THAN THEY LOOK: without them "Cat"
    # matches inside "Catgirl" and the ratio is measured against the
    # wrong denominator. And the two counts are INDEPENDENT - the search
    # is case-sensitive, so the lowercase tally never included the
    # capitalised one and must not have it subtracted.
    up = len(re.findall(rf"\b{re.escape(name)}\b", text))
    lo = len(re.findall(rf"\b{re.escape(name.lower())}\b", text))
    if name == name.lower():
        # A CANDIDATE THAT IS ITSELF LOWER CASE. This used to return 0.0 -
        # "nothing to compare" - which read as "no evidence it is a common
        # noun" and let it pass. It is the opposite: a name the model wrote
        # WITHOUT a capital, in a manuscript that capitalises its names, is a
        # common noun on the model's own evidence. Measured against every
        # casing of the word, so "graveyard" beside one "Graveyard" is still
        # mostly a common noun.
        both = len(re.findall(rf"\b{re.escape(name)}\b", text, re.I))
        return (lo / both) if both else 1.0
    if lo < COMMON_NOUN_MIN:
        return 0.0              # too few to be a habit; one is a typo
    return lo / (up + lo) if (up + lo) else 0.0


def _inside(short: str, long: str) -> bool:
    """Is `short` a whole-word run at the START or END of `long`?

    Word boundaries, not substrings: "Ann" is not inside "Anne Boleyn" and
    "son" is not inside "Oldsman". Only the two ends count - a name buried in
    the middle ("Oldsman" in "The Oldsman Memorial Bridge") is a different
    claim, and not one a mechanism this cheap is entitled to make.
    """
    return long.startswith(short + " ") or long.endswith(" " + short)


# THE ONE CONTAINMENT A MACHINE CAN SETTLE. Junior, Senior and the Elder are
# not shortenings, spellings or titles - they are the words a book reaches for
# when two people share a name, so a pair separated by exactly one of them is
# two people BY CONSTRUCTION. Nothing has to be read to know it.
#
# It is here because the model got it wrong on his own record and the damage
# was close to invisible. `Barney` was folded into `Barney Junior`, and the
# surviving row then held a knight's training, his wife, his ghost-burying and
# "a healthy 2-month-old baby boy" together, over 26 mentions in 9 chapters.
# The alias that recorded the fold was tidied away minutes later, so nothing
# on screen said it had happened at all.
#
# BOTH SPELLINGS AND BOTH PUNCTUATIONS, per the standing rule for any word set
# matched against a manuscript: `jnr` and `jr`, with and without the stop.
# Regnal numbers are in even though they are genuinely ambiguous - "Henry" may
# well be the book's way of saying "Henry V" - because the two mistakes cost
# wildly different amounts. Two rows that should be one are merged from the
# tidy-up surface in a click; a fold that should not have happened buries one
# person's life inside another's and leaves nothing to click. Bare `v` is the
# one number left out: a single letter is an initial far more often than a
# five.
_GENERATIONAL = {
    "junior", "jr", "jr.", "jnr", "jnr.",
    "senior", "sr", "sr.", "snr", "snr.",
    "younger", "elder", "the younger", "the elder",
    "the youngest", "the eldest",
    "the second", "the third", "the fourth",
    "ii", "iii", "iv", "vi", "vii", "viii", "ix", "x",
}


def _generational_pair(a: str, b: str) -> bool:
    """Do these two names differ by exactly a generational marker?

    The whole test is: strip the shorter name off the end it sits on, and ask
    whether what is left is one of the words above. `Barney` / `Barney Junior`
    leaves `junior`; `King` / `King Oldsman` leaves `oldsman` and is none of
    this function's business.
    """
    x = " ".join((a or "").split()).lower()
    y = " ".join((b or "").split()).lower()
    if not x or not y or x == y:
        return False
    short, long_ = (x, y) if len(x) < len(y) else (y, x)
    if not _inside(short, long_):
        return False
    rest = (long_[len(short):] if long_.startswith(short + " ")
            else long_[:-len(short)])
    return " ".join(rest.split()) in _GENERATIONAL


def _renamable(row) -> bool:
    """May extraction change this row's name?

    Only its own unclaimed work. A row he typed, locked, or froze the name of
    keeps the name he chose - the alias is still recorded either way, so
    nothing is lost by declining.

    `no-destroy` DOES allow it, and that is the schema's own vocabulary rather
    than a liberty taken here: no-destroy means may be enriched, never
    destroyed, and gaining the fuller name destroys nothing - the name it
    held survives as an alias. `locked` is the level that means hands off.
    """
    # ONE PARSER for the pinned list, in `authority` beside the thing that
    # sets it — this had its own, and a second reading of the same string is a
    # second answer to the same question.
    from . import authority
    return (row["origin"] == "ai" and row["protection"] != "locked"
            and "name" not in authority.frozen_set(row["frozen_fields"]))


# Text that can close a sentence, so a capital following one of these is only
# sentence case rather than a name. Quotes count: dialogue ends a sentence too.
_SENTENCE_END = re.compile(r"""[.!?\n“”"']["'“”\s]*$""")


def proper_noun(text: str, name: str) -> int:
    """How often `name` appears capitalised where a sentence did NOT just end.

    THE TEST THAT SEPARATES A NAME FROM SENTENCE CASE, and the reason it is
    needed: `lore_subject` builds a candidate from a claim's opening words, so
    "Investing in skills gives XP" nominates `Investing` and "Parents pass
    their skill down" nominates `Parents`. Both are capitalised only because a
    sentence started there. His first overnight run minted four such concepts.

    `_common_noun` cannot tell them apart. It scored 0.00 for Nugenesis AND
    for all four pieces of junk, because it needs the word to appear in lower
    case at least three times and none of them do.

    Measured across his first five chapters, the separation is total:

        Nugenesis 2 · Richerson 2 · Starton 1 · Blessed Beings 4 · Gareth 11
        Investing 0 · Parents 0 · Other knights 0 · Individuals wishing 0

    A real name gets used mid-sentence. A fragment lifted from a sentence's
    first word never does.

    IT MUST BE CAPITALISED TO COUNT, and that was missing until 2026-08-31.
    The search used the candidate AS GIVEN and was case-sensitive, so a
    LOWERCASE candidate matched its own lowercase occurrences and scored like
    a name: `ritual` scored 1, `graveyard` 3, `watch tower` 1. Both this and
    `_common_noun` therefore waved every lowercase candidate straight through
    - and `ritual`, `ritual performed`, `graveyard`, `watch tower` and
    `monster woman` are canon entities on his 48-chapter run because of it.
    The docstring said "capitalised" all along; the code never checked.
    """
    if not name or not text:
        return 0
    n = 0
    for m in re.finditer(rf"\b{re.escape(name)}\b", text, re.I):
        if m.start() == 0:
            continue
        if not m.group()[:1].isupper():
            continue          # lower case in the prose: not a name here
        if _SENTENCE_END.search(text[:m.start()]):
            continue          # a sentence just ended: this is only sentence case
        n += 1
    return n


def _absorbs(con, world_id: int, name: str, kind: str = "") -> tuple:
    """`(entity_id, why, rename_to, how)` of an existing entity this name varies.

    Three shapes, all three seen on one real run - his record held King,
    Oldsman and King Oldsman as three rows for one man:

      - a plural or singular of one already on record. "Blessed Being" and
        "Blessed Beings" were two rows with two different types.
      - the new name sits INSIDE a longer one already here. "King" beside
        "King Oldsman"; "Oldsman" beside it too, which the old front-only
        test could not see.
      - the new name CONTAINS a shorter one already here - the same collision
        arriving in the other order, which the old test could not see either
        because it only ever asked the question one way round.

    THE ANSWER IS AN ALIAS, NOT A REFUSAL, and that is what makes it safe.
    Refusing a one-word name that appears inside a longer one would eat a
    world holding both "John" and "John Smith"; recording it as another way of
    saying the longer name loses nothing, and splitting them later is a thing
    the app already does.

    WHEN THE NEW NAME IS THE LONGER ONE the row is RENAMED to it and the old
    name becomes the alias, because the specific name is the one an article
    should carry. That is his own ruling arriving mechanically: "King and tier
    shouldn't be entities in of themselves".

    THE LONGEST MATCH WINS, so a world already holding both "King" and
    "Oldsman" collapses toward the fuller name rather than whichever row was
    written first. It folds ONE row per proposal: merging two rows that both
    already own facts is a real merge, and belongs to the tidy-up surface
    where it can be shown before it happens.

    `how` SAYS HOW SURE THIS IS, and it is the whole reason the caller can
    offer a middle setting rather than on and off:

      plural         mechanically certain. "Wyvern" and "Wyverns" are one
                     thing by the shape of English. Folds at every profile
                     and never costs a call.
      containment    a GUESS. One name sits inside the other, which is a
                     nomination and nothing more - `merge_check` decides
                     whether it is put to the model, and whether the model
                     is shown anything to read.
      generational   refused outright, at every profile. See `_GENERATIONAL`.
                     Reported rather than dropped, because a name kept apart
                     silently is as hard to audit as a name folded silently.

    An empty `how` means no match at all.
    """
    low = " ".join(name.split()).lower()
    if not low:
        return 0, "", "", ""

    # A SITUATIONAL ALIAS IS NEVER A MERGE KEY (plan 4.3). `Junior` belongs to
    # Barney Junior AND to Rhiney in his book - 91 sentences say it and 19 put
    # both names in one line - so a bare `Junior` arriving from a chapter is a
    # MENTION of whoever the context means, and `speakers.resolve` is what
    # decides that, line by line. Letting containment fold it would pick one
    # of them by string length and be wrong for the other for ever.
    #
    # Only SITUATIONAL. An `always` alias is unique per world by definition -
    # a name that always means one thing cannot mean two - so it is exactly as
    # safe a key as the entity's own name.
    shared = con.execute(
        "SELECT COUNT(*) n FROM aliases a JOIN entities e ON a.entity_id=e.id "
        "WHERE e.world_id=? AND a.scope='situational' AND a.alias=? "
        "COLLATE NOCASE", (world_id, low)).fetchone()
    if shared and shared["n"]:
        return 0, "", "", ""

    best = None
    for r in con.execute(
            "SELECT id, name, type, origin, protection, frozen_fields FROM "
            "entities WHERE world_id=?", (world_id,)).fetchall():
        other = " ".join((r["name"] or "").split()).lower()
        if not other or other == low:
            continue
        if low == other + "s" or other == low + "s":
            return (r["id"],
                    f"the same thing as “{r['name']}”, said as a plural",
                    "", "plural")
        # NO MECHANICAL TEST SEPARATES THESE, and three were measured on his
        # own record before giving up on one:
        #
        #   type            fails - `King` (a title) into `King Oldsman` (a
        #                   person) MUST fold, on his own ruling, and crosses
        #                   types to do it
        #   frequency       fails - `Wyvern` is 59x its compound and wrong,
        #                   but `Oldser` is 13x and `Aitken` 11x and both are
        #                   right, because a surname is rare on its own
        #   lower-case use  fails - it catches `Body` at 0.97 and `Church` at
        #                   0.63 but `Wyvern` sits at 0.19, under the bar
        #
        # So containment NOMINATES and the model rules, which is the shape
        # this codebase already uses everywhere the mechanics run out.
        #
        # AND ONE OF THEM IS SETTLED WITHOUT ASKING. A generational suffix is
        # the book saying these are two people, so it returns straight away
        # rather than joining the longest-match contest: if any row on record
        # is this name's father or son, no other row it happens to resemble
        # is allowed to fold it either.
        if _generational_pair(low, other):
            return (r["id"],
                    f"a different person from “{r['name']}” - the names "
                    "differ only by a generational suffix", "", "generational")
        if _inside(low, other):
            hit = (r["id"], f"part of the longer name “{r['name']}”", "",
                   "containment")
        elif _inside(other, low):
            hit = (r["id"], f"the fuller name for “{r['name']}”",
                   " ".join(name.split()) if _renamable(r) else "",
                   "containment")
        else:
            continue
        if best is None or len(other) > best[1]:
            best = (hit, len(other))
    return best[0] if best else (0, "", "", "")


# Words that can open a sentence and name nothing.
# Words that name the MANUSCRIPT rather than anything in the world. A model
# asked for durable facts sometimes writes about the text - "the conversation
# reveals significant worldbuilding" - and that is a claim about the writing,
# not a thing the wiki should hold an article on.
_ABOUT_THE_TEXT = {
    "conversation", "chapter", "scene", "passage", "text", "story", "book",
    "narrative", "section", "excerpt", "dialogue", "prose", "author",
    "worldbuilding", "setting", "reader", "plot",
}

_PREPOSITIONS = {"in", "of", "at", "on", "with", "from", "for",
                 "to", "by", "about", "into", "over", "under"}

_NOT_A_SUBJECT = {
    "he", "she", "it", "they", "them", "this", "that", "these", "those",
    "there", "here", "his", "her", "its", "their", "the", "a", "an", "one",
    "some", "many", "most", "both", "each", "every", "all", "no", "none",
    "who", "what", "when", "where", "why", "how", "if", "as", "in", "on",
    "at", "by", "for", "with", "and", "but", "or", "so", "then", "later",
    "after", "before", "during", "while", "although", "because",
}


def lore_subject(statement: str, reach: str = "strict") -> tuple:
    """`(name, doubt)` - the thing a general rule is ABOUT, when it is not
    anyone on the roster.

    ALWAYS A PAIR. Two early returns handed back a bare `""` while five others
    returned `("", "")`, and both call sites unpack two - so a statement
    `nlp.structure` could not split into subject and predicate raised
    `ValueError: not enough values to unpack (expected 2, got 0)` and took a
    whole run down. It killed his SECOND overnight attempt, at chapter 4.

    The bug was never in the second pass; that pass only made it likely, by
    producing more short and oddly-shaped statements than the first one does.
    The first pass unpacks this identically and would have hit it on the same
    input, which is why the fix is here rather than at either caller.

    HIS RULING: *"we have concepts and lore as entities for a reason"*. The
    door was refusing exactly the facts the prompt asks hardest for - "Monsters
    have no legacy skills but can upgrade as they age", "Animals in this world
    have a single large circle skill" - because `facts.entity_id` is NOT NULL
    and nothing on the roster is called Monsters.

    THE EVIDENCE IS THE FACT ITSELF. A durable rule stated about something is
    what makes it an entity, and it is the discriminator that works here:
    frequency is not - "Monsters" appears ONCE in the chapter it rules over
    while the junk word "Skill" appears eighteen times. So the entities call's
    guesses still face the common-noun gate, and a fact's subject does not:
    the model had to commit to a claim about it.

    Conservative about SHAPE, since anything can open a sentence: at most
    three words, none of them a pronoun, an article or a conjunction. Whatever
    survives lands `provisional` like every other machine row, so the queue is
    the backstop rather than this function.

    `reach` IS WHAT THE SHAPE TESTS ARE ALLOWED TO DO, and it is here because
    they had quietly become verdicts. Every one of them returned an empty
    subject, a fact with no subject is refused at the door as "no entity
    named", and `weak_facts: hold` does not waive that refusal because it
    cannot - there is no entity to hang the row on. So on `max`, whose card
    says no fact is turned away, a four-word subject was destroying a claim
    the model had committed to, with nothing on any screen to say so.

    `ask` returns the candidate WITH the reason instead, and the caller puts
    it to the entity check like every other doubt. `strict` keeps the drop,
    which is right where the profile does not buy the check: admitting these
    unchecked would mint the junk the shape tests were written to stop.

    THE STRUCTURAL REFUSALS ARE NOT REACHABLE THIS WAY, and that is
    deliberate. No text, no parse, or nothing left after the article is not a
    doubtful subject - it is the absence of one, and there is nothing to
    nominate.
    """
    soft = str(reach).lower() == "ask"
    from . import nlp
    text = (statement or "").strip()
    if not text:
        return "", ""
    # `nlp.structure` already answers "what is this sentence about" - the same
    # parse `intake` stores as `subj`. Splitting on word counts guessed at
    # where the verb was and swallowed it: "Monsters have", "Utarou is".
    subj, pred, _obj = nlp.structure(text)
    subj = (subj or "").strip()
    if not subj or not pred:
        return "", ""
    parts = subj.split()
    doubt = False
    # AN ARTICLE MAKES IT A REFERENCE, unless the noun is a NAME.
    #
    # "The woman was born a slave" and "The city has not had an attack" are
    # pointers at Hope and at Richerson - already on the record, and creating
    # `woman` and `city` as concepts beside them is worse than useless. But
    # "The Church warns against dangerous mutations" names an institution.
    #
    # CAPITALISATION OF THE HEAD NOUN IS WHAT TELLS THEM APART, and only here:
    # in the manuscript "Monsters" and "city" are both always lowercase, so
    # that test fails on the source and works on the CLAIM. A bare plural
    # subject with no article - "Monsters have...", "Animals in this world
    # have..." - is a statement about a CLASS, which is exactly what lore is.
    if parts and parts[0].lower() in ("the", "a", "an"):
        rest = parts[1:]
        # THE ORIGINAL TEXT, not the parse. `nlp.structure` normalises to
        # lowercase, so asking the parsed subject whether its head noun is
        # capitalised always says no - and "The Church" was thrown out with
        # "the woman".
        head = re.search(r"^\s*(?:the|a|an)\s+(\S+)", text, re.I)
        doubt = not (head and head.group(1)[:1].isupper())
        if not rest:
            return "", ""
        parts = rest
    # ...and a prepositional phrase is not part of it either. The parser
    # hands back "animals in this world"; the entity is "Animals".
    for k, w in enumerate(parts):
        if w.lower() in _PREPOSITIONS:
            parts = parts[:k]
            break
    # THE THREE SHAPE TESTS, and each one names what it saw rather than
    # returning a bare nothing. A word set cannot tell "Other knights" (junk)
    # from "Blessed Beings" (a species) and never could; what it can do is say
    # which rule it tripped, and let the check read the chapter.
    shape = ""
    if not parts:
        return "", ""
    if parts[0].lower() in _NOT_A_SUBJECT:
        shape = (f"opens with “{parts[0]}”, which usually points at something "
                 "already named rather than naming a new thing")
    elif len(parts) > 3:
        shape = (f"{len(parts)} words - long enough to be a phrase rather "
                 "than a name")
    elif any(w.lower() in _ABOUT_THE_TEXT for w in parts):
        shape = ("names the manuscript rather than anything in the world")
    if shape:
        if not soft:
            return "", ""
        doubt = shape
        # A SUBJECT OPENING WITH A PRONOUN NAMES NOTHING AT ALL, whatever the
        # reach. "They have no legacy skills" is a claim about whoever the
        # last sentence was about, and there is no candidate in it to ask
        # about - offering `They` to the check would spend a call to be told
        # what the word set already knew.
        if parts[0].lower() in _NOT_A_SUBJECT:
            return "", ""
        # THE LAST THREE WORDS, NOT THE FIRST. English puts the head noun at
        # the end of a noun phrase, so "Retired royal guard captains" cut from
        # the front offers "Retired royal guard" - the modifiers, without the
        # thing being modified. The check needs the noun.
        parts = parts[-3:]
    subj = " ".join(parts)
    # Recover the manuscript's own capitalisation: `structure` normalises.
    # Recover the manuscript's own capitalisation: `structure` normalises
    # to lowercase, and the entity should be named the way it is written.
    pat = r"\s+".join(re.escape(w) for w in parts)
    m = re.search(pat, text, re.I)
    name = (m.group(0) if m else subj).strip(",.;:'" + chr(34) + "()")
    if not (2 < len(name) <= 40):
        return "", ""
    # DOUBT, NOT A VERDICT. "The woman was born a slave" points at Hope and
    # "The Church warns against mutations" names an institution - and the
    # difference is semantic, so it is asked rather than decided here.
    if doubt is True:
        doubt = ("used as “the {}”, which may just be a way of referring "
                 "to something already named".format(name))
    return name, (doubt or "")


_SENTENCE_TAG = re.compile(
    r"\s*[\(\[]\s*sentences?\s*([0-9]+)(?:\s*[-–,]\s*([0-9]+))?\s*[\)\]]\s*[.]?\s*$",
    re.I)


# Characters that can only be JSON scaffolding on the outside of a claim.
# A statement never legitimately opens or closes with a quote mark, a bracket
# or a comma, so anything in this set at either end is punctuation that leaked
# out of the reply rather than words the model meant.
_SCAFFOLD = " \t\r\n\"'`[],"



def clean_statement(text: str) -> str:
    """Strip JSON scaffolding that leaked into a claim's text.

    WHERE THIS COMES FROM. `ai._extract_json` repairs a malformed reply by
    escaping the quote that ended a string and re-parsing, up to 300 times.
    That was built for long `article_html` prose containing unescaped
    quotations, where it is right. On a facts reply with a missing comma
    between array elements it does something worse than failing: it produces
    a reply that PARSES, with the previous element's closing quote, the
    newline and the next element's opening quote absorbed into the front of
    the following string. On one real five-chapter run that put raw JSON into
    8 of 38 claims, all of them consecutive - one bad reply, every claim from
    it marked:

        '"' + chr(10) + '    "Monsters have no legacy skills but can upgrade'

    The damage is a PREFIX, so stripping recovers the claim whole. A repair
    that had merged two claims into one string could not be recovered here,
    which is why `intake` refuses that case rather than guessing at it.
    """
    return (text or "").strip(_SCAFFOLD)


# The field a bare string fills, per kind. A reply is allowed to answer with a
# list of strings instead of a list of objects, and one of them has to be the
# text.
_BARE_FIELD = {"entities": "name", "facts": "statement",
               "events": "description", "threads": "description",
               "relationships": "note"}


def _as_items(kind: str, items) -> list:
    """Model output as a list of dicts, whatever shape it arrived in.

    A REPLY MAY BE A LIST OF STRINGS. The facts branch has coerced this since
    the unconstrained retry was added - "a retry drops the grammar, and
    without it the model returns facts as plain strings" - and the other four
    branches did not, so each of them called `.get` on a `str` and took the
    whole run down with an AttributeError.

    THIS KILLED HIS FIRST OVERNIGHT RUN, on the events call, at chapter one.
    The `Everything` profile sets granularity to 1, so every kind now gets its
    own call and its own chance to answer in the cheaper shape - a fault that
    was reachable before and became likely the moment coverage was the point.

    A bare string is still usable: it is the claim, with no citation and no
    subject named. Both are recoverable downstream by machinery that already
    exists, which is exactly the trade the facts branch already makes.
    """
    field = _BARE_FIELD.get(kind, "statement")
    out = []
    for it in items:
        if isinstance(it, dict):
            # A FIELD MAY BE THE WHOLE ITEM AGAIN. Gemma E4B's tic on the
            # unconstrained facts call (2026-09-06, his first E4B scan):
            # {"entity": X, "statement": {"statement": "...", "sentence": N,
            # ...}} - the real fact one level down. That is a repair, not a
            # guess: the nested dict's fields lift into the item, outer
            # values winning where both name one.
            nested = it.get(field)
            if isinstance(nested, dict) and isinstance(nested.get(field), str):
                it = {**nested, **{k: v for k, v in it.items() if k != field}}
            # And a field that is STILL not a string is emptied rather than
            # carried: the door refuses that row as "no statement", where a
            # dict here took the whole run down with an AttributeError.
            bad = it.get(field)
            if bad is not None and not isinstance(bad, str):
                it = {**it, field: ""}
            out.append(it)
        elif isinstance(it, str) and it.strip():
            out.append({field: it.strip(), "sentence": None})
        # anything else - a number, a nested list - names nothing and is
        # dropped rather than guessed at.
    return out


def _cited_in_text(statement: str) -> tuple[str, list[int]]:
    """`(statement without the tag, sentence numbers)`.

    THE UNCONSTRAINED CALL PUTS THE CITATION IN THE PROSE. With no schema
    forcing a `sentence` field, the model writes it into the sentence itself:
    "...making older monsters more powerful (sentence 38-39)." Eight of
    thirty-seven facts on one run carried one.

    It is not noise, it is the citation - so it is taken out of the claim and
    USED, rather than left in the text of a wiki article.
    """
    if not isinstance(statement, str):
        # A dict or a number is not a claim. Empty means the door refuses
        # the row as "no statement" - one row lost, never the run.
        return "", []
    text = statement.strip()
    m = _SENTENCE_TAG.search(text)
    if not m:
        return text, []
    first = int(m.group(1))
    last = int(m.group(2)) if m.group(2) else first
    if last < first or last - first > 6:      # a range that wide is a guess
        last = first
    cleaned = text[:m.start()].rstrip()
    if cleaned and not cleaned.endswith((".", "!", "?", "”", '"')):
        cleaned += "."
    return cleaned, list(range(first, last + 1))


_SAID_TAG = re.compile(
    r"[\s,;:(\[-]*\bsaid[_\s]*by[_\s:]*([A-Za-z][A-Za-z' .-]{0,40}?)[\s.)\]]*$",
    re.I)
_SAID_PROSE = re.compile(r"\b(?:was|is|were|are|be|been|being)\s*$", re.I)


def _said_in_text(statement: str) -> tuple[str, str]:
    """`(statement without the tag, who it named)`.

    THE UNCONSTRAINED CALL WRITES ITS ATTRIBUTION INTO THE PROSE, exactly as
    it does the citation: "He desires a harem of Monster Girls said_by
    narrator." (E4B, his first scan, 2026-09-07). The same rule as
    `_cited_in_text`: it is not noise, it is the answer - taken out of the
    claim and USED, never left in the text of a wiki article.

    "The vow was said by Timothy" is PROSE, not packaging: an auxiliary verb
    before `said` keeps the sentence whole. `said_by` with an underscore is
    always the field's name leaking, whatever precedes it.
    """
    text = statement or ""
    m = _SAID_TAG.search(text)
    if not m:
        return text, ""
    lead = text[:m.start()]
    if "_" not in m.group(0) and _SAID_PROSE.search(lead):
        return text, ""
    cleaned = lead.rstrip()
    if cleaned and not cleaned.endswith((".", "!", "?", "”", '"')):
        cleaned += "."
    return cleaned, m.group(1).strip()


def _subject_of(con, world_id: int, statement: str) -> str:
    """Which known entity a bare claim is about, by its opening words.

    Needed because a retry drops the grammar and the model then answers with
    strings - no `entity` field at all. The subject is almost always the first
    thing said, so the longest roster name the claim STARTS with wins; the
    longest, so "King Oldsman" beats a world that also knows a "King".
    """
    text = (statement or "").strip().lower()
    if not text:
        return ""
    best = ""
    for r in con.execute("SELECT name FROM entities WHERE world_id=?",
                         (world_id,)).fetchall():
        n = (r["name"] or "").strip()
        if n and text.startswith(n.lower()) and len(n) > len(best):
            best = n
    return best


def _split_claims(name: str, statement: str) -> list[str]:
    """One statement in, one claim per sentence out.

    HIS RULING, 2026-08-30: *"the information present in those long spiels WAS
    good, it should just be split into individual facts"*. The model, handed a
    call of its own for facts and an empty array to fill, writes paragraphs -
    and the content is right, it is the SHAPE that is wrong. Refusing them
    threw away good work; splitting keeps it and makes each piece something
    that can be cited, deduplicated, ruled on and corrected on its own.

    Each piece gets its subject back, because a sentence lifted out of a
    paragraph usually opens with a pronoun that meant something only in place.
    `intake` then re-anchors each one to the sentence that actually backs it,
    which is what `anchors.relocate` was already for.
    """
    from . import nlp
    # SCAFFOLDING COMES OFF BEFORE ANYTHING ELSE READS IT. Every fact the
    # pipeline files passes through here, so this is the one funnel where a
    # leaked quote can be taken off once rather than guarded against in five
    # places downstream.
    text = clean_statement(statement)
    if not text:
        return []
    spans = nlp.split(text)
    if len(spans) <= 1:
        return [_whole_sentence(name, text)]
    out = []
    for start, end in spans[:SPLIT_CAP]:
        piece = text[start:end].strip()
        if len(piece) < 12:                  # not a claim, a fragment
            continue
        first, _, rest = piece.partition(" ")
        lead = first.strip(",").lower()
        if lead in _LEADING and rest and name:
            piece = f"{name}{_LEADING[lead]} {rest}"
        out.append(_whole_sentence(name, clean_statement(piece)))
    return out


def _whole_sentence(name: str, statement: str) -> str:
    """Give a fact back its subject.

    Small models answer the `entity` field and then write the predicate alone
    - "is a peasant from Starton village" - and the record stored the
    fragment. Worse than ugly: `nlp.structure` then found no subject, so every
    fact in the first real run landed with `subj` EMPTY and the triple was a
    predicate hanging in the air.

    The ask now says to write a whole sentence. This is the half that does not
    depend on the model having listened.
    """
    s = (statement or "").strip()
    n = (name or "").strip()
    if not s or not n:
        return s
    if s.lower().startswith(n.lower()):
        return s                      # already names itself
    if not s[:1].islower():
        return s                      # starts with SOME subject; leave it
    return f"{n} {s}"


BUILT_IN_TYPES = ("character", "species", "location", "faction",
                  "concept", "item")


def allowed_types(con, world_id: int) -> list[str]:
    """The world's entity vocabulary: the built-in kinds it has switched on,
    plus its own."""
    from . import db
    off = db.kinds_off(con, world_id)
    return [t for t in BUILT_IN_TYPES if t not in off] + [r["key"] for r in con.execute(
        "SELECT key FROM entity_types WHERE world_id=? ORDER BY key",
        (world_id,)).fetchall()]


def custom_types(con, world_id: int) -> list[tuple]:
    """`[(key, label)]` of the kinds this world invented for itself.

    THE WORLD'S OWN VOCABULARY IS NOT A FOOTNOTE. Monster Girls has `skill`
    and 38 entities filed under it, and every prompt that named the five
    built-in kinds and stopped there taught the model that a skill is a
    `concept` - which is where they had all been going. A custom kind is
    offered in the enum by `allowed_types`; being ALLOWED and being EXPLAINED
    are different things, and a weak model needs the second.
    """
    return [(r["key"], r["label"] or r["key"]) for r in con.execute(
        "SELECT key, label FROM entity_types WHERE world_id=? ORDER BY key",
        (world_id,)).fetchall()]


def _typed_schema(schema: dict, types: list[str]) -> dict:
    """`entities.type` as an ENUM, and REQUIRED.

    It was a free `string` and optional, so a constrained decoder was entitled
    to leave it out - and `(type or "concept")` then made every omission a
    concept. Twenty-nine entities in a row, protagonists and villages alike,
    all filed as concepts, and nothing anywhere said so. The old pipeline
    named the vocabulary in its prompt AND checked the answer against it; the
    rebuild did neither.

    Asking nicely is not a constraint. Where the backend can constrain
    decoding this makes the wrong answer unrepresentable, and `scan_chapter`
    still checks what comes back for the backends that cannot.
    """
    out = json.loads(json.dumps(schema))          # never mutate the constant
    for holder in (out.get("properties") or {}).values():
        item = holder.get("items") or {}
        props = item.get("properties") or {}
        if "type" in props and "name" in props:
            props["type"] = {"type": "string", "enum": list(types)}
            req = item.setdefault("required", [])
            if "type" not in req:
                req.append("type")
    return out


def _legacy_helpers():
    """Three pure read helpers that still live in the old module.

    `relevant_notes`, `shared_name_variants` and the chapter-window pair are
    queries against the SHARED schema, not pipeline steps - they are exactly
    the parts of `extraction.py` worth keeping when the rest of it retires,
    and copying their subtleties here to avoid one import would mean
    maintaining two versions of the Julia problem. Imported lazily so this
    module does not drag the old pipeline in at import time.
    """
    from . import extraction
    return extraction


def _ch_label(con, chapter_id) -> str:
    """"Ch 12" for a chapter id, for a prompt line that has to name one."""
    row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                      (chapter_id,)).fetchone()
    return f"Ch {row['ordinal']}" if row else "an earlier chapter"


# HOW MANY OPEN THREADS A CHAPTER IS SHOWN, and why it is split in half.
#
# The list does two jobs: it stops the model re-raising a question already on
# the record, and - where `thread_close` asks for ids - it is the only way a
# chapter can say which question it just answered. Those two jobs want
# opposite ends of the list. A duplicate is most likely of something raised
# recently; a PAYOFF is most likely of something raised long ago.
#
# It was `ORDER BY id DESC LIMIT 60` serving both, so from chapter 14 of his
# run onward the oldest threads were invisible and the chapter close never
# fired once in 48 chapters. Half and half, at 0.3.0's own budget of 80.
#
# A BOOK CAN STILL OUTGROW IT, and that is what the end-of-run payoff pass is
# for: it reads every open thread rather than a window of them.
OPEN_THREAD_WINDOW = 80


def build_prompt(con, source_kind, source_id, world_id, kinds,
                 res=None, only: set | None = None,
                 asks: bool = True) -> tuple[str, dict]:
    body = numbered(con, source_kind, source_id, only=only)
    text = anchors.source_text(con, source_kind, source_id)
    known = roster(con, world_id, text)
    types = allowed_types(con, world_id)
    dial = (lambda n, d: (res.get(n, d) if res is not None else d))
    # THE WINDOWS THEMSELVES ARE ALWAYS COMPUTED, whatever the dial says: the
    # disambiguation block below is unconditional and reads them for its cues,
    # and an entity outside its active life must never claim a shared name.
    # `entity_windows` gates only the ROSTER LINE's own label.
    show_windows = dial("entity_windows", "on") == "on"
    chapter_id = source_id if source_kind == "chapter" else None
    ext = _legacy_helpers()

    # THE ENTITY'S ACTIVE LIFE. The rebuilt schema promises in a comment that
    # nothing outside debut..retired attributes anything here; this is the
    # half that tells the model, and `intake` is the half that enforces it.
    windows = {}
    if chapter_id:
        rows = {r["id"]: r for r in con.execute(
            "SELECT id, debut_chapter, retired_after_chapter FROM entities "
            "WHERE world_id=? AND (retired_after_chapter IS NOT NULL "
            "OR debut_chapter IS NOT NULL)", (world_id,)).fetchall()}
        if rows:
            pos = ext.chapter_positions(con, world_id)
            for eid, row in rows.items():
                if ext.outside_window(pos, row, chapter_id):
                    windows[eid] = ("not yet in the story"
                                    if ext.before_debut(
                                        pos, row["debut_chapter"], chapter_id)
                                    else "retired before this chapter")
    parts = [HEADER]
    # EVERYTHING PER-KIND GOES AFTER THE CHAPTER (plan 5.1.2). The six calls
    # of one chapter share a prefix - the header, the roster, the notes, the
    # disambiguation block, the allowed types and the chapter itself - and a
    # backend holding a KV cache re-evaluates only what CHANGES after the
    # longest common prefix. Anything specific to one kind sitting ABOVE the
    # chapter moves the divergence point to the top and throws the whole
    # prompt away five times per chapter.
    #
    # MEASURED ON HIS OWN MACHINE, 2026-09-02, qwen3:14b-q4_K_M on Ollama —
    # three calls sharing a 3,036-token prefix:
    #
    #   prefix first (this ordering)    0.97s -> 0.04s -> 0.02s
    #   per-kind block first (before)   0.91s -> 0.92s -> 0.90s
    #
    # So the cache holds completely one way and not at all the other. The
    # saving is about 0.9 s per cached call at 3k tokens, five cached calls a
    # chapter, forty-eight chapters — four to six minutes of a run, not the
    # sixteen to thirty-two the plan estimated from 4-8s per prompt. The
    # estimate was high; the mechanism is exactly as described.
    #
    # `after` is the same content, emitted below the chapter. It also sits
    # where the ask does, which is where the sweeps learned instructions
    # actually get followed.
    after: list = []
    if known:
        parts.append(
            "Entities already known to be present. MATCH THESE BEFORE "
            "INVENTING NEW ONES - report an existing entity under the exact "
            "name given here, never a variant of it:" + NL + NL.join(
                f"  - {e['name']} ({e['type']}"
                + (f"; also called {', '.join(e['aliases'])}"
                   if e["aliases"] else "")
                + ")" + (f": {e['summary'][:140]}" if e["summary"] else "")
                + (f" [{windows[e['id']]} - NEVER attribute anything in this "
                   "chapter to it; the name belongs to whoever else holds it]"
                   if e["id"] in windows and show_windows else "")
                for e in known))

    # HIS OWN RULINGS. A note written to stop a misreading cannot stop it if
    # the model never sees it - and the rebuild was not showing them at all.
    notes = ext.relevant_notes(con, known)
    if notes:
        parts.append(
            "Notes the author has written about these entities. They reflect "
            "author intent: do not contradict them, and do not report a "
            "contradiction they already explain:" + NL + NL.join(
                f"  - [{n['type']}] {n['body'][:200]}" for n in notes))

    # Free: Python pre-scans for recurring capitalised names the roster does
    # not know, so the model confirms candidates rather than hunting.
    #
    # THE CENSUS FIRST, when there is one (plan 4.1). It counted this name
    # across the WHOLE book rather than this chapter, so it can say how often
    # it is used and where it first turns up - which is the difference between
    # a 14B model meeting `Pinklia` cold in chapter 39 and meeting it as a
    # character with 53 uses behind it. `new_entity_candidates` stays as the
    # fallback for a world with no census yet: this replaces the block, it
    # does not retire the function.
    if "entities" in kinds:
        from . import census as _census
        counted = _census.for_text(con, world_id, text)
        if counted:
            lines = []
            for c in counted:
                bits = [f"{c['uses']} uses in the book"]
                if c["first"]:
                    bits.append(f"first appears Ch {c['first']}")
                if c["ruling"] != "entity":
                    bits.append("not yet ruled")
                lines.append(f"  - {c['name']}"
                             + (f" ({c['kind']})" if c["kind"] else "")
                             + " — " + ", ".join(bits))
            after.append(
                "Names the manuscript uses here that are not yet on the "
                "record. Python counted every one of them across the whole "
                "book before this run. Report the ones this chapter is "
                "actually about, under the name given here; ignore the rest:"
                + NL + NL.join(lines))
        else:
            cands = candidates.new_entity_candidates(
                text, {a for e in known for a in [e["name"], *e["aliases"]]})
            if cands:
                after.append(
                    "Names that recur here and match nothing on record. "
                    "Confirm and type the ones that are real entities; "
                    "ignore the rest: " + ", ".join(cands[:40]))

    # THE JULIA PROBLEM. One name, several entities - without this the model
    # cannot even know there is a choice to make.
    #
    # UNCONDITIONAL AT EVERY LEVEL, his ruling of 2026-08-31. It was behind
    # the `disambiguate` dial, and a profile with it off could not tell two
    # entities sharing a name apart at all - which is not a cheaper answer,
    # it is a wrong one attributed with confidence. The dial survives in
    # `matrix` for the profiles that still name it; nothing reads it here.
    #
    # THE CUES ARE THE OLD PIPELINE'S, restored the same day. The rebuild sent
    # clarifier and summary only, and dropped the three that actually settle a
    # shared name: the author's own disambiguation notes, when each entity
    # enters the story, and when it leaves it.
    shared = ext.shared_name_variants(
        con, world_id, text, exclude_ids=set(windows))
    for disp, variants in shared.items():
        primary = next((v for v in variants if v["is_primary"]), variants[0])
        lines = []
        for v in variants:
            # HIS RULING FIRST. A note written to settle exactly this name
            # outranks whatever the summary happens to say.
            notes_for = [n["body"] for n in con.execute(
                "SELECT body FROM notes WHERE target_kind='entity' AND "
                "target_id=? AND type='disambiguation'", (v["id"],))]
            window = []
            # The author's own debut ruling wins over the observed one.
            if v["debut_chapter"]:
                window.append(f"first appears {_ch_label(con, v['debut_chapter'])} "
                              "(author-set)")
            else:
                seen = con.execute(
                    "SELECT MIN(c.ordinal) o FROM mentions m JOIN chapters c "
                    "ON m.chapter_id=c.id WHERE m.entity_id=?",
                    (v["id"],)).fetchone()
                if seen and seen["o"] is not None:
                    window.append(f"first appears Ch {seen['o']}")
            if v["retired_after_chapter"]:
                window.append(
                    f"retired after {_ch_label(con, v['retired_after_chapter'])}")
            if v.get("situational"):
                window.append("situational - theirs only when context says so")
            cues = ("; ".join(notes_for)
                    or "; ".join(c for c in (v["clarifier"], v["summary"]) if c)
                    or "no cues recorded")
            lines.append(f"  - {v['name']}"
                         + (f" ({'; '.join(window)})" if window else "")
                         + f": {cues}")
        parts.append(
            f'DISAMBIGUATION: the name "{disp}" may mean any of these '
            "SEPARATE entities. Attribute scene by scene, using the cues "
            "below, the windows given, and the scene's own context. If a "
            "mention is genuinely ambiguous, attribute it to "
            f"{primary['name']} and start the statement with "
            "\"(ambiguous)\":" + NL + NL.join(lines))
    # WHAT THE RECORD ALREADY SAYS. `known_facts` was resolved by every tier
    # from the day the matrix was written and read by NOBODY - so the facts
    # call re-derived the same ground every run and handed the queue
    # restatements to rule on. The old refine pass knew better: its ALREADY
    # RECORDED block told the model to add what is MISSING and to correct what
    # the chapter contradicts.
    #
    #   digest  the opening of each claim, a few per entity - enough to
    #           recognise a restatement, not enough to copy from
    #   full    the claims whole, for a tier that can afford the window
    if "facts" in kinds and known:
        deep = dial("known_facts", "digest") == "full"
        per, width = (20, 400) if deep else (6, 120)
        lines = []
        for e in known:
            rows = [r["statement"] for r in con.execute(
                "SELECT statement FROM facts WHERE entity_id=? AND "
                "status IN ('canon','provisional') ORDER BY id DESC LIMIT ?",
                (e["id"], per))]
            for st in rows:
                st = " ".join((st or "").split())
                lines.append(f"  - {e['name']}: "
                             + (st if len(st) <= width else st[:width] + "…"))
        if lines:
            after.append(
                "Already on record about these entities. Do not report one of "
                "these back in different words - that only makes a duplicate "
                "for the author to rule on. Add what is MISSING, and where "
                "this chapter CONTRADICTS one of them, report the correct "
                "version and say so plainly in the statement:" + NL
                + NL.join(lines[:120]))

    # AND WHAT THIS CHAPTER ALREADY YIELDED AS EVENTS. A fact is what stays
    # true after the chapter ends; an event is what happened in it. That is
    # the distinction the facts call gets wrong most often, and it can only
    # avoid restating an event as a fact if it is shown the events.
    # WHAT THIS CHAPTER ESTABLISHED, for the threads call (his ruling,
    # 2026-09-04: *"phrased in a way to the LLM that it has the facts"*).
    # `_pack` runs events and facts before threads on any profile that gives
    # them their own calls, so both are on the record by now and were simply
    # never shown - and a question the chapter already answered is the
    # commonest thing the door has to refuse.
    if "threads" in kinds and chapter_id:
        found = [r["statement"] for r in con.execute(
            "SELECT f.statement FROM facts f WHERE f.chapter_id=? "
            "ORDER BY f.id LIMIT 40", (chapter_id,))]
        happened = [r["description"] for r in con.execute(
            "SELECT description FROM events WHERE chapter_id=? "
            "ORDER BY id LIMIT 40", (chapter_id,))]
        if found or happened:
            block = ["What this chapter ESTABLISHED. Read these before "
                     "deciding what is still open: a question these already "
                     "answer is not a thread."]
            if found:
                block.append("  Facts:")
                block += [f"    - {' '.join(x.split())[:140]}" for x in found]
            if happened:
                block.append("  Events:")
                block += [f"    - {' '.join(x.split())[:140]}"
                          for x in happened]
            after.append(NL.join(block))

    if "facts" in kinds and chapter_id:
        evs = [r["description"] for r in con.execute(
            "SELECT description FROM events WHERE chapter_id=? "
            "ORDER BY id LIMIT 40", (chapter_id,))]
        if evs:
            after.append(
                "Already recorded as EVENTS from this chapter - things that "
                "HAPPENED. Do not report any of these as a fact; report only "
                "what is still true after the chapter ends:" + NL
                + NL.join(f"  - {' '.join(e.split())[:120]}" for e in evs))

    # THE PER-KIND ASKS GO AFTER THE CHAPTER TOO, and they are the largest
    # per-kind block of all — so leaving them above it would have kept the
    # prefix broken however much else moved. Two things fall out and both are
    # improvements: the six prompts now share every token up to the chapter,
    # and the full instruction sits where the sweeps proved instructions
    # actually get read rather than being summarised there in one line.
    for k in (kinds if asks else ()):
        ask = ASKS[k]
        if k == "facts" and dial("fact_voice", "mechanical") == "model":
            # HIS RULING (plan 6.1): on Everything and Exacting the model
            # chooses the speaker; cheaper profiles take the mechanical
            # attribution, which costs nothing and is right most of the time.
            # Asked for only where it is wanted, so a cheap run does not pay
            # output tokens for a field nothing reads.
            ask += (". Add `said_by` when the claim comes from someone "
                    "SPEAKING or thinking rather than from the narration: "
                    "the roster name of whoever says it, or `narrator`. Do "
                    "not put it in the statement itself - record the truth, "
                    "and let `said_by` carry who vouched for it")
        if k == "entities":
            ask += (". Give every one a `type`, exactly one of: "
                    + ", ".join(types)
                    + ". A person is a character; a KIND of creature is a "
                      "species (the elves, a wyvern - the kind itself, not "
                      "one named member of it); a place is a location; an "
                      "organised group is a faction; a thing is an item. "
                      "`concept` is the last resort, not the default.")
            mine = custom_types(con, world_id)
            if mine:
                # THIS WORLD'S OWN KINDS, AND THEY WIN. Offered `skill`
                # alongside `concept` and told only what a concept is, a model
                # files every skill as a concept - which is exactly what 38 of
                # them did.
                ask += (" This world also keeps its own kinds: "
                        # NOT "a {label}": his label may be plural or
                        # capitalised - "Skills" - and "a Skills" reads like a
                        # mistake the model then has to interpret.
                        + "; ".join(f"`{k2}` (he calls these: {lab})"
                                    for k2, lab in mine)
                        + ". Where one of those fits, it WINS over `concept` "
                          "- they exist because this story needed them.")
        if k == "threads":
            # THE FIGURE THE DOOR WILL ACTUALLY ENFORCE, read from the same
            # dial `intake` reads. The ask used to say "at most 2" while a
            # coverage profile had raised the cap to 6: the prompt was telling
            # the model something untrue about the run it was in, and the two
            # numbers could drift apart for ever without a test noticing.
            # THE SAME FUNCTION THE DOOR USES, so the figure the model is
            # shown is the figure that will be enforced. This block already
            # exists because the two once disagreed.
            cap = intake.thread_cap(con, chapter_id, res)
            # NOT A TARGET. It read "At most N from this chapter" and the
            # model filled it: 22 of his 42 scanned chapters produced
            # EXACTLY the cap, and most chapters of most books plant
            # nothing at all. The ceiling is still true and still enforced;
            # it just stops being the number the model aims at.
            # THE CAP DOES THE SUPPRESSING NOW. Fable's finding: "Most
            # chapters plant NONE" plus a length-derived cap of one to four
            # suppressed twice, and his own framing of the feature is *"a
            # reader asking ANY questions they might have"* - which is the
            # opposite of telling the model most chapters raise none. The
            # ceiling is still stated, because a number the door enforces
            # must never be a number the prompt contradicts.
            ask += (f". At most {cap} from this chapter, and fewer where the "
                    "chapter genuinely leaves less open")
        after.append(f"Report {k}: {ask}")
    # IN-WORLD DATES, at scan time. A DIAL, his ruling of 2026-08-31: some
    # profiles want the marker collected while the chapter is being read;
    # others keep v0.3.0's arrangement, where a dedicated timeline pass is the
    # only thing that ever asks about time. The rebuild asked NOBODY, so 254
    # events carried no date at all and the timeline's flashback handling
    # never fired on anything the new pipeline wrote.
    if "events" in kinds and dial("event_dates", "off") == "on":
        base = None
        story = con.execute(
            "SELECT s.id FROM stories s JOIN works w ON w.story_id=s.id "
            "JOIN chapters c ON c.work_id=w.id WHERE c.id=?",
            (chapter_id,)).fetchone() if chapter_id else None
        if story:
            from . import db as _db
            base = _db.story_time_base(con, story["id"])
        after.append(
            "TIME ANCHOR: in-world time moves steadily forward chapter to "
            "chapter. Give an event an `in_world_date` ONLY when the text "
            "itself states one - an explicit date, a stated offset (\"three "
            "months earlier\"), or a named season or festival. A relative "
            "marker denotes an explicitly framed FLASHBACK and counts back "
            "from this chapter's own present moment"
            + (f"; the clock's day 0 is {base['label']}" if base else "")
            + ". An event in the ordinary forward-moving present gets no "
              "date at all. Never infer one.")

    if "threads" in kinds:
        # BOTH ENDS OF THE LIST, and the reason is measured. See
        # OPEN_THREAD_WINDOW: newest-first alone hid every thread old enough
        # to have been paid off, which is why the chapter close - 0.3.0's own
        # method, wired and resolving correctly - fired zero times in 48
        # chapters.
        #
        # NOT THE RETIRED ONES either. This list also tells the model "do not
        # raise these again", so a thread the reread ruled was never a thread
        # was suppressing the very question the chapter might legitimately
        # raise - 165 of 213 on his record.
        half = OPEN_THREAD_WINDOW // 2
        _q = ("SELECT t.id, t.description FROM threads t "
              "JOIN stories s ON t.story_id = s.id "
              "WHERE s.world_id=? AND t.thread_state='open' "
              "AND t.status != 'obsolete' ORDER BY t.id %s LIMIT ?")
        seen, open_now = set(), []
        for direction in ("ASC", "DESC"):
            for r in con.execute(_q % direction, (world_id, half)):
                if r["id"] not in seen:
                    seen.add(r["id"])
                    open_now.append(r)
        open_now.sort(key=lambda r: r["id"])
        if open_now:
            # Without this the model re-raises the same question every chapter
            # and the queue fills with one thread worded five ways. The old
            # pipeline said so; the rebuild forgot to.
            #
            # WITH IDS where `thread_close` asks for them. A list without ids
            # can only ever PREVENT a duplicate; naming them is what lets a
            # chapter say which question it just answered - which is how
            # v0.3.0 closed a thread, and why the rebuild closed none.
            #
            # NO IDS, ON ANY PROFILE, since 2026-09-04 - his ruling that the
            # close is its own call. This list has one job now, preventing a
            # duplicate; which of them THIS chapter settles is asked in
            # `close_threads_chapter`, shown only the questions the chapter
            # touches, so the opening call is one job again.
            after.append(
                "Plot threads already open. NEVER open one that duplicates "
                "or overlaps any of these:" + NL + NL.join(
                    f"  - {t['description'][:120]}" for t in open_now))

    tone = (con.execute("SELECT tone FROM worlds WHERE id=?",
                        (world_id,)).fetchone() or {"tone": ""})["tone"]
    if tone:
        # Register changes what a fact MEANS: a death played for comedy is
        # recorded as comedy, not as a bereavement.
        parts.append(f"The work's tone and genre: {tone}. Record register "
                     "where it matters - a comedic scene's facts are comedic, "
                     "including motives and deaths played for laughs.")


    if only is not None:
        # THE MODEL MUST BE TOLD. Shown a chapter with holes and not told why,
        # it reports the holes as gaps in the story - and the old pipeline
        # learned this the same way, which is where the wording comes from.
        parts.append("NOTE: this is only the CHANGED part of a revised "
                     "chapter, and [...] marks what has been left out because "
                     "it has not moved. Extract only from what you see, and "
                     "do not remark on what is missing.")

    parts.append("\n--- CHAPTER ---\n" + body)

    # THE LEAD-IN, then everything that belongs to ONE kind.
    #
    # Everything above competes with the chapter for the model's attention and
    # loses: a rule stated before ten thousand words of prose is ten thousand
    # words from the answer. The sweeps learned that the expensive way — an
    # instruction placed BEFORE the chapter made them answer the standard ask
    # instead, and propose nothing at all on a whole overnight run.
    #
    # It used to be a one-line summary here of a full ask stated above. Now
    # the full ask is HERE, so this line introduces it rather than repeating
    # it, and the six prompts of one chapter share every token up to the
    # chapter text — which is what lets a backend's KV cache hold instead of
    # re-reading a 5k-token prompt five more times.
    if asks and kinds:
        parts.append("Now report, from the chapter above: "
                     + ", ".join(kinds) + ".")
    parts.extend(after)

    if len(kinds) == 1:
        schema = SCHEMAS[kinds[0]]
    else:
        schema = {"type": "object",
                  "properties": {k: SCHEMAS[k]["properties"][k] for k in kinds},
                  "required": list(kinds)}
    if "entities" in kinds:
        schema = _typed_schema(schema, types)
    if "events" in kinds and dial("event_dates", "off") == "on":
        # OPTIONAL, deliberately: `required` here would make a constrained
        # decoder invent a date for every event, which is the failure the
        # entity `type` enum was added to stop, arrived at from the other end.
        schema = json.loads(json.dumps(schema))
        props = schema.get("properties", {})
        if "events" in props:
            props["events"]["items"]["properties"]["in_world_date"] = {
                "type": "string"}
    return "\n\n".join(parts), schema


def index_mentions(con: sqlite3.Connection, world_id: int,
                   chapter_id: int) -> int:
    """Count where each entity actually appears in this chapter. No model.

    Nothing in the new pipeline was doing this, and the absence was invisible
    until the instrument reported every fact as MISFILED - the misfiling check
    asks "is this entity mentioned in the chapter it cites", and with an empty
    `mentions` table the answer is always no.

    Situational aliases are excluded on purpose, the same way the old indexer
    excludes them: "Dad" and "the misses" steer extraction through
    disambiguation but must never inflate a raw count.
    """
    # ONE COUNTING RULE. This had its own - every alias summed separately,
    # case-sensitive throughout, obsolete entities and all - so a scan and a
    # reindex counted the same passage differently, and an entity could sit
    # either side of an article cutoff depending on which ran last.
    from . import mentions
    return mentions.reindex_chapter(con, world_id, chapter_id)


def _sentence_ids(con, source_kind, source_id) -> dict[int, int]:
    return {r["idx"]: r["id"] for r in con.execute(
        "SELECT id, idx FROM sentences WHERE source_kind=? AND source_id=? "
        "AND idx > 0", (source_kind, source_id))}


def tombstoned(con, world_id: int, name: str) -> bool:
    """Did he reject this name, by hand, in this world?

    THE REBUILD HAD NEVER ASKED. `tombstones` is written by the entity queue's
    reject - "it will not be offered again" is what the screen tells him - and
    the word appears NOWHERE in `extract.py` or `intake.py`. Only the legacy
    `extraction._tombstoned` ever read it. So on the rebuilt pipeline the
    promise was simply false: he rejected a name, the next scan proposed it
    again, and the queue he was clearing refilled itself with the thing he had
    just thrown out.

    It is the same shape as `intake.refused_before` for facts, and it belongs
    in the same place: at the door, matched on the NAME, case-insensitively,
    because a name is what he ruled on.
    """
    return con.execute(
        "SELECT 1 FROM tombstones WHERE world_id=? AND kind='entity' "
        "AND value=? COLLATE NOCASE", (world_id, (name or "").strip())
    ).fetchone() is not None


def new_entity(con, world_id: int, name: str, etype: str, *, model="",
               tier="", profile="", run_id=None, say=None,
               by: str = "machine", via: str = "scan") -> int:
    """Create one entity. Its id, or 0 if refused.

    `by` says WHOSE it is, and it is the only thing that differs between the
    two ways an entity comes into being. A machine proposal enters
    `provisional` with `origin='ai'` and waits in the queue to be ruled on; a
    name HE typed into the picker or ruled `worth an entry` on the cast list
    is `canon` with `origin='author'` the moment he presses the button, and
    gets its stub article at once. Plan rule 6: everything about an entity is
    editable without a model call, and needing a scan to reach a chapter
    before his own ruling takes effect is the same waiting in a different coat.

    The CENSUS rules only on `by='machine'`. It says what a SCAN may mint; he
    outranks it, and on the cast list the ruling being applied is usually the
    one he made a second ago. The TOMBSTONE refuses both, because that was
    also him - the way through is to lift it, which the cast list's own
    `worth an entry` ruling does.

    THE ONE DOOR ENTITIES NEVER HAD. Facts, events, relationships, threads and
    aliases all enter through `intake`; entities were inserted directly, from
    EIGHT byte-identical statements scattered through this module - the
    entities branch, the two lore paths, the merge check, the sweeps and the
    book pass. Nothing was wrong with any one of them, and that is exactly the
    problem: there was nowhere to put a rule that applies to all eight, so the
    tombstone check had nowhere to live and the promise the queue makes went
    unkept.

    Refusing here rather than at each caller also means a future rule - a name
    the author locked, a reserved word - has one place to go.
    """
    name = (name or "").strip()
    if not name:
        return 0
    if tombstoned(con, world_id, name):
        instrument.log(con, "rejected", run_id=run_id, task="extract",
                       target_kind="entity",
                       detail=f"“{name}” - he rejected this name before")
        # COMMIT ON THE WAY OUT, as the success path does. `instrument.log`
        # writes and deliberately does not commit - its callers do - so a
        # refusal that returns here leaves an open write transaction, and
        # SQLite holds the WRITE LOCK on the whole database until this
        # connection commits something else. Inside a scan the next chapter
        # hides it; a refusal on its own hangs the next writer anywhere in the
        # app for `busy_timeout` and then fails it. Same shape as findings 12e
        # and 20: the tidy-up placed where it cannot run.
        con.commit()
        if say:
            say(f"    “{name}” not proposed again - you rejected it")
        return 0

    # THE CENSUS, SECOND (plan 4.2). It read the whole book before the scan
    # started and ruled on this name with corpus-wide evidence; one chapter's
    # reply is a narrower view than that. Only a ruling MADE by the model or
    # by him overrides the caller's kind - a mechanical ruling is a count,
    # and a count knows a name is a name, not what kind of thing it is.
    from . import census as _census
    ruled = None if by == "author" else _census.ruling_of(con, world_id, name)
    if ruled is not None:
        if ruled["ruling"] == "alias" and ruled["ruled_owner"]:
            # A MENTION OF ITS OWNER, not a second entity. `Dragons` is the
            # species `Dragon` said in the plural, and the caller wanting an
            # entity id gets the one this name actually means.
            if say:
                owner = con.execute("SELECT name FROM entities WHERE id=?",
                                    (ruled["ruled_owner"],)).fetchone()
                say(f"    “{name}” is another name for "
                    f"“{owner['name'] if owner else 'an entity on record'}” "
                    "- filed there, not created")
            return ruled["ruled_owner"]
        if ruled["ruling"] in ("word", "title", "banished"):
            instrument.log(
                con, "rejected", run_id=run_id, task="extract",
                target_kind="entity",
                detail=f"“{name}” - the census ruled it a {ruled['ruling']} "
                       f"({ruled['ruled_by']})")
            con.commit()
            if say:
                say(f"    “{name}” not created - the census ruled it "
                    f"a {ruled['ruling']}")
            return 0
        if (ruled["ruling"] == "entity" and ruled["ruled_kind"]
                and ruled["ruled_by"] in ("model", "author")
                and ruled["ruled_kind"] in allowed_types(con, world_id)):
            etype = ruled["ruled_kind"]

    mine = by == "author"
    con.execute(
        "INSERT INTO entities (world_id, name, type, status, origin, "
        "model, tier, profile, run_id, via, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (world_id, name, etype,
         "canon" if mine else "provisional", "author" if mine else "ai",
         model, tier, profile, run_id,
         # WHICH PASS MINTED IT. His, from a button, carries no pass at all.
         "" if mine else str(via or "scan")[:20], db_next.now()))
    con.commit()
    eid = _entity_id(con, world_id, name) or 0
    if mine and eid:
        # The shelf counts mentions and the wiki shows a stub, so both are
        # built here rather than left to whichever caller remembers. A
        # machine proposal gets neither until it is approved.
        from . import mentions, pages
        mentions.reindex_world(con, world_id)
        pages.save_page(con, eid, pages.render_stub(con, eid), "stub")
    return eid


def author_entity(con, world_id: int, name: str, etype: str) -> tuple:
    """`(entity_id, error)` — the UI's adapter over the one door.

    `new_entity(by="author")` is where an entity actually comes into being;
    this adds what a SCREEN needs and a scan does not: a tidied name, a kind
    that falls back rather than failing, the id of an existing row instead of
    a refusal, and a sentence saying why when the answer is no.

    The tombstone is checked here as well as inside the door. That is not a
    second rule — the door's check is the guarantee and this one only supplies
    the wording, because "0" is a fine answer for a scan and a useless one for
    a person who has just pressed a button.

    Shared by the picker's inline create and the cast list's `worth an entry`,
    so the two cannot drift on what an entity he made looks like.
    """
    name = " ".join((name or "").split()).strip()
    if not name:
        return 0, "a name is needed"
    if etype not in allowed_types(con, world_id):
        etype = "character"
    have = con.execute(
        "SELECT id FROM entities WHERE world_id=? AND name=? COLLATE NOCASE "
        "AND status != 'obsolete'", (world_id, name)).fetchone()
    if have:
        return have["id"], ""
    if tombstoned(con, world_id, name):
        return 0, (f"“{name}” was deleted with “never recreate” ticked. "
                   "Remove that from Health first.")
    eid = new_entity(con, world_id, name, etype, by="author")
    return (eid, "") if eid else (0, f"“{name}” could not be created.")


def _entity_id(con, world_id: int, name: str) -> int | None:
    name = (name or "").strip()
    if not name:
        return None
    row = con.execute(
        "SELECT e.id FROM entities e WHERE e.world_id=? AND "
        "lower(e.name)=lower(?)", (world_id, name)).fetchone()
    if row:
        return row["id"]
    row = con.execute(
        "SELECT a.entity_id id FROM aliases a JOIN entities e "
        "ON a.entity_id=e.id WHERE e.world_id=? AND lower(a.alias)=lower(?)",
        (world_id, name)).fetchone()
    return row["id"] if row else None


# HOW MANY OPEN QUESTIONS ONE CHAPTER'S CLOSE CALL MAY BE SHOWN. Not an age
# window: the candidates are the questions whose SUBJECT this chapter
# mentions, ranked by how much of it the chapter carries, and this only bites
# on a chapter that touches more than forty of them.
CLOSE_WINDOW = 40

# THE ONE JOB OF THE CLOSE CALL. Stated in the abstract, no worked example,
# like every other ask (his ruling of 2026-09-04).
#
# LOOSE ON PURPOSE, his ruling of 2026-09-04 after run 13: *"it should ask
# the whole chapter - does this chapter answer this question, if so, how? It
# doesn't need to be PERFECTLY cited, just a rough citation can be derived
# mechanically."* The reader who asked the question is asked whether the
# chapter answered it; the line is Python's to find afterwards. Asked for a
# line as well, a 14B picked whichever sentence mentioned the subject and
# wrote the answer to fit it - 70 closes in 43 chapters, every one refused.
CLOSE_ASK = (
    "Plot questions a reader asked earlier in this manuscript, each with its "
    "number. You are that reader. Having read THIS CHAPTER, which of them do "
    "you now know the answer to? For each one, give its number as `id` and "
    "the answer in one sentence as `answer` - a statement of what the book "
    "says, answering the question that was asked rather than describing the "
    "chapter. The chapter does not have to use the question's words, and the "
    "answer may come from what the chapter SHOWS across several lines. Leave "
    "out any question you would still be waiting to find out. Report an "
    "empty list if none of them is answered here. You may also give each "
    "a `sure`: how certain you are, from 0 to 1.")

# THE ID AND THE ANSWER, both required: a close with no answer says a
# question was settled and not what it was settled with. `sentence` is
# optional - the model may point, and where it does the citation is `model`;
# where it does not, `_close_threads` ranks the chapter's lines against the
# ANSWER and labels the pick `rarity`, the word for a guess.
CLOSE_SCHEMA = {
    "type": "object",
    "properties": {"resolved": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"},
                       "answer": {"type": "string"},
                       "sentence": {"type": "integer"},
                       # Optional, recorded, never scored - the same bargain
                       # `judge_citation`'s `sure` makes.
                       "sure": {"type": "number"}},
        "required": ["id", "answer"]}}},
    "required": ["resolved"]}


def closable_threads(con, world_id: int, story_id: int,
                     chapter_id: int) -> list[dict]:
    """`[{id, description, hits}]` - the open questions this chapter could
    settle, because it MENTIONS what they are about.

    RELEVANCE, NOT AGE. The opening call's list was a window of eighty by
    id, half oldest and half newest, so on a long book the middle-aged
    questions were invisible to every chapter - and a question is answered
    by the chapter that talks about its subject, not by the chapter that
    happens to fall inside a window. The subject is DERIVED through
    `retrieval.anchor_entities` (names and aliases; 40 of 40 of his open
    threads resolve, a millisecond each) and matched against the chapter's
    own text, so it works before this chapter's mentions are indexed. A
    question naming nobody falls back to its rarest words.

    Mechanical and free. The model rules on what is listed; nothing here is
    a verdict about the book.
    """
    from . import nlp, retrieval
    text = " ".join(anchors.source_text(con, "chapter", chapter_id).split())
    low = text.lower()
    if not low:
        return []
    forms: dict = {}
    out = []
    for r in con.execute(
            "SELECT id, description FROM threads WHERE story_id=? AND "
            "thread_state='open' AND status != 'obsolete' ORDER BY id",
            (story_id,)):
        desc = " ".join((r["description"] or "").split())
        if not desc:
            continue
        try:
            subjects = retrieval.anchor_entities(con, world_id,
                                                 retrieval.parse(desc))
        except Exception:                                     # noqa: BLE001
            subjects = {}
        hits = 0
        for eid in subjects:
            if eid not in forms:
                named = [x["name"] for x in con.execute(
                    "SELECT name FROM entities WHERE id=?", (eid,))]
                named += [x["alias"] for x in con.execute(
                    "SELECT alias FROM aliases WHERE entity_id=? AND "
                    "status != 'obsolete'", (eid,))]
                forms[eid] = [f.lower() for f in named
                              if f and len(f.strip()) >= 3]
            if any(f in low for f in forms[eid]):
                hits += 1
        if not subjects:
            # NAMING NOBODY THE RECORD KNOWS, so its own content words stand
            # in for a subject. All of them, not the rarest few: the rarest
            # words of a question are precisely the ones a payoff chapter is
            # least likely to repeat, and on his record 0 of 40 open threads
            # reach this branch at all.
            for w in set(nlp.content_words(desc)):
                if len(w) >= 3 and w in low:
                    hits += 1
        if hits:
            out.append({"id": r["id"], "description": desc, "hits": hits})
    out.sort(key=lambda t: (-t["hits"], t["id"]))
    # EVERY candidate, ranked — the CAP IS A PER-CALL BOUND, NOT A CUT
    # (2026-09-04). Measured on his record with every thread open: all 48
    # chapters saturate the old cap and 5 of the 41 true payoff chapters had
    # their answering thread CUT from the list — a bound silently deleting
    # what the model would have ruled on, his standing rule's exact bug
    # class. `close_threads_chapter` chunks these CLOSE_WINDOW at a time
    # instead. (Re-ranking was measured first and did NOT earn its place: an
    # informativeness score moved the true answer 26 better / 11 worse
    # within the list but only 5→4 at the cut, and order inside one call is
    # free anyway.)
    return out


def close_prompt(con, chapter_id: int, *, world_id: int, story_id: int,
                 res, only=None, cands=None) -> tuple[str, dict, list]:
    """`(prompt, schema, candidates)` for one close call. An empty candidate
    list means there is nothing to ask and no call is made.

    THE SAME PREFIX AS THE SIX KIND CALLS. The body is built by
    `build_prompt` with no kinds and no asks, so everything up to the chapter
    text is identical and a backend's cache holds; the list and the ask sit
    below the chapter like every other per-call block.

    `cands` is one CLOSE_WINDOW-sized chunk from the caller; left to None,
    this fetches the ranked candidates and takes the first chunk itself,
    which is what a caller making a single call means.
    """
    if cands is None:
        cands = closable_threads(con, world_id, story_id,
                                 chapter_id)[:CLOSE_WINDOW]
    if not cands:
        return "", CLOSE_SCHEMA, []
    body, _ = build_prompt(con, "chapter", chapter_id, world_id, (),
                           res=res, only=only, asks=False)
    listing = NL.join(f"  [{t['id']}] {t['description'][:160]}"
                      for t in cands)
    return (body + NL + NL + CLOSE_ASK + NL + listing, CLOSE_SCHEMA, cands)


def close_threads_chapter(con, chapter_id: int, *, world_id: int,
                          story_id: int, model: str = "", provider=None,
                          run_id=None, res, ids: dict, say=None,
                          only=None) -> tuple[int, int]:
    """One call: which open questions does this chapter settle? Returns
    `(calls made, threads closed)`.

    HIS RULING, 2026-09-04: the close is its own per-chapter call, replacing
    the `resolved` field that rode inside the threads-opening call - two
    jobs in one call, against his own rule, and a window by age that hid
    every middle-aged question. This call is shown only the questions the
    chapter touches (`closable_threads`), asks one loose thing - does this
    chapter answer it, and how - and hands the answer to `_close_threads`:
    checked as a citation is where the model pointed, a rough citation
    derived where it did not, proposed through the one door. No second
    reading on this path, his ruling. Off, or nothing to ask, it costs
    nothing.
    """
    if str(res.get("thread_close", "off")).lower() not in ("chapter", "both"):
        return 0, 0
    all_cands = closable_threads(con, world_id, story_id, chapter_id)
    if not all_cands:
        if say:
            say("no open question names anything in this chapter; nothing "
                "to close")
        return 0, 0
    # THE CAP BOUNDS A CALL, NEVER THE LIST (2026-09-04). A chapter touching
    # more than CLOSE_WINDOW open questions used to have the tail silently
    # cut — and on his record the cut tail held a TRUE answer in 5 of 41
    # payoff chapters. The overflow now rides in further calls, the
    # `census.rule` shape: free on any chapter under the window, one extra
    # call per forty candidates above it, and no question is ever unaskable
    # because of where it ranked.
    chunks = [all_cands[i:i + CLOSE_WINDOW]
              for i in range(0, len(all_cands), CLOSE_WINDOW)]
    if say:
        say(f"closing: {len(all_cands)} open question(s) this chapter "
            f"touches"
            + (f", {len(chunks)} calls" if len(chunks) > 1 else "")
            + "…", runlog.HEADLINE)
    t0 = time.time()
    calls = closed = 0
    spent = {"input_tokens": 0, "output_tokens": 0}
    for chunk in chunks:
        prompt, schema, cands = close_prompt(
            con, chapter_id, world_id=world_id, story_id=story_id, res=res,
            only=only, cands=chunk)
        calls += 1
        try:
            parsed, _, usage = call.ask(con, "thread-check", prompt,
                                        schema=schema,
                                        model=model, provider=provider,
                                        run_id=run_id, res=res,
                                        chapter_id=chapter_id,
                                        call_kind="thread-close")
        except Exception as e:                                # noqa: BLE001
            if say:
                say(f"a close call did not run ({type(e).__name__}: "
                    f"{str(e)[:90]})", runlog.PROBLEM)
            continue
        for k in spent:
            spent[k] += int((usage or {}).get(k) or 0)
        # ONLY WHAT IT WAS SHOWN. An id outside its own call's list is the
        # model wandering, and `_close_threads` checks story and state on
        # top of this.
        shown = {t["id"] for t in cands}
        resolved = []
        for raw in (parsed.get("resolved") or []) if isinstance(parsed, dict) \
                else []:
            try:
                tid = int(raw.get("id") if isinstance(raw, dict) else raw)
            except (TypeError, ValueError):
                continue
            if tid in shown:
                resolved.append(raw)
        # NO SECOND READING HERE, his ruling of 2026-09-04: the
        # chapter-level judgement stands on its own, and a rough citation is
        # never a reason to refuse it. `payoff_verify` still reads the
        # end-of-run payoff pass, where the model picks lines itself and can
        # be held to them.
        closed += _close_threads(
            con, resolved, world_id=world_id, story_id=story_id,
            chapter_id=chapter_id, run_id=run_id,
            auto=str(res.get("thread_apply", "queue")).lower() == "auto",
            say=say, sentence_ids=ids)
    if say:
        say("close answered in %.1fs — %d of %d settled here%s" % (
            time.time() - t0, closed, len(all_cands), _trace(spent)))
    return calls, closed


def _close_threads(con, resolved, *, world_id: int, story_id: int,
                   chapter_id: int, run_id=None, auto: bool = False,
                   say=None, sentence_ids: dict | None = None) -> int:
    """Propose closing the threads a chapter says it paid off. Returns how many.

    THE ANSWER IS CHECKED, exactly as a citation is: an id must name a thread
    that is OPEN and belongs to THIS story. A model that mis-numbers otherwise
    closes a question from another book, and a thread is the one kind where
    nothing downstream would ever notice.

    A PROPOSAL, and on `thread_apply: auto` one that is accepted the moment it
    is made - his ruling for Everything, *"with the LLM making the judgement
    call"*. It still goes through `authority.resolve`, the same path a click
    takes, so the accepted proposal stays on the record as the account of what
    the model decided on its own. Automatic is not the same as invisible.

    WITH THE ANSWER, AND A ROUGH CITATION (his ruling, 2026-09-04). A
    `resolved` entry is an object - `id`, `answer`, optionally `sentence` -
    and `sentence_ids` maps the prompt's sentence numbers to rows, exactly as
    the threads themselves are cited. Where the model pointed, the payoff is
    cited `model`; where it did not, Python ranks the chapter's lines against
    the ANSWER it gave (the statement, not the question - the question's
    words are the words that ASK it) and labels the pick `rarity`, the word
    for a guess, which `confidence` scores at nothing. A bare integer from an
    unconstrained reply still closes, cited the same way against the
    question.
    """
    if not resolved:
        return 0
    from . import threadcheck
    made = 0
    for raw in resolved if isinstance(resolved, list) else [resolved]:
        entry = raw if isinstance(raw, dict) else {"id": raw}
        try:
            tid = int(entry.get("id"))
        except (TypeError, ValueError):
            continue
        row = con.execute(
            "SELECT id, description FROM threads WHERE id=? AND story_id=? "
            "AND thread_state='open' AND status != 'obsolete'",
            (tid, story_id)).fetchone()
        if not row:
            continue
        if con.execute(
                "SELECT 1 FROM proposals WHERE target_kind='thread' AND "
                "target_id=? AND action='update' AND status='pending'",
                (tid,)).fetchone():
            continue          # already asked; a second card says nothing new
        desc = (row["description"] or "").strip()
        answer = " ".join(str(entry.get("answer") or "").split())
        # THE LINE THE MODEL NAMED, checked as a citation is: it has to be a
        # number the prompt used, and it has to belong to THIS chapter.
        picked, how = None, "rarity"
        sid = (sentence_ids or {}).get(entry.get("sentence"))
        if sid is not None:
            s = con.execute("SELECT id FROM sentences WHERE id=? AND "
                            "source_kind='chapter' AND source_id=?",
                            (sid, chapter_id)).fetchone()
            if s:
                picked, how = s["id"], "model"
        # WHICH LINE OF THIS CHAPTER ANSWERED IT, where the model did not
        # say. Ranked against the ANSWER where there is one: the line that
        # shares the answer's distinctive words is the line that states it,
        # while the line sharing the question's words is the line that
        # asked. Python's best guess, labelled as one: `rarity` means exactly
        # that and `confidence` scores it at nothing, which is the honest
        # weight for a pointer nobody read. Worth having anyway - a card that
        # shows the line it thinks answered the question is one he can rule
        # on at a glance, and a wrong guess costs a glance.
        if picked is None:
            ranked = []
            for text in (answer, desc):
                if text:
                    ranked = anchors.rank(con, "chapter", chapter_id, text, k=1)
                if ranked:
                    break
            if ranked:
                picked = ranked[0][0]
        # THE STATED CERTAINTY travels with the close AND into the
        # instrument - recorded, never scored (see `_self_reports`).
        try:
            sure = max(0.0, min(1.0, float(entry.get("sure"))))
        except (TypeError, ValueError):
            sure = None
        if sure is not None:
            instrument.log(con, "self_report", run_id=run_id,
                           task="thread-check",
                           target_kind="thread", target_id=tid,
                           detail=f"thread-close: {desc[:80]}", value=sure)
        payload = {"thread_state": "paid_off",
                   "resolved_chapter": chapter_id,
                   "payoff_sentence": picked,
                   "payoff_cited_by": how,
                   "answer": answer}
        if sure is not None:
            payload["sure"] = sure
        threadcheck._settle(con, threadcheck._propose(
            con, world_id, tid, "update", json.dumps(payload),
            (answer or "the chapter that answers it says so"), run_id), auto)
        made += 1
    if made:
        con.commit()
        if say:
            say(f"    {made} thread(s) "
                + ("closed by this chapter" if auto
                   else "proposed closed by this chapter"))
    return made


def _resume_from(con, chapter_id: int) -> set:
    """Kinds already answered for this chapter's CURRENT text.

    Keyed on the text rather than the run: a chapter he edited since the stop
    is a different chapter, and resuming into it would file fresh answers
    against prose that has moved. `content_hash` is what says so, and it is
    the same test `scan` already uses to decide a chapter was revised.
    """
    row = con.execute("SELECT content_hash FROM chapters WHERE id=?",
                      (chapter_id,)).fetchone()
    now_hash = (row["content_hash"] if row else "") or ""
    rows = con.execute(
        "SELECT kinds_done, text_hash FROM chapter_progress WHERE "
        "chapter_id=? AND state='partial'", (chapter_id,)).fetchall()
    done: set = set()
    for r in rows:
        if (r["text_hash"] or "") != now_hash:
            continue
        done |= {k for k in (r["kinds_done"] or "").split(",") if k}
    return done


def _mark_done(con, chapter_id: int, run_id, kind: str) -> None:
    """One kind answered. Written as it lands rather than at the end, because
    the end is exactly what a stop does not reach."""
    if not chapter_id:
        return
    row = con.execute("SELECT content_hash FROM chapters WHERE id=?",
                      (chapter_id,)).fetchone()
    now_hash = (row["content_hash"] if row else "") or ""
    cur = con.execute(
        "SELECT kinds_done FROM chapter_progress WHERE chapter_id=? AND "
        "run_id=?", (chapter_id, run_id or 0)).fetchone()
    have = {k for k in ((cur["kinds_done"] if cur else "") or "").split(",")
            if k}
    have.add(kind)
    con.execute(
        "INSERT INTO chapter_progress (chapter_id, run_id, kinds_done, state, "
        "text_hash, updated_at) VALUES (?,?,?,'partial',?,?) "
        "ON CONFLICT(chapter_id, run_id) DO UPDATE SET "
        "kinds_done=excluded.kinds_done, text_hash=excluded.text_hash, "
        "updated_at=excluded.updated_at",
        (chapter_id, run_id or 0, ",".join(sorted(have)), now_hash,
         db_next.now()))
    con.commit()


def _mark_chapter_done(con, chapter_id: int, run_id) -> None:
    """The chapter finished. `done` rows are not resumed from — there is
    nothing left to resume — and they are what tells a later reader that this
    chapter was read whole rather than abandoned."""
    if not chapter_id:
        return
    con.execute(
        "UPDATE chapter_progress SET state='done', updated_at=? WHERE "
        "chapter_id=? AND run_id=?", (db_next.now(), chapter_id, run_id or 0))
    con.commit()


def _no_threads(res) -> bool:
    """Does this resolution switch plot questions off for the read."""
    try:
        return int(res.get("thread_cap", 1)) <= 0
    except (TypeError, ValueError):
        return False


def scan_chapter(con: sqlite3.Connection, chapter_id: int, *, world_id: int,
                 story_id: int, model: str = "", provider=None,
                 run_id: int | None = None, say=None,
                 only: set | None = None, kinds: tuple | None = None,
                 **resolve_kw) -> dict:
    """Read one chapter. Returns what the door admitted, per kind.

    Every model reply goes to `intake`, never to the record directly - so the
    guarantees live in one place and this module cannot accidentally bypass
    them.

    `say(msg)` narrates. A chapter takes MINUTES on a local 24B, and a bar
    that says "0 of 1 done" for two minutes tells him nothing about where the
    time went - which is the one thing he needs to see a bottleneck. Every
    line here is a real step with what it cost.
    """
    def _say(msg: str, level: str = runlog.DETAIL) -> None:
        """DETAIL unless a line says otherwise. Everything a chapter narrates
        about its own calls is diagnosis, not narration - see `runlog`."""
        if say:
            say(msg, level)

    res = matrix.resolve(con, "extract", model=model, **resolve_kw)
    ids = _sentence_ids(con, "chapter", chapter_id)
    report: dict = {"tier": res.tier, "calls": 0, "kinds": {}}

    # WHAT THE LATE TYPE CHECK NEEDS TO KNOW (plan 4.4). The high-water mark
    # is an id rather than a clock: exact, free, and only expressible at all
    # because `new_entity` is the ONE door every path goes through, so
    # "created during this chapter, however it got here" is a comparison
    # rather than a list somebody has to remember to append to.
    _high_water = (con.execute(
        "SELECT COALESCE(MAX(id), 0) m FROM entities WHERE world_id=?",
        (world_id,)).fetchone()["m"])
    _doubted: set = set()      # ends a tie could not place: a kind to re-ask
    _asked_types: set = set()  # names the in-line check already put to it

    # A profile that bought the cheap run keeps facts in with the rest: one
    # fewer call per chapter, at the cost described on SOLO.
    solo = SOLO if res.get("facts_alone", "on") == "on" else ("entities",)
    # WHICH KINDS THIS READ IS FOR. All six unless a caller says otherwise -
    # `reread` asks for one at a time, which is what makes re-reading a kind
    # across the book one call a chapter instead of six. An unknown name is
    # dropped rather than raising: `KINDS` is the vocabulary and a caller
    # outside it is asking for something that does not exist.
    want = tuple(k for k in KINDS if k in set(kinds)) if kinds else KINDS
    # THREADS ARE OUTSIDE THE STANDARD WIKI BUILD (2026-12-19). A profile
    # whose `thread_cap` is 0 neither opens nor closes plot questions while
    # reading a chapter: no call is made for them. A caller that names
    # `threads` itself still gets them, which is what the author tools do.
    if not kinds and _no_threads(res):
        want = tuple(k for k in want if k != "threads")
    if not want:
        return {}
    packs = list(_pack(want, res.get("granularity", 3), solo=solo))
    _say(f"{len(ids)} sentences · tier {res.tier} · {len(packs)} call"
         f"{'' if len(packs) == 1 else 's'} to make"
         f" · granularity {res.get('granularity')}"
         f" · facts_alone {res.get('facts_alone')}"
         f" · fact_wording {res.get('fact_wording')}"
         f" · quote_gate {res.get('quote_gate')}")

    # WHERE A STOPPED CHAPTER GOT TO (plan 5.3). `chapter_progress` was
    # created in P1 and written by nothing: a stop threw away the whole
    # chapter's remaining work AND re-asked the kinds it had already answered
    # on the next scan, so stopping cost twice - once in what was lost and
    # once in what was paid for again.
    #
    # A kind already done for THIS chapter's current text is not re-asked. The
    # text is the key, not the run: a chapter he edited since the stop is a
    # different chapter, and resuming into it would file new answers against
    # old prose.
    done_kinds = _resume_from(con, chapter_id)
    if done_kinds:
        _say(f"resuming: {', '.join(sorted(done_kinds))} already answered for "
             "this chapter, so they are not asked again", runlog.HEADLINE)
        packs = [[k for k in g if k not in done_kinds] for g in packs]
        packs = [g for g in packs if g]

    for group in packs:
        if "threads" in group:
            # THE CLOSE HAS ITS OWN CALL (his ruling, 2026-09-04), made
            # BEFORE the opening call so a question this chapter settles is
            # off the open list before the model is asked what is still
            # open. Free when no open question names anything in the chapter.
            _made, _closed = close_threads_chapter(
                con, chapter_id, world_id=world_id, story_id=story_id,
                model=model, provider=provider, run_id=run_id, res=res,
                ids=ids, say=_say, only=only)
            report["calls"] += _made
            if _closed:
                report["threads_closed"] = (report.get("threads_closed", 0)
                                            + _closed)
        prompt, schema = build_prompt(con, "chapter", chapter_id, world_id,
                                      group, res=res, only=only)
        report["calls"] += 1
        _say(f"asking for {', '.join(group)} "
             f"(~{len(prompt) // 4:,} tokens of prompt)…")
        t0 = time.time()
        # THE FACTS CALL GOES UNCONSTRAINED FROM THE START. Under a
        # JSON-Schema grammar it answered `{"facts": []}` in fourteen tokens
        # on five chapters out of five, and the unconstrained retry then
        # succeeded on its first attempt every one of those five times. The
        # constrained call was not a safety net, it was nineteen wasted
        # seconds a run. The schema still VALIDATES the reply - it just stops
        # dictating the cheapest way to satisfy it.
        #
        # Not single-kind calls in general: `entities` is also alone and has
        # never once come back empty. It is facts specifically.
        constrain = group != ("facts",)
        parsed, _, usage = call.ask(con, "extract", prompt, schema=schema,
                                    model=model, provider=provider,
                                    run_id=run_id, res=res,
                                    constrain=constrain,
                                    chapter_id=chapter_id,
                                    call_kind="+".join(group))
        got = {k: len(parsed.get(k) or []) for k in group}
        _say("answered in %.1fs — %s%s" % (
            time.time() - t0,
            ", ".join(f"{n} {k}" for k, n in got.items()),
            _trace(usage)))
        # AN EMPTY ANSWER TO A FULL CHAPTER IS NOT A FINDING. Under constrained
        # decoding the cheapest valid completion is every array empty, and a
        # model that has given up returns exactly that - on a real run two
        # 80-sentence chapters came back in 4.7s and 8.9s with nothing in any
        # kind, beside a 28s reply that found eleven events in the next one.
        # Reported as "nothing admitted", it read as though the chapters held
        # nothing. It is a refusal shape, and it should be said out loud.
        # AN EMPTY LIST IS AN ANSWER for threads, aliases and relationships:
        # most chapters open no question and coin no nickname. Run 4 re-asked
        # such replies up to three times and spent a minute a chapter doing
        # it (2026-09-02). Only entities, events and facts on a real chapter
        # are re-asked, ONCE by default (`empty_reask`). The close a chapter
        # makes no longer rides in this reply at all - it has its own call
        # since 2026-09-04 (`close_threads_chapter`), so there is nothing
        # here to keep across a re-ask.
        _worth = (bool(set(group) & {"entities", "events", "facts"})
                  and len(ids) >= 20)
        _retries = {"off": 0, "once": 1}.get(
            str(res.get("empty_reask", "once")).lower(), 1)
        if not any(got.values()) and _worth:
            for attempt in range(_retries):
                _say(f"NOTHING AT ALL from {len(ids)} sentences in "
                     f"{time.time() - t0:.1f}s - asking again "
                     f"({attempt + 1} of {_retries}).")
                _say("   it replied: " + _snippet(usage))
                t1 = time.time()
                report["calls"] += 1
                # UNCONSTRAINED, and resampled: under a grammar an empty reply
                # repeats exactly; a free reply is a fresh attempt. The schema
                # still validates what comes back.
                parsed, _, usage = call.ask(
                    con, "extract", prompt + AGAIN,
                    schema=schema, model=model, provider=provider,
                    run_id=run_id, res=res, constrain=False,
                    sample={"temperature": 0.8, "top_p": 0.95,
                            "seed": (run_id or 7) * 100 + attempt},
                    chapter_id=chapter_id,
                    call_kind="+".join(group) + "-again")
                got = {k: len(parsed.get(k) or []) for k in group}
                _say("re-asked, answered in %.1fs — %s%s" % (
                    time.time() - t1,
                    ", ".join(f"{n} {k}" for k, n in got.items()),
                    _trace(usage)))
                if any(got.values()):
                    break
                t0 = time.time()
        if not any(got.values()) and _worth:
            _say(f"STILL NOTHING from {len(ids)} sentences - the model "
                 "answered the schema without reading it. Worth a rerun.")
            report.setdefault("empty_calls", []).append(list(group))
            instrument.log(con, "empty_answer", run_id=run_id, task="extract",
                           value=len(ids),
                           detail=f"{'+'.join(group)} all empty for "
                                  f"{len(ids)} sentences, after a re-ask")

        for kind in group:
            items = _as_items(kind, parsed.get(kind) or [])
            if kind == "entities":
                made = 0
                fresh: list = []      # names created here, for the type check
                merges: list = []     # containment proposals, for the check
                certain: list = []    # plurals: mechanical, no call, always
                apart = 0             # generational pairs the guard refused
                etypes = allowed_types(con, world_id)
                fell_back = 0
                body = anchors.source_text(con, "chapter", chapter_id)
                common = aliased = 0
                doubts: dict = {}
                types_of: dict = {}
                for it in items:
                    raw = (it.get("name") or "").strip()
                    if _entity_id(con, world_id, raw):
                        continue
                    # A COMMON NOUN IS NOT AN ENTITY.
                    ratio = _common_noun(body, raw)
                    if ratio >= COMMON_NOUN_RATIO:
                        # NOMINATED, not refused. Whether a word the chapter
                        # uses in lower case is also a THING in this world -
                        # "monsters", "elves" - is a semantic question, and
                        # four heuristics in a row each got part of it.
                        doubts[raw] = (f"used lower case in {ratio:.0%} of its "
                                       "appearances here")
                        # Keep the type the model proposed, so a name the
                        # check defends is created as what it was called.
                        types_of[raw] = (it.get("type") or "concept").strip().lower()
                        continue
                    # A VARIANT OF SOMETHING ALREADY HERE MAY BE AN ALIAS -
                    # containment NOMINATES, and the check below rules. It was
                    # applied straight away until 2026-08-31, which folded the
                    # species `Wyvern` into the place `Wyvern cave`.
                    owner, why, rename_to, how = _absorbs(con, world_id, raw)
                    if owner:
                        held = con.execute(
                            "SELECT name FROM entities WHERE id=?",
                            (owner,)).fetchone()["name"]
                        if how == "generational":
                            # TWO PEOPLE, BY CONSTRUCTION - no call spent, and
                            # no profile may waive it. It falls through to the
                            # ordinary creation below and becomes an entity in
                            # its own right, which is what `Barney Junior`
                            # should have been. Logged rather than done
                            # quietly: a name kept apart in silence is as hard
                            # to audit afterwards as a name folded in silence.
                            apart += 1
                            instrument.log(
                                con, "kept_apart", run_id=run_id,
                                task="extract", target_kind="entity",
                                target_id=owner,
                                detail=f"“{raw}” - {why}")
                            _say(f"    “{raw}” kept apart from “{held}” - "
                                 "the names differ only by a generational "
                                 "suffix")
                        else:
                            (certain if how == "plural" else merges).append(
                                {"raw": raw, "owner": owner, "held": held,
                                 "why": why, "rename_to": rename_to})
                            continue
                    etype = (it.get("type") or "").strip().lower()
                    if etype not in etypes:
                        fell_back += 1
                        etype = "concept"
                    _made = new_entity(
                        con, world_id,
                        (it.get("name") or "").strip(), etype, model=model,
                        tier=res.tier, profile=getattr(res, "profile", ""), run_id=run_id, say=_say)
                    if not _made:
                        continue
                    made += 1
                    fresh.append((it.get("name") or "").strip())
                    _say(f"    + {etype}: {(it.get('name') or '').strip()}")
                con.commit()
                # Before any fact is filed: the misfiling check compares a
                # fact's chapter against where its entity actually appears, and
                # that comparison needs the entities from THIS chapter to have
                # been counted already.
                # THE ONE SMALL QUESTION. Only names the mechanics
                # doubted reach it - a name nobody questioned never costs a
                # call - and the answer is checked against what was asked.
                if doubts and res.get("entity_check", "on") == "on":
                    keep = judge_entities(
                        con, world_id, doubts, model=model,
                        provider=provider, res=res, run_id=run_id, say=_say,
                        text=body)
                    if keep is None:      # unavailable: admit unchecked
                        keep = set(doubts)
                else:
                    keep = set()
                    if doubts:
                        _say(f"    {len(doubts)} doubtful name(s) turned away "
                             "without asking (entity check off)")
                for raw in doubts:
                    if raw not in keep:
                        common += 1
                        instrument.log(
                            con, "rejected", run_id=run_id, task="extract",
                            target_kind="entity",
                            detail=f"“{raw}” - {doubts[raw]}")
                        continue
                    _made = new_entity(
                        con, world_id,
                        raw, types_of.get(raw, "concept"), model=model,
                        tier=res.tier, profile=getattr(res, "profile", ""), run_id=run_id, say=_say)
                    if not _made:
                        continue
                    made += 1
                    fresh.append(raw)
                    _say(f"    + {types_of.get(raw, 'concept')}: {raw} "
                         "(the check kept it)")
                con.commit()

                # WHAT KIND OF THING IS EACH OF THESE? One call for the
                # chapter's new entities, because the entities ask is mostly
                # about WHICH things exist and answers `concept` whenever it
                # is unsure - 60% of his first complete run.
                if res.get("type_check", "off") == "on":
                    _chapter_text = anchors.source_text(con, "chapter",
                                                        chapter_id)
                    # AND THE CONCEPTS THIS CHAPTER TALKS ABOUT. The check
                    # looked at names created HERE and nowhere else, so a row
                    # that landed as `concept` in chapter 2 stayed one for the
                    # rest of the book however plainly chapter 30 showed what
                    # it was. `concept` is the bucket for "unsure", and the
                    # only cheap moment to empty it is a chapter that gives
                    # the evidence.
                    #
                    # MECHANICAL SHORTLIST: named here, filed as `concept`,
                    # and Python found at least one cue in this chapter's own
                    # text. A concept the chapter merely mentions in passing
                    # buys no call.
                    stale = []
                    for r in con.execute(
                            "SELECT name FROM entities WHERE world_id=? AND "
                            "type='concept' AND status != 'obsolete' "
                            "ORDER BY id", (world_id,)):
                        if r["name"] in fresh:
                            continue
                        cues, _ex = type_evidence(_chapter_text, r["name"])
                        if cues:
                            stale.append(r["name"])
                    ask_about = fresh + stale[:RETYPE_CAP]
                    if stale:
                        _say(f"    {len(stale[:RETYPE_CAP])} concept(s) this "
                             "chapter says something about, re-checked")
                else:
                    ask_about = []
                _asked_types |= set(ask_about)
                if ask_about:
                    retyped = judge_types(
                        con, world_id, ask_about, model=model,
                        provider=provider, res=res, run_id=run_id, say=_say,
                        text=_chapter_text)
                    moved = 0
                    for name, kind in retyped.items():
                        cur = con.execute(
                            "SELECT id, type FROM entities WHERE world_id=? "
                            "AND name=?", (world_id, name)).fetchone()
                        if cur and cur["type"] != kind:
                            con.execute("UPDATE entities SET type=? WHERE id=?",
                                        (kind, cur["id"]))
                            moved += 1
                    if moved:
                        con.commit()
                        _say(f"    type check moved {moved} of {len(fresh)} "
                             "to a better kind")

                # A PLURAL IS NOT A GUESS. "Wyvern" and "Wyverns" are one
                # thing by the shape of English, so this folds at every
                # profile and never costs a call - which is what lets
                # `merge_check: off` mean "do not GUESS at names" rather than
                # "never tidy anything".
                for m in certain:
                    _fold_alias(con, m, run_id=run_id, say=_say)
                    aliased += 1

                # THE MERGE CHECK. Containment found these; only reading
                # settles them, and eight of eleven on his last run were
                # right - so the answer is to ask, not to stop proposing.
                #
                # `merge_check` REPLACED `entity_check` here on 2026-08-31.
                # One dial meant opposite things twenty lines apart: off
                # turned every doubtful entity AWAY, and off folded every
                # proposed merge UNASKED. Quick and Wide Pass both set it
                # off, so the two cheapest profiles were the two that folded
                # names blind, with no call and nothing to read.
                if merges:
                    mc = res.get("merge_check", "ask")
                    if mc == "off":
                        keep_m = set()
                        _say(f"    {len(merges)} name(s) left as they are "
                             "without asking (merge check off)")
                    else:
                        keep_m = judge_merge(
                            con, [(m["raw"], m["held"]) for m in merges],
                            model=model, provider=provider, res=res,
                            run_id=run_id, say=_say,
                            evidence={
                                i: _merge_evidence(con, chapter_id, m["raw"],
                                                   m["owner"], m["held"])
                                for i, m in enumerate(merges)}
                            if mc == "evidence" else None)
                    for i, m in enumerate(merges):
                        if i not in keep_m:
                            # Not the same thing after all: it becomes an
                            # entity in its own right, which is what `Wyvern`
                            # should have been all along.
                            if not _entity_id(con, world_id, m["raw"])                                     and new_entity(
                                        con, world_id, m["raw"], "concept",
                                        model=model, tier=res.tier, profile=getattr(res, "profile", ""),
                                        run_id=run_id, say=_say):
                                made += 1
                                fresh.append(m["raw"])
                                _say(f"    + {m['raw']}: kept apart from "
                                     f"{m['held']} by the merge check")
                            continue
                        _fold_alias(con, m, run_id=run_id, say=_say)
                        aliased += 1
                # Outside `if merges:` on purpose - the plural folds above
                # need committing whether or not anything reached the check.
                con.commit()

                index_mentions(con, world_id, chapter_id)
                report["kinds"]["entities"] = {"created": made}
                _say(f"entities: {made} new, "
                     f"{len(items) - made - common - aliased} already known"
                     + (f", {common} common nouns turned away" if common else "")
                     + (f", {aliased} folded in as aliases" if aliased else "")
                     + (f", {apart} kept apart by name" if apart else "")
                     + (f" - {fell_back} had no usable type and fell back "
                        "to concept" if fell_back else ""))
                continue

            if kind == "facts":
                # ONE PROPOSAL MAY BE SEVERAL FACTS. Each piece keeps the
                # proposer's citation as its starting point; `intake` moves it
                # to the sentence that actually backs that piece.
                # A RETRY DROPS THE GRAMMAR, and without it the model
                # returns facts as plain STRINGS - the schema was the only
                # thing enforcing the object shape. That is not a failure, it
                # is the trade: a bare claim with no entity named and no
                # sentence cited. Both are recoverable, and by machinery that
                # already exists - `_entity_id` from the subject, and
                # `anchors.relocate` from any sentence in this chapter, which
                # searches the whole of it for the one that backs the claim.
                # If none does, it is held for review like any weak fact.
                anchor = ids.get(1) or next(iter(ids.values()), None)
                # (the bare-string coercion that used to live here now runs
                # for EVERY kind, in `_as_items` - see the AttributeError it
                # cost on his first overnight run)
                payload = []
                lore = 0
                lore_doubts: dict = {}
                payload_wait: list = []
                # ONCE, NOT PER CANDIDATE. It was read inside the loop for the
                # proper-noun gate; the entity check needs the same text, and
                # a chapter re-read for every proposed fact is a chapter read
                # forty times.
                chapter_text = (anchors.source_text(con, "chapter", chapter_id)
                                if chapter_id else "")
                for it in items:
                    who = it.get("entity", "") or _subject_of(
                        con, world_id, it.get("statement", ""))
                    if not who:
                        # NOT ON THE ROSTER, but something a rule was stated
                        # about. Concepts and lore are entities.
                        cand, doubt = lore_subject(
                            it.get("statement", ""),
                            res.get("lore_reach", "strict"))
                        # THE SAME TWO GATES THE SECOND PASS USES, and they
                        # belong here MORE, because this path runs on every
                        # chapter and that one runs only on a coverage
                        # profile. The fix was written for the copy and never
                        # applied to the original: a lore subject with no
                        # doubt was inserted as a `concept` with NO check at
                        # all - no `judge_entities`, no proper-noun test.
                        #
                        # On a real 48-chapter run that minted `ritual`,
                        # `ritual performed` (zero mentions), `graveyard`,
                        # `watch tower` and `monster woman`, all of them
                        # CANON. A name the chapter uses mid-sentence is a
                        # name and goes straight in; everything else is put to
                        # the check, which is the shape his ruling asks for -
                        # mechanical shortlist, one small question.
                        if cand and chapter_id:
                            _text = chapter_text
                            if (not proper_noun(_text, cand)
                                    or _common_noun(_text, cand)
                                    >= COMMON_NOUN_RATIO):
                                doubt = doubt or (
                                    "never used as a name in this chapter")
                        if cand and doubt:
                            # "The woman was born a slave" points at Hope;
                            # "The Church warns..." names an institution. Ask.
                            lore_doubts[cand] = doubt
                            who = ""
                            payload_wait.append((it, cand))
                            continue
                        if cand and not _entity_id(con, world_id, cand):
                            if new_entity(con, world_id, cand, "concept",
                                          model=model, tier=res.tier, profile=getattr(res, "profile", ""),
                                          run_id=run_id, say=_say,
                                          via="lore"):
                                lore += 1
                                _say(f"    + concept: {cand} "
                                     "(a fact stated a rule about it)")
                            else:
                                continue
                        who = cand
                    # The model may have written its citation into the
                    # prose; take it out and use it.
                    body_text, tagged = _cited_in_text(it.get("statement", ""))
                    # The attribution gets the citation's treatment: out of
                    # the prose, into the field. The FIELD wins where both
                    # answered - the model filled it on purpose.
                    body_text, said_leak = _said_in_text(body_text)
                    said_by = it.get("said_by")
                    if not isinstance(said_by, str) or not said_by.strip():
                        said_by = said_leak
                    named = it.get("sentence")
                    if named is None and tagged:
                        named = tagged[0]
                    for claim in _split_claims(who, body_text):
                        payload.append({
                            "entity_id": _entity_id(con, world_id, who),
                            "statement": claim,
                            # ASKED FOR ON EVERYTHING AND EXACTING, and then
                            # DROPPED here since 6.1 was built - the door's
                            # `_voice_for` read a key this payload never
                            # carried, so the model-second half of the voice
                            # rule was dead code on every scan (found
                            # 2026-09-07, chasing E4B's said_by leak).
                            "said_by": said_by,
                            # THE FALLBACK IS FOR A MISSING CITATION, NOT A
                            # WRONG ONE. A reply that names no sentence at all
                            # (a bare string from an unconstrained retry) gets
                            # the chapter to search. A reply that names
                            # sentence 9999 is a FABRICATED reference, and it
                            # must still be refused - handing it a real
                            # sentence instead would launder the fabrication.
                            "sentence_id": (ids.get(named)
                                            if named is not None else anchor),
                            # ANCHOR ONLY, NOT EVIDENCE. When nothing named a
                            # sentence, the chapter's first is handed over as
                            # somewhere for `relocate` to SEARCH FROM - and it
                            # must never become the citation. Eleven facts on
                            # one run ended up cited to sentence 1 of their
                            # chapter, which backs nothing: "unknown" had been
                            # laundered into a confident wrong answer.
                            "anchor_only": named is None,
                            "stated": it.get("stated", True),
                            "trigger_mention": who,
                        })
                # A SECOND SMALL QUESTION, and only if a fact named
                # something the mechanics could not settle.
                #
                # WHAT HAPPENS WHEN THE CHECK IS OFF IS A PROFILE'S CHOICE,
                # not a silent one. `entity_check: off` on Quick, Wide Pass
                # and Careful Draft means "do not spend a call on this" - it
                # cannot mean "throw the fact away", which is what leaving
                # `payload_wait` unprocessed did the moment the mechanical
                # gate above started routing lowercase candidates into it.
                # The fact goes with the entity, and neither is ever seen
                # again.
                #
                # So: checked where the profile buys the check, admitted
                # unchecked where it does not - the cheap profile's own
                # bargain, made out loud - and the door still rules on every
                # fact either way.
                if lore_doubts:
                    asked = res.get("entity_check", "on") == "on"
                    kept = (judge_entities(
                        con, world_id, lore_doubts, model=model,
                        provider=provider, res=res, run_id=run_id, say=_say,
                        text=chapter_text)
                        if asked else None)
                    if kept is None:      # off, or unavailable: same answer
                        kept = set(lore_doubts)
                    if not asked:
                        _say(f"    {len(lore_doubts)} lore subject(s) admitted "
                             "unchecked - this profile does not buy the "
                             "entity check")
                    for it, cand in payload_wait:
                        if cand not in kept:
                            continue
                        if not _entity_id(con, world_id, cand):
                            if not new_entity(con, world_id, cand, "concept",
                                              model=model, tier=res.tier, profile=getattr(res, "profile", ""),
                                              run_id=run_id, say=_say,
                                              via="lore"):
                                continue
                            lore += 1
                            _say(f"    + concept: {cand} "
                                 + ("(the check kept it)" if asked
                                    else "(unchecked; this profile does not "
                                         "buy the check)"))
                        for claim in _split_claims(cand,
                                                   it.get("statement", "")):
                            payload.append({
                                "entity_id": _entity_id(con, world_id, cand),
                                "statement": claim,
                                "sentence_id": (
                                    ids.get(it["sentence"])
                                    if it.get("sentence") is not None
                                    else anchor),
                                "stated": it.get("stated", True),
                                "trigger_mention": cand,
                            })

                # THE EXTRA PASSES, before the door and before the citation
                # check, so everything they propose is split, anchored, deduped
                # and gated exactly like a first-pass claim. Nothing here has
                # its own way into the record.
                extra: list = []
                late_doubts: dict = {}
                late_wait: list = []
                # THE BODY WITHOUT ITS ASKS, for the passes that bring their
                # own. They used to be handed the whole extraction prompt -
                # "Report facts: ..." and all - and had to open with "IGNORE
                # THE INSTRUCTION ABOVE", which is a request, not a
                # guarantee, made of the weakest thing in the pipeline. A
                # model that obeys the first instruction answers a question it
                # has already answered and proposes nothing, which is exactly
                # the symptom both passes had.
                #
                # Built once for both, and only if one of them will run.
                bare = None
                if (res.get("second_pass", "off") == "on"
                        or res.get("entity_sweep", "off") == "on"):
                    bare, _ = build_prompt(con, "chapter", chapter_id,
                                           world_id, group, res=res, only=only,
                                           asks=False)
                if res.get("second_pass", "off") == "on":
                    extra += second_pass(
                        con, chapter_id, kept=[r["statement"] for r in payload],
                        prompt_body=bare, model=model, provider=provider,
                        res=res, run_id=run_id, say=_say)
                if res.get("entity_sweep", "off") == "on":
                    # MECHANICAL CANDIDATES: entities this chapter mentions
                    # that it said nothing about. A name nobody is missing
                    # facts for never costs a call.
                    said_about = {r.get("trigger_mention") for r in payload}
                    # The roster is built inside `build_prompt`, so it is
                    # rebuilt here rather than threaded out of it - the scan
                    # is already reading this text and the pre-scan is free.
                    here = roster(con, world_id,
                                  anchors.source_text(con, "chapter",
                                                      chapter_id))
                    # ENTITIES WITH NO FACTS ANYWHERE, not merely none in this
                    # chapter. The old rule asked about anyone this chapter
                    # merely mentioned, which at 144 entities meant ten to
                    # twelve candidates EVERY chapter, saturating the cap and
                    # spending most of its calls re-asking about characters
                    # already covered forty times over.
                    #
                    # This set is the 28 that earned nothing at all, and it
                    # SHRINKS as it succeeds. `Wyvern cave` - 43 mentions,
                    # zero facts - is exactly what the old rule kept skipping.
                    barren = {r["name"] for r in con.execute(
                        "SELECT e.name FROM entities e WHERE e.world_id=? AND "
                        "NOT EXISTS (SELECT 1 FROM facts f WHERE "
                        "f.entity_id=e.id)", (world_id,)).fetchall()}
                    quiet = [e["name"] for e in here
                             if e["name"] not in said_about
                             and e["name"] in barren]
                    if quiet:
                        extra += sweep_entities(
                            con, world_id, chapter_id, names=quiet,
                            prompt_body=bare, model=model, provider=provider,
                            res=res, run_id=run_id, say=_say)
                for it in extra:
                    who = it.get("entity", "") or _subject_of(
                        con, world_id, it.get("statement", ""))
                    eid = _entity_id(con, world_id, who) if who else 0
                    if not eid:
                        # A RULE ABOUT SOMETHING NOT YET ON THE ROSTER, which
                        # is the most valuable thing these passes find and was
                        # being DROPPED: on the first smoke run the second
                        # pass proposed three and one survived, because the
                        # other two were world rules whose subject had no row.
                        #
                        # "Nugenesis is the name of this world" names nothing
                        # on any roster until something makes Nugenesis an
                        # entity, and only a fact ever will.
                        cand, doubt = lore_subject(
                            it.get("statement", ""),
                            res.get("lore_reach", "strict"))
                        if not cand:
                            continue
                        # SAME TWO GATES THE FIRST PASS USES, and in the same
                        # order, because this path skipping them minted
                        # "Investing", "Individuals wishing", "Other knights"
                        # and "Parents" as concepts on his first overnight run.
                        #
                        # A NAME THE CHAPTER USES MID-SENTENCE IS A NAME, and
                        # goes straight in. The check is aggressive - it
                        # dropped a candidate as "concept or idea" on this very
                        # chapter - so putting Nugenesis to it would risk
                        # losing the best thing the second pass has ever found.
                        #
                        # `_common_noun` cannot make this call: it scored 0.00
                        # for Nugenesis and for all four pieces of junk alike.
                        # `proper_noun` separates them completely on his own
                        # text, so the check is spent only on the doubtful.
                        chapter_text = anchors.source_text(
                            con, "chapter", chapter_id)
                        if (doubt
                                or not proper_noun(chapter_text, cand)
                                or _common_noun(chapter_text, cand)
                                >= COMMON_NOUN_RATIO):
                            late_doubts[cand] = doubt or (
                                "used lower case in this chapter, and proposed "
                                "by a second look at it")
                            late_wait.append((it, cand))
                            continue
                        eid = _entity_id(con, world_id, cand)
                        if not eid:
                            eid = new_entity(con, world_id, cand, "concept",
                                             model=model, tier=res.tier, profile=getattr(res, "profile", ""),
                                             run_id=run_id, say=_say,
                                             via=it.get("via") or "scan")
                            if not eid:
                                continue
                            lore += 1
                            _say(f"    + concept: {cand} "
                                 "(the second look stated a rule about it)")
                        who = cand
                    for claim in _split_claims(who, it.get("statement", "")):
                        payload.append({
                            "entity_id": eid, "statement": claim,
                            "sentence_id": (ids.get(it["sentence"])
                                            if it.get("sentence") is not None
                                            else anchor),
                            "anchor_only": it.get("sentence") is None,
                            "stated": True, "trigger_mention": who,
                            "via": it.get("via") or "scan",
                        })

                # THE SECOND CHECK, over what the second look nominated.
                # One call however many names it found, and the answer is
                # checked: only names that were asked about can be kept.
                if late_doubts and res.get("entity_check", "on") == "on":
                    keep_late = judge_entities(
                        con, world_id, late_doubts, model=model,
                        provider=provider, res=res, run_id=run_id, say=_say,
                        text=anchors.source_text(con, "chapter", chapter_id))
                    if keep_late is None:
                        keep_late = set(late_doubts)
                else:
                    keep_late = set()
                    if late_doubts:
                        _say(f"    {len(late_doubts)} name(s) from the second "
                             "look turned away without asking "
                             "(entity check off)")
                for it, cand in late_wait:
                    if cand not in keep_late:
                        continue
                    eid = _entity_id(con, world_id, cand)
                    if not eid:
                        eid = new_entity(con, world_id, cand, "concept",
                                         model=model, tier=res.tier, profile=getattr(res, "profile", ""),
                                         run_id=run_id, say=_say,
                                         via=it.get("via") or "scan")
                        if not eid:
                            continue
                        lore += 1
                        _say(f"    + concept: {cand} "
                             "(the second look stated a rule, the check kept it)")
                    for claim in _split_claims(cand, it.get("statement", "")):
                        payload.append({
                            "entity_id": eid, "statement": claim,
                            "sentence_id": (ids.get(it["sentence"])
                                            if it.get("sentence") is not None
                                            else anchor),
                            "anchor_only": it.get("sentence") is None,
                            "stated": True, "trigger_mention": cand,
                            "via": it.get("via") or "scan",
                        })

                if lore:
                    # RE-INDEX. `index_mentions` runs in the entities branch,
                    # before this one exists - so an entity a FACT brought into
                    # being had no mentions at all, and showed on the shelf
                    # with nothing to say where it appears. That is why
                    # "Animals" and "Monsters" looked empty despite each
                    # carrying a fact.
                    n_m = index_mentions(con, world_id, chapter_id)
                    _say(f"    re-indexed mentions for {n_m} entities after "
                         f"{lore} new from facts")

                if len(payload) > len(items):
                    _say(f"facts: {len(items)} proposed, split into "
                         f"{len(payload)} claims")
                if lore:
                    report["kinds"].setdefault("entities", {})
                    report["kinds"]["entities"]["created"] = (
                        report["kinds"]["entities"].get("created", 0) + lore)
                # THE CITATION PASS. Only claims the mechanics cannot
                # anchor reach it - a claim whose own sentence already backs
                # it never costs a question - and the model chooses from five
                # candidates the mechanics narrowed to, or says none of them.
                _cc = str(res.get("citation_check", "on")).lower()
                if _cc not in ("on", "full"):
                    # NO MODEL, BUT NOT NOTHING. A cheap run still anchors on
                    # shared uncommon words rather than leaving a claim with
                    # no evidence at all.
                    fell = 0
                    for row in payload:
                        sid = row.get("sentence_id")
                        if sid and anchors.verify(con, sid, row["statement"]):
                            continue
                        if not _may_anchor(row):
                            continue
                        pick = _rarity_pick(con, chapter_id, row["statement"])
                        if pick:
                            row["sentence_id"] = pick
                            row["anchor_only"] = False
                            row["cited_by"] = "rarity"
                            fell += 1
                    if fell:
                        _say(f"    anchored {fell} claim(s) on shared "
                             "uncommon words")
                else:
                    # THE CAP IS A DIAL NOW, and it had to become one the
                    # moment `second_pass` and `entity_sweep` existed. Those
                    # multiply the claims a chapter produces; a fixed cap of
                    # ten then sends everything past the tenth to the RARITY
                    # fallback, which never counts as backing, which scores
                    # ~0.10 - so a profile built for coverage would have
                    # buried its own extra findings at the bottom of the
                    # queue. `Everything` lifts it; a cheap run keeps ten.
                    try:
                        cap = int(res.get("citation_cap", CITATION_CHECK_CAP))
                    except (TypeError, ValueError):
                        cap = CITATION_CHECK_CAP
                    # 0 IS NO BOUND, the same as `sweep_cap`. `full` asks
                    # about every claim by design, so a bound that made sense
                    # for "only what the mechanics could not place" now bites
                    # on an ordinary chapter - and a cap silently dropping the
                    # tail is the shape this whole pass exists to remove.
                    if cap <= 0:
                        cap = len(payload) + 1
                    # `full` IS WHAT LETS THE MODEL RULE ON A CITATION THE
                    # WORDS ALREADY AGREE WITH, and `on` is what it always
                    # was. The difference is one line and it is the whole of
                    # finding 3: `verify` is content-word overlap at 0.5, its
                    # own docstring says whether a sentence SUPPORTS a claim
                    # is semantic and costs a call - and then that same test
                    # decided which claims were allowed to buy the call. A
                    # citation pointing at the wrong sentence was never
                    # questioned as long as the vocabulary happened to line
                    # up. On `full` every claim is put to the model, bounded
                    # by the same cap.
                    every = _cc == "full"
                    asked = found = by_llm = 0
                    lost = capped = 0
                    # TWO PASSES: first decide WHICH claims buy a read, then
                    # read them - batched by `citation_batch` - then file
                    # each answer. The bookkeeping per claim is unchanged.
                    to_ask: list = []      # (row, backed, near)
                    for row in payload:
                        sid = row.get("sentence_id")
                        backed = bool(
                            sid and anchors.verify(con, sid, row["statement"]))
                        if backed and not every:
                            continue        # already backed; nothing to ask
                        if not _may_anchor(row):
                            continue        # a fabricated reference stays one
                        if asked >= cap:
                            capped += 1
                            continue
                        asked += 1
                        to_ask.append((row, backed,
                                       _idx_of(con, sid) if sid else None))
                    answers = judge_citations(
                        con, chapter_id,
                        [{"claim": r["statement"], "near": near}
                         for r, _b, near in to_ask],
                        model=model, provider=provider, res=res,
                        run_id=run_id, say=_say) if to_ask else []
                    for (row, backed, _near), (pick, sure) in zip(to_ask,
                                                                  answers):
                        by_model = bool(pick)
                        if not pick and not backed:
                            pick = _rarity_pick(con, chapter_id,
                                                row["statement"])
                        if by_model:
                            row["sentence_id"] = pick
                            row["anchor_only"] = False
                            row["cited_by"] = "model"
                            row["certainty"] = sure
                            found += 1
                            by_llm += 1
                        elif backed:
                            # IT READ THE SENTENCE AND SAID NO: the words
                            # agree and the meaning does not. Kept as a
                            # pointer, labelled `unverified`, which counts as
                            # backing nowhere - the fact drops to the queue.
                            row["cited_by"] = "unverified"
                            lost += 1
                        elif pick:
                            row["sentence_id"] = pick
                            row["anchor_only"] = False
                            row["cited_by"] = "rarity"
                            found += 1
                    if asked:
                        # WHICH HALF DID THE WORK. "10 anchored" said nothing
                        # about whether the model read anything or the rarity
                        # fallback caught everything behind it, and those are
                        # very different states of health.
                        _say(f"    citation check on {asked} claim(s): "
                             f"{by_llm} by the model, {found - by_llm} by "
                             f"shared uncommon words, {asked - found - lost} "
                             "left unbacked"
                             + (f", {lost} the model read and rejected"
                                if lost else ""))
                    if capped:
                        # A CAP THAT BITES SAYS SO. Silent truncation reads as
                        # "everything was checked" when it was not.
                        _say(f"    {capped} more claim(s) went unasked - the "
                             f"citation cap is {cap}", runlog.PROBLEM)
                # THE DURABILITY CHECK (2026-09-04, his ruling), after the
                # citation pass so the question shows the sentence the claim
                # SETTLED on. Cues nominate, one small batched question rules,
                # the door acts on the verdict per `fact_durability` - and a
                # claim nothing ruled enters exactly as it always did.
                if str(res.get("fact_durability", "off")).lower() in (
                        "hold", "refile"):
                    nom = nominate_durability(
                        con, chapter_id,
                        [r["statement"] for r in payload])
                    if nom:
                        order = sorted(nom)
                        verdicts = judge_durability(
                            con, [{"claim": payload[i]["statement"],
                                   "sentence_id": payload[i].get("sentence_id")}
                                  for i in order],
                            model=model, provider=provider, res=res,
                            run_id=run_id, chapter_id=chapter_id, say=_say)
                        moments = 0
                        for i, verdict in zip(order, verdicts):
                            if verdict != "momentary":
                                continue
                            cues, echo_id = nom[i]
                            payload[i]["durability"] = "momentary"
                            payload[i]["durability_why"] = "; ".join(cues)
                            if echo_id:
                                payload[i]["echo_event_id"] = echo_id
                            moments += 1
                        if moments:
                            did = ("held for review"
                                   if str(res.get("fact_durability")).lower()
                                   == "hold" else "refiled as events")
                            _say(f"    durability check on {len(nom)} "
                                 f"claim(s): {moments} read as moments, "
                                 f"{did}")
                        else:
                            _say(f"    durability check on {len(nom)} "
                                 "claim(s): all lasting")
                out = intake.take_facts(con, payload, res=res, run_id=run_id)
            elif kind == "events":
                out = intake.take_events(con, [{
                    "description": it.get("description", ""),
                    "sentence_id": ids.get(it.get("sentence")),
                    "chapter_id": chapter_id,
                    "in_world_date": it.get("in_world_date"),
                } for it in items], res=res, story_id=story_id, run_id=run_id)
            elif kind == "aliases":
                # ALIASES NEED THE CHAPTER TEXT: the door refuses a name the
                # chapter never uses, because `mentions` counts aliases and a
                # phantom one inflates how present an entity looks.
                out = intake.take_aliases(
                    con, items, res=res, world_id=world_id,
                    text=anchors.source_text(con, "chapter", chapter_id),
                    run_id=run_id)
            elif kind == "threads":
                # WHAT THIS CHAPTER PAID OFF was asked BEFORE this call, in
                # its own (`close_threads_chapter`, at the top of the loop),
                # so a thread this chapter closes is not also on the list of
                # ones it could duplicate.
                # THE JUDGES ARE HANDED IN (plan 8). `intake` owns the ruling
                # and has never asked a model anything; this module owns the
                # calls. Closures rather than a second door. `same` rides on
                # `thread_check` - the dial whose help already says "not a
                # duplicate" - and `shape` on `thread_shape`; absent, the
                # door's mechanical outcome stands.
                _reread = str(res.get("thread_check", "off")).lower() == "on"
                out = intake.take_threads(con, [{
                    "description": it.get("description", ""),
                    "sentence_id": ids.get(it.get("sentence")),
                    "planted_chapter": chapter_id,
                } for it in items], res=res, story_id=story_id, run_id=run_id,
                    judge=lambda q, cands: judge_answered(
                        con, q, cands, model=model, provider=provider,
                        res=res, run_id=run_id, say=_say),
                    same=(lambda a, b: judge_same(
                        con, a, b, model=model, provider=provider, res=res,
                        run_id=run_id, say=_say)) if _reread else None,
                    shape=lambda qs: judge_shape(
                        con, qs, model=model, provider=provider, res=res,
                        run_id=run_id, say=_say))
            elif kind == "relationships":
                out = intake.take_relationships(con, [{
                    "entity_a": _entity_id(con, world_id, it.get("a", "")),
                    "entity_b": _entity_id(con, world_id, it.get("b", "")),
                    "type": it.get("type", ""),
                    "note": it.get("note", ""),
                    "sentence_id": ids.get(it.get("sentence")),
                    "chapter_id": chapter_id,
                } for it in items], res=res, run_id=run_id)
            else:
                continue
            report["kinds"][kind] = out.counts()
            _mark_done(con, chapter_id, run_id, kind)
            # The DOOR'S verdict, not the model's output: how many the record
            # admitted and how many it turned away is the interesting number,
            # and it is the one nothing was showing.
            counts = out.counts()
            _say(f"{kind}: " + (", ".join(f"{k} {v}" for k, v in counts.items()
                                          if v) or "nothing admitted"))
            _refusals(_say, kind, out)
            _doubted |= out.retype_nominees

    # WHAT KIND IS IT, ASKED ABOUT EVERYTHING THIS CHAPTER MADE (plan 4.4).
    #
    # The type check twenty lines up runs inside the ENTITIES ask, which is
    # the cheap moment and the wrong scope: it can only see the names that
    # ask produced. An entity minted by a fact's lore subject, or by the
    # second pass, or by a relationship's own end, never reached it - and
    # `concept` is precisely where those land, because `concept` is the
    # bucket for "unsure". So a second, targeted pass at the end of the
    # chapter, over the two sets the first one structurally cannot hold:
    #
    #   - every entity created during this chapter by ANY path (the id
    #     high-water mark is exact and needs no clock, and it is only
    #     possible because `new_entity` is the one door);
    #   - every end a TIE could not place because its kind did not fit,
    #     which is the record's most concrete reason to doubt a kind.
    #
    # It buys a call only when there is something to ask, and it is gated on
    # the same `type_check` dial - a profile that does not buy the check does
    # not buy this one either.
    try:
        if res.get("type_check", "off") == "on":
            late = {r["id"]: r["name"] for r in con.execute(
                "SELECT id, name FROM entities WHERE world_id=? AND id > ? "
                "AND type='concept' AND status != 'obsolete'",
                (world_id, _high_water))}
            for eid in _doubted:
                row = con.execute(
                    "SELECT id, name FROM entities WHERE id=? AND "
                    "status != 'obsolete'", (eid,)).fetchone()
                if row:
                    late[row["id"]] = row["name"]
            late = {i: n for i, n in late.items() if n not in _asked_types}
            if late:
                _say(f"  {len(late)} kind(s) this chapter gave a reason to "
                     "doubt, re-checked", runlog.HEADLINE)
                ruled = judge_types(
                    con, world_id, list(late.values()), model=model,
                    provider=provider, res=res, run_id=run_id, say=_say,
                    text=anchors.source_text(con, "chapter", chapter_id))
                moved = 0
                for name, kind in (ruled or {}).items():
                    cur = con.execute(
                        "SELECT id, type FROM entities WHERE world_id=? AND "
                        "name=?", (world_id, name)).fetchone()
                    if cur and cur["type"] != kind:
                        con.execute("UPDATE entities SET type=? WHERE id=?",
                                    (kind, cur["id"]))
                        moved += 1
                if moved:
                    con.commit()
                    _say(f"  {moved} moved to a better kind", runlog.HEADLINE)
    except Exception as exc:                                   # noqa: BLE001
        # Guarded like every other end-of-chapter pass: a chapter's whole
        # extraction must not be lost to a fault in the cheapest thing in it.
        _say(f"  late type check did not run ({type(exc).__name__}: {exc})",
             runlog.PROBLEM)

    # WHO SAID THE NICKNAME, AND WHO THEY MEANT (plan 4.3). Last, because it
    # reads the aliases this chapter just admitted as well as the ones already
    # on the record. It writes `alias_uses` and nothing else - no entity is
    # created, renamed or merged by it - so a wrong answer costs one row
    # saying somebody said a name, and it needs no queue.
    #
    # Guarded like every other end-of-chapter pass: a chapter's whole
    # extraction must not be lost to a fault in the cheapest thing in it.
    try:
        from . import speakers
        got = speakers.resolve(con, world_id, chapter_id, model=model,
                               provider=provider, res=res, run_id=run_id,
                               say=_say, **resolve_kw)
        if got["uses"]:
            report["kinds"]["nicknames"] = {
                "used": got["uses"], "placed": got["resolved"],
                "unplaced": got["unsure"], "asked": got["asked"]}
    except Exception as e:                                    # noqa: BLE001
        _say(f"Nickname resolution did not run ({type(e).__name__}: "
             f"{str(e)[:120]})", runlog.PROBLEM)

    con.execute("UPDATE chapters SET last_extracted_hash=content_hash "
                "WHERE id=?", (chapter_id,))
    con.commit()
    _mark_chapter_done(con, chapter_id, run_id)
    return report
