"""The guarded write path: the one door everything model-made goes through.

This is where "enforce in Python what a prompt can only ask for" stops being a
principle and becomes a chokepoint. A model does not write to the record; it
proposes, and this decides. Nothing bypasses it - extraction, consolidation and
every later call are callers, not writers.

WHAT HAPPENS TO EVERY PROPOSED ROW, in order:

  1. collapse within the reply   same entity + sentence + predicate is ONE row,
                                 however many times the model said it
  2. resolve the citation        an unknown sentence id is refused outright
  3. verify                      does that sentence share content with the claim
  4. derive structure            subject / predicate / object, by Python
  5. meet what already exists    same entity + same sentence + same object is
                                 the SAME fact however it was worded; a
                                 matching fingerprint elsewhere gains a SOURCE
                                 rather than a row
  6. caps                        enforced here, not requested in a prompt
  7. score                       confidence, in the profile's regime
  8. insert                      provisional, with full provenance

Every refusal and every collapse is logged to `instrument_events`, so the
restraint axis is measured from what actually happened rather than from what a
model admitted to.
"""
import re
import sqlite3

from . import anchors, confidence, db_next, instrument, nlp, ties

# Caps Python enforces. The prompt may ask; this decides.
CAPS = {"threads_per_chapter": 2}

# ONE THREAD PER THIS MANY WORDS, his ruling of 2026-09-04. See `thread_cap`
# below: a flat number offered a 476-word chapter and a 2,026-word one the
# same budget, and the model filled whichever it was given.
WORDS_PER_THREAD = 500


def thread_cap(con: sqlite3.Connection, chapter_id, res) -> int:
    """How many threads THIS chapter may open, from how long it is.

    THE ONE PLACE THAT DECIDES, because two would drift: `extract` states the
    figure in the prompt and this module enforces it at the door, and a
    prompt naming a number the code overrides is a fault this codebase has
    already paid for once.

    Never zero: a chapter shorter than the density still gets one, or a short
    chapter that genuinely plants something would have nowhere to put it.
    """
    try:
        per = int(res.get("words_per_thread", WORDS_PER_THREAD))
    except (TypeError, ValueError):
        per = WORDS_PER_THREAD
    try:
        ceiling = int(res.get("thread_cap", CAPS["threads_per_chapter"]))
    except (TypeError, ValueError):
        ceiling = CAPS["threads_per_chapter"]
    words = 0
    if chapter_id:
        row = con.execute("SELECT text FROM chapters WHERE id=?",
                          (chapter_id,)).fetchone()
        words = len((row["text"] or "").split()) if row else 0
    by_length = max(1, words // per) if per > 0 else ceiling
    # THE CEILING ONLY BITES WHERE A PROFILE WANTS FEWER THAN THE LENGTH
    # ALLOWS. It is not deleted, because every profile sets it and quietly
    # changing what a named dial means is worse than keeping it honest.
    return max(1, min(by_length, ceiling))

# How close two rows must be, on the OBJECT, before they are the same row.
# Subject and predicate must already match exactly - that is what stops
# "Utarou has a sword" and "Utarou has a scar" collapsing into one.
# Temporary, like every threshold in this rebuild.
OBJECT_MATCH = 0.75

# The same bar for THREADS, and lower on purpose - see the dedup in
# `take_threads`. Two plot questions never share an object to match exactly
# on, so the whole judgement rides on one similarity number, and a question
# carries scaffolding that dilutes it.
#
# MEASURED ON HIS 23 OPEN THREADS, after `split_question` and
# `nlp.question_core`: the one true duplicate pair scores 1.0 and the next
# closest unrelated pair scores 0.33. The gap is enormous because most of what
# made two recordings of one question look different was the compound tail,
# and cutting that comes first. So this number sits in a wide empty band and
# is not delicate - which is the only reason a single similarity bar is safe
# for a kind with nothing else to match on.
THREAD_MATCH = 0.62


class Outcome:
    """What the door did. Returned rather than logged-and-forgotten, because
    the caller usually wants to report it and the Lab always does."""

    def __init__(self):
        self.created: list[int] = []
        self.sourced: list[int] = []    # existing rows that gained a citation
        self.collided: list[int] = []   # said twice; nothing written
        self.refused: list[tuple] = []  # (item, why)
        self.capped: int = 0
        # Facts the durability check ruled `momentary` and the door filed as
        # EVENTS instead (`fact_durability: refile`). Event ids - the claim
        # is kept, on the shelf it belongs on.
        self.refiled: list[int] = []
        # A tie whose ends fit no type in the table, filed as `other` with its
        # note rather than refused. Counted because "how often does the
        # vocabulary still run out" is the question section 7 exists to
        # answer, and it can only be answered if somebody counts.
        self.retyped: int = 0
        # ENTITY IDS THE VOCABULARY HAS A CONCRETE REASON TO DOUBT (plan
        # 4.4). A tie that could only be filed as `other` because one end's
        # KIND did not fit nominates that end for the type judge. It is a
        # nomination and never a verdict — the tie's own type could just as
        # easily be the thing that is wrong — so it rides in the type check
        # the chapter was already going to make rather than buying a call.
        self.retype_nominees: set = set()

    def __repr__(self):
        return (f"<created {len(self.created)} sourced {len(self.sourced)} "
                f"collided {len(self.collided)} refused {len(self.refused)} "
                f"capped {self.capped}>")

    def counts(self) -> dict:
        return {"created": len(self.created), "sourced": len(self.sourced),
                "collided": len(self.collided), "refused": len(self.refused),
                "capped": self.capped,
                **({"retyped": self.retyped} if self.retyped else {}),
                **({"refiled": len(self.refiled)} if self.refiled else {})}


_WINDOW_CACHE: dict = {}


def out_of_window(con, entity_id: int, chapter_id: int | None) -> str:
    """"" if this entity may hold something in that chapter, else WHY not.

    THE SCHEMA PROMISED THIS AND NOTHING KEPT IT. `entities.debut_chapter` and
    `retired_after_chapter` carry a comment saying nothing outside that window
    attributes facts, aliases, relationships or mentions - and the promise
    lived only in the comment. A split-off does not exist before it splits
    off; the original stops owning the name after. Both are author rulings,
    and a ruling nothing enforces is a preference.

    Cheap by construction: only entities that HAVE a window are looked at, and
    a world with none never touches the chapter table at all.
    """
    if not entity_id or not chapter_id:
        return ""
    row = con.execute(
        "SELECT world_id, debut_chapter, retired_after_chapter FROM entities "
        "WHERE id=?", (entity_id,)).fetchone()
    if not row or (row["debut_chapter"] is None
                   and row["retired_after_chapter"] is None):
        return ""
    from . import extraction
    key = (id(con), row["world_id"])
    pos = _WINDOW_CACHE.get(key)
    if pos is None:
        pos = _WINDOW_CACHE[key] = extraction.chapter_positions(
            con, row["world_id"])
    if not extraction.outside_window(pos, row, chapter_id):
        return ""
    return ("not yet in the story at this chapter"
            if extraction.before_debut(pos, row["debut_chapter"], chapter_id)
            else "retired before this chapter")


def _chapter_of(con, sentence_id) -> int | None:
    if not sentence_id:
        return None
    r = con.execute("SELECT source_id FROM sentences WHERE id=? AND "
                    "source_kind='chapter'", (sentence_id,)).fetchone()
    return r["source_id"] if r else None


def _sentence(con, sentence_id):
    return con.execute("SELECT * FROM sentences WHERE id=? AND idx > 0",
                       (sentence_id,)).fetchone()


def _log(con, kind, run_id, task, **kw):
    instrument.log(con, kind, run_id=run_id, task=task, **kw)


# What was refused, not merely that something was. The reason alone makes an
# exception list a counter: "3 facts refused" is not something anyone can act
# on, and a claim thrown away with no record of its content is the opposite of
# the authorial control this rebuild exists to give him.
WHY_SEP = " | "


def _why(reason: str, text: str = "") -> str:
    text = " ".join((text or "").split())
    return f"{reason}{WHY_SEP}{text[:400]}" if text else reason


def split_detail(detail: str) -> tuple[str, str]:
    """(reason, text). Details written before this existed have no text."""
    reason, _, text = (detail or "").partition(WHY_SEP)
    return reason, text


# --------------------------------------------------------------------------
# Facts
# --------------------------------------------------------------------------
def _obj_match(a: str, b: str) -> bool:
    return a == b or nlp.similarity(nlp.sketch(a or ""),
                                    nlp.sketch(b or "")) >= OBJECT_MATCH


def _swallows(a: str, b: str) -> bool:
    """Does either of these two claims contain the other, word for word?

    A contiguous run of words, not a bag of them: "he owns a sword" and "he
    owns a sword hilt" share every word of the first and are two claims, while
    "good with a sword" sitting inside "a peasant who happened to be good with
    a sword" is one claim twice. Three words minimum, because a two-word
    fragment lands inside half the sentences in a book.
    """
    def _flat(t):
        # Punctuation out, because the shorter claim ends in a full stop and
        # the longer one carries on — comparing the raw text made every real
        # case fail on one character.
        return " ".join(re.sub(r"[^\w\s'’-]+", " ", (t or "").lower()).split())

    x, y = _flat(a), _flat(b)
    if not x or not y or x == y:
        return bool(x and x == y)
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    if len(short.split()) < 3:
        return False
    return f" {short} " in f" {long_} "


def _existing_fact(con, entity_id: int, pred: str, obj: str,
                   sentence_id: int | None = None, statement: str = ""):
    """A fact on this entity that means the same thing.

    TWO passes, and the first one is what actually stops rewording.

    SAME SENTENCE. If this entity already has a fact cited to this very
    sentence, and the OBJECT matches, it is the same fact however differently
    the model phrased it - PREDICATE IS IGNORED HERE. That matters because the
    synonym map is deliberately conservative: "carried" folds to `have`, "bore"
    does not, and a fingerprint match alone let "Utarou bore a sword" become a
    second row beside "Utarou carried a sword" from the identical sentence.
    One sentence almost never supports two facts about one entity with the same
    object, so this is safe - and it is exact rather than a threshold on
    wording, which is the only kind of check rewording cannot defeat.

    (The `citations` UNIQUE constraint is a different guarantee, and worth not
    confusing with this one: it stops the same row citing the same sentence
    twice. It only fires once something has already decided the row is the
    same, which is this function's job.)

    ANYWHERE ELSE. Subject and predicate must match exactly and the object must
    be close. That asymmetry is the point: same frame with a different object is
    twenty separate facts, not one restated twenty times.
    """
    if sentence_id:
        rows = con.execute(
            "SELECT f.id, f.obj, f.pred, f.statement FROM facts f "
            "JOIN citations c ON c.target_kind='fact' AND c.target_id=f.id "
            "WHERE f.entity_id=? AND c.sentence_id=? AND f.status!='obsolete'",
            (entity_id, sentence_id)).fetchall()
        for r in rows:
            # A CLAIM WHOLLY INSIDE ANOTHER ONE, from the same sentence and
            # the same predicate, is the same claim said shorter — "Henrek is
            # good with a sword" against "Henrek is a peasant who happened to
            # be good with a sword". `_obj_match` is a similarity threshold
            # and misses this, because the longer statement's extra words
            # push the score down exactly as they would for a different fact.
            #
            # NOT THE PLAN'S RULE, and the difference is measured. Plan 6.3
            # says same entity + same sentence + same predicate is one claim;
            # on his record that is 10 groups holding 22 facts, and most of
            # them are genuinely different — `Hope has long white hair` and
            # `Hope has pale yellow eyes` are one sentence, one predicate and
            # two true facts, as are `Henrek has no noble house` and `no
            # lands`. Folding on the predicate alone would destroy them.
            # Containment folds the restatements and leaves those alone.
            #
            # COMPARED ON THE OBJECT where both have one, because the object
            # is the part that distinguishes two claims sharing a subject and
            # a predicate. Comparing whole statements finds nothing: they
            # both open "Henrek is", which breaks the contiguity the test
            # depends on. The statement is the fallback for a phrasing the
            # parser carved differently, which is the same reason the
            # `_obj_match` route above has one.
            if (r["pred"] or "") == (pred or ""):
                pair = ((r["obj"], obj) if (r["obj"] or "").strip()
                        and (obj or "").strip()
                        else (r["statement"], statement))
                if _swallows(pair[0] or "", pair[1] or ""):
                    return r["id"]
            # Object first, then the whole STATEMENT as a fallback. The second
            # exists because S/P/O derivation is only as steady as the parser:
            # a phrasing that carves differently leaves one object empty, and
            # comparing empties would let a rewording through. Within one
            # sentence, for one entity, two statements sharing most of their
            # content words are one fact.
            if _obj_match(r["obj"] or "", obj):
                return r["id"]
            if statement and _obj_match(r["statement"] or "", statement):
                return r["id"]

    rows = con.execute(
        "SELECT id, obj FROM facts WHERE entity_id=? AND pred=? AND "
        "status!='obsolete'", (entity_id, pred)).fetchall()
    for r in rows:
        if _obj_match(r["obj"] or "", obj):
            return r["id"]
    return None


# A BACKSTOP, not a style rule. Every real claim on a five-chapter run came in
# under 305 characters once `extract._split_claims` had done its work, and the
# median was 132. This only catches a sentence that never ends.
MAX_FACT_CHARS = 400


# A claim that still carries a quote mark with a line break beside it is two
# claims that the JSON repair welded together, and nothing can tell where one
# ended. `extract.clean_statement` takes scaffolding off the ENDS, which is
# where it lands when only a comma was missing; this catches the case it
# cannot recover, so a merged pair is refused rather than filed as one fact.
_WELDED = re.compile(r"[\"'`]\s*\n|\n\s*[\"'`]")


def _welded(statement: str) -> str:
    """"" if this is one claim, else why it is two."""
    if _WELDED.search(statement or ""):
        return ("a quote mark and a line break inside the text: this is two "
                "claims the reply welded together")
    return ""


def _too_long(statement: str) -> str:
    """"" if this is one claim, else why it is not.

    SHAPE IS NOT CHECKED HERE ANY MORE. A paragraph used to be refused, which
    threw away good work: his ruling is that the content of those long answers
    WAS right and only their shape was wrong, so `extract._split_claims` cuts
    one into a claim per sentence before the door sees it. What is left for
    this to catch is a single sentence of absurd length, which nothing
    upstream can split.
    """
    text = (statement or "").strip()
    if len(text) > MAX_FACT_CHARS:
        return f"{len(text)} characters in one sentence; that is not a claim"
    return ""


# A thread is a QUESTION, and one question. These are the joins a model
# actually used on his run - "and how will", "and what does" - not a general
# ban on the word "and": "Who left the letter and the knife?" is one question.
_COMPOUND = re.compile(
    r"\band\s+(?:how|what|why|when|where|who|whether)\b|"
    r"\b(?:how|what|why|when|where|who)\b.*\?.*\b(?:how|what|why|when|where|who)\b",
    re.I)

# Words a question loses nothing by dropping. A thread padded with them reads
# as specific and sieves badly: every one of them dilutes the share of its
# wording that any chapter can match.
MAX_THREAD_WORDS = 25


def _compound(description: str) -> str:
    """"" if this is one question, else why it is two."""
    if _COMPOUND.search(description or ""):
        return ("two questions in one: a thread must be a single question, "
                "or nothing can ever answer it")
    return ""


def split_question(description: str) -> str:
    """The first question of a compound one, cut at the join.

    KEPT, NOT REFUSED. Fifteen of his twenty-three open threads were compound,
    and refusing them all would throw away the material rather than fix it -
    while the FIRST half is almost always the thread and the second is the
    model padding: "What is Utarou's plan to create Monster Girls using Legacy
    Skills" AND HOW WILL "Hope react to being named". Cutting at the join
    leaves a question the story can actually answer.

    Mechanical, free, and it loses nothing that matters: if the second half
    was a real thread it is raised again next chapter, where the cap and the
    dedup decide what to do with it.
    """
    return split_questions(description)[0]


def split_questions(description: str) -> list:
    """Both halves of a compound question, first half first.

    "IF THE SECOND HALF WAS A REAL THREAD IT IS RAISED AGAIN NEXT CHAPTER" is
    the assumption `split_question` was built on, and it is the one thing a
    coverage profile may not assume - it is an assumption about a model that
    has already been shown to write these joins, on a profile whose promise is
    that nothing said once goes unrecorded. Worse, the cross-chapter dedup
    would absorb the re-raise into the surviving half if it ever came back.

    So the halves are both returned, and `thread_split` decides how many of
    them the door looks at. Neither is privileged after the cut: each faces
    the length guard, the cap and the dedup on its own.

    THE SECOND HALF NEEDS ITS QUESTION WORD BACK. The regex matches ON the
    join - "and how will" - so the text after it starts "will Hope react",
    which is not a question. The word the join carried is what makes it one.
    """
    text = (description or "").strip()
    m = _COMPOUND.search(text)
    if not m:
        return [text]
    head = text[:m.start()].strip(" ,;:-")
    if len(head.split()) < 4:
        return [text]        # nothing usable before the join; leave it alone
    first = head + ("" if head.endswith("?") else "?")
    # The join itself, minus the "and", opens the second question: "and how
    # will" -> "how will". A join with no question word in it (the second
    # branch of `_COMPOUND`, two question words across a full stop) leaves the
    # tail standing on its own already.
    join = re.sub(r"^\s*and\s+", "", m.group(0), flags=re.I).strip()
    tail = text[m.end():].strip(" ,;:-")
    if not tail or len(tail.split()) < 3:
        return [first]
    second = (f"{join} {tail}" if join else tail)
    return [first, second + ("" if second.endswith("?") else "?")]


# WHAT A THREAD IS NOT. Measured on his first complete 48-chapter run,
# 2026-09-04: 204 open threads, and SIX QUESTION STEMS accounted for 173 of
# them -
#
#     62x  What is the significance of ...     23x  What is the nature of ...
#     55x  What is the reason behind ...       18x  What is the full extent of
#      9x  What is the impact of ...            6x  What are the implications
#
# The payoff check then spent 194 calls and nine and a half minutes closing
# ONE of them, and it was right to: "What is the significance of Kinnby's
# motivation to impress Topman?" has no answer anywhere in the book, ever.
# It is a comprehension question, not a plot thread, and no amount of later
# evidence can settle it.
#
# THE DIFFERENCE IS MECHANICAL. A thread asks for something the story can
# later STATE - an outcome, an identity, a location, a choice, a fate. These
# stems ask for an INTERPRETATION, which the story never states because that
# is the reader's job. So this is a shape rule, like `_compound` and
# `_thread_too_long` beside it: the ask states it and the door enforces it,
# which is the only arrangement that has ever held.
#
# REFUSED, NOT DELETED. It lands in `out.refused` and the run log with its
# reason, like every other door ruling, so a wrongly-refused question is
# visible rather than gone.
_INTERPRETIVE = re.compile(
    r"^\s*(?:what|how)\s+(?:is|are|was|were)\s+(?:the\s+)?"
    r"(?:significance|reason|reasons|nature|full\s+extent|extent|impact|"
    r"impacts|implications|importance|meaning|consequences|long-term)\b",
    re.I)

# A HALF THAT CANNOT STAND UP. `thread_split: both` keeps the tail of a
# compound question, and a tail whose subject is a pronoun lost its subject
# at the cut: "What is the nature of the magical menu? HOW DOES IT FUNCTION?"
# became a row reading "how does it function?", which names nothing and can
# never be answered. Two of his 204 were this.
_ORPHAN_SUBJECT = re.compile(
    r"^\s*(?:and\s+)?(?:how|what|why|when|where|who)\b[^?]*?\b"
    r"(?:it|its|they|them|their|this|that|these|those|he|him|his|she|her)\b",
    re.I)


def _interpretive(description: str) -> str:
    """"" if this asks for something the story can state, else why not."""
    if _INTERPRETIVE.search(description or ""):
        return ("asks for an interpretation rather than an outcome: a thread "
                "must ask something the story can later state")
    return ""


def _orphan(description: str) -> str:
    """"" unless this question's subject is a pronoun and nothing names it.

    A capital inside the question is the cheap test for a name, and a
    question that names somebody stands on its own however it opens - "Why
    did Utarou leave instructions?" is fine. It is the ones naming NOTHING
    that lost their subject to the cut.
    """
    text = (description or "").strip()
    if not text or not _ORPHAN_SUBJECT.search(text):
        return ""
    if any(w[:1].isupper() for w in text.split()[1:]):
        return ""
    return ("its subject is a pronoun with nothing to point at: this is the "
            "tail of a split question and cannot be answered alone")


# WHAT A MODEL WRAPS AN ANSWER IN when nothing shows it the shape. His ruling
# of 2026-09-04: *"no examples going forward for weaker models, and just make
# it so the answers they give are mechanically cleaned"* - which moves this
# work from the prompt to here, where it is a guarantee rather than a request.
#
# WHY THE EXAMPLES HAD TO GO. Four times an example in an ask came back as an
# answer, and the last two are on his record: "The Church forbids its priests
# from carrying steel" is fact 394, in none of his ninety-five chapters, and
# "Who left the sealed letter?" was recorded as a thread of chapter 1.
#
# NONE OF THIS CHANGES WHAT WAS SAID. A label, a bullet, a number and a pair
# of wrapping quotes are packaging; taking them off leaves the claim exactly
# as the model made it, which is what makes it safe to do silently. A claim
# whose MEANING is wrong is refused by the guards below instead.
_LABEL = re.compile(
    r"^(?:fact|claim|event|thread|question|alias|name|entity|"
    r"relationship|answer)\s*[:\u2013-]\s+", re.I)
_BULLET = re.compile(r"^(?:[-*\u2022\u2013]|\(?\d{1,2}[.)])\s+")
_WRAPPED = re.compile(r'^(["\u201c\u2018])(.+)(["\u201d\u2019])$', re.S)


def tidy(text: str) -> str:
    """Packaging off, meaning untouched. Idempotent; never returns nothing.

    Applied at every door, so no ask has to teach a shape with an example -
    the fault that put a fabricated fact and an invented thread on his
    record. If stripping would leave nothing, the original stands and the
    shape guards rule on it as they always did.
    """
    if not isinstance(text, str):
        # A dict or a number is not text; "" is what the shape guards
        # refuse, and refusing one row is this door's whole job.
        return ""
    out = text.strip()
    for _ in range(3):          # a label inside a bullet inside quotes
        before = out
        m = _WRAPPED.match(out)
        if m and m.group(2).strip():
            out = m.group(2).strip()
        out = _BULLET.sub("", out, count=1).strip()
        out = _LABEL.sub("", out, count=1).strip()
        if out == before:
            break
    return out or (text or "").strip()


def _thread_too_long(description: str, limit: int = 0) -> str:
    """"" if this question is short enough to be answerable.

    THE LIMIT IS A DIAL NOW. 25 words is right for an ordinary run and it was
    a constant, so it refused the model's work identically at every profile
    with nothing able to say otherwise - and a refused thread reaches no
    queue, so the material was simply gone.
    """
    try:
        cap = int(limit) if limit else MAX_THREAD_WORDS
    except (TypeError, ValueError):
        cap = MAX_THREAD_WORDS
    n = len((description or "").split())
    if n > cap:
        return (f"{n} words: a thread is a question, not a summary of the "
                "plot")
    return ""


def _is_quotation(con, sentence_id: int, statement: str) -> bool:
    """Is this `fact` just a sentence of the manuscript, copied out?

    THE GATE REWARDS COPYING, which is why this has to be checked separately.
    A verbatim sentence has total content-word overlap with the sentence it
    cites, so it scores 0.75 and promotes, while a genuine restatement scores
    lower. On one real chapter thirteen facts came back as copied prose -
    speech tags, dialogue and all - each one perfectly "anchored".

    Exact substring, on normalised whitespace and quote marks. Deliberately
    narrow: "Timothy is a peasant from Starton" is NOT a copy of "Timothy WAS
    a peasant from Starton, and had offered...", and must not be treated as
    one. Only a claim lifted whole is refused.
    """
    row = con.execute("SELECT source_kind, source_id FROM sentences WHERE id=?",
                      (sentence_id,)).fetchone()
    if not row:
        return False
    from . import anchors
    src = anchors.source_text(con, row["source_kind"], row["source_id"])
    flat = lambda t: " ".join(t.replace("‘", "'").replace("’", "'")
                              .replace("“", '"').replace("”", '"')
                              .split()).strip(" '\"")
    claim = flat(statement)
    return len(claim) > 25 and claim in flat(src)


def _world_of(con: sqlite3.Connection, entity_id: int) -> int:
    """The world an entity belongs to.

    NOT CACHED, deliberately. The obvious cache is keyed on `id(con)`, and a
    connection id is reused once the old connection is collected - so a later
    connection to a DIFFERENT database inherits the mapping, and entity 7
    resolves to the wrong world. That exact shape has already cost a day here.
    This is a lookup on a primary key; it is not worth the hazard.
    """
    r = con.execute("SELECT world_id FROM entities WHERE id=?",
                    (entity_id,)).fetchone()
    return r["world_id"] if r else 0


def _alive(con: sqlite3.Connection, entity_id: int) -> bool:
    """Is this entity still on the record RIGHT NOW?

    THE CALLER RESOLVED THESE IDS MINUTES AGO. A chapter builds its payload,
    then spends the citation check asking a local 24B about a dozen claims one
    at a time - tens of seconds, sometimes minutes - and only then reaches this
    door. He is using the app during all of it, and the queue's whole purpose
    is merging entities: `mentions.merge_entities` deletes the absorbed row.
    An id resolved before that merge is a dangling id after it.

    On 2026-08-31 that killed a 48-chapter run at chapter 15 with a bare
    `FOREIGN KEY constraint failed`, thirteen minutes of GPU time gone and no
    line anywhere saying what had happened. Refusing the row costs one claim;
    raising costs the run. `runner` already promises a failed chapter never
    blocks the rest of a run - this is the same promise one level down, at the
    row.

    NOT following the merge to its target, deliberately: nothing records where
    an absorbed entity went, so "the fact probably belongs to whatever
    swallowed it" would be a guess written into the record. A refusal is
    honest, it is logged, and the next scan of that chapter proposes the claim
    again against the surviving entity.
    """
    if not entity_id:
        return False
    return bool(con.execute("SELECT 1 FROM entities WHERE id=?",
                            (entity_id,)).fetchone())


def refused_before(con: sqlite3.Connection, world_id: int, kind: str,
                   fingerprint: str) -> bool:
    """Has he already ruled this exact thing out?

    THE MEMORY EXISTED AND NOTHING READ IT. `review._remember` wrote a
    rejection for every row he turned away, `anchors._lapse_rejections`
    expired them when their sentence was edited, and `review.rule_block`
    consulted them - but the DOOR never did. So a rejected fact walked back in
    on the next scan and had to be rejected again, which is the friction the
    memory was built to remove. §8.5 of the plan says a rejection sticks until
    the source changes; this is the half that makes it true.

    Matched on the FINGERPRINT alone, not on the sentence: the sentence is
    what decides when a rejection LAPSES, not what it is about. A claim
    re-proposed against a different sentence is the same claim.
    """
    if not fingerprint:
        return False
    return bool(con.execute(
        "SELECT 1 FROM rejections WHERE world_id=? AND target_kind=? AND "
        "fingerprint=? LIMIT 1", (world_id, kind, fingerprint)).fetchone())


def gate_for(kind: str, res) -> str:
    """The quote gate for one kind. Softened where the kind DISTILS.

    `anchors.verify` is a LEXICAL check: at least half a claim's content words
    must appear in the single sentence it cites. That is the right bar for a
    kind that PARAPHRASES one sentence - which is what an event is, and events
    sail through it. A durable FACT is a distillation: it compresses several
    sentences and rewords, so its overlap with any one of them falls below the
    bar by construction. One real chapter proposed five facts and the gate
    refused four, while admitting 106 events from the same text - the record
    filled with events and held no facts at all.

    So a fact HOLDS where another kind is rejected. It enters provisional, and
    because `confidence` re-runs the very same verification when it scores, an
    unbacked fact gets `anchored` 0 and no sources: it lands under every
    oversight bar and waits in the queue. Nothing is lost silently, and
    nothing unverified promotes itself.

    MEASURED BEFORE CHOOSING THIS: letting a fact cite SEVERAL sentences does
    not rescue the refusals - greedy best-of-three coverage for the four
    refused claims was 0.15 to 0.30. The wording genuinely diverges from the
    source, so more citations would not have helped.

    A fabricated sentence NUMBER is still refused outright, at every gate.
    That is a broken reference, not a weak claim.
    """
    gate = res.get("quote_gate", "hold")
    return "hold" if kind == "fact" and gate == "reject" else gate


def _voice_for(con, sent, item, world_id: int = 0) -> tuple:
    """`(voice, speaker_id)` for one claim, and where the two answers meet.

    PYTHON FIRST, always: the sentence is read for quotation marks and an
    attribution, which costs nothing and is right most of the time.

    THE MODEL SECOND, where the profile bought it. `said_by` is on the facts
    ask on Everything and Exacting, and where the model names somebody the
    ROSTER knows, its answer stands - it read the paragraph and this read one
    sentence. A DISAGREEMENT IS NOT A REFUSAL (plan 6.1): it is logged as an
    instrument event, because "how often does the mechanical attribution
    differ from the model's" is a number the Lab wants and nobody has.
    """
    from . import speakers
    sid = sent["id"] if sent else None
    voice, speaker = speakers.voice_of(con, sid, world_id=world_id)
    said_by = item.get("said_by")
    said_by = said_by.strip() if isinstance(said_by, str) else ""
    if not said_by:
        return voice, speaker
    if said_by.lower() in ("narrator", "the narrator", "none", "nobody"):
        # THE MODEL SAYING "narrator" IS AN ANSWER, and it overrides a
        # mechanical `spoken` that came from a quotation mark somewhere else
        # in the sentence.
        if voice == "spoken" and speaker is None:
            return "narrator", None
        return voice, speaker
    told = speakers._who(con, world_id, said_by) if world_id else None
    if told is None:
        return voice, speaker
    if speaker is not None and told != speaker:
        instrument.log(con, "voice-disagreed", target_kind="fact",
                       detail=f"the count read {speaker}, the model said "
                              f"{told} ({said_by!r})")
    # The model read the paragraph; this read one sentence. Its answer stands.
    return ("spoken" if voice == "narrator" else voice), told


def _refile_as_event(con, item, statement, sid, sent, backed, entity_id, *,
                     res, run_id, task) -> int | None:
    """File a momentary claim as an event. Returns the event id, or None
    when there is no chapter to hang one on.

    THE ECHO IS NOT DUPLICATED. Where the nomination matched one of the
    chapter's own events (`echo_event_id`), that event gains this claim's
    citation - which is exactly what `_existing_fact` does for a restated
    fact, applied across the kind boundary the claim was filed on the wrong
    side of. Only a verified citation accumulates, the same rule that path
    follows.
    """
    chapter_id = item.get("chapter_id") or _chapter_of(con, sid)
    echo = item.get("echo_event_id")
    if echo:
        alive = con.execute(
            "SELECT id FROM events WHERE id=? AND status != 'obsolete'",
            (echo,)).fetchone()
        if alive:
            if sent and backed:
                anchors.cite(con, "event", echo, sid)
                confidence.apply(con, "event", echo,
                                 regime=res.get("confidence_regime",
                                                "python"))
            con.commit()
            return echo
    if not chapter_id:
        return None
    story = con.execute(
        "SELECT w.story_id FROM chapters c JOIN works w ON w.id=c.work_id "
        "WHERE c.id=?", (chapter_id,)).fetchone()
    if story is None:
        return None
    voice, speaker = _voice_for(con, sent, item, _world_of(con, entity_id))
    cur = con.execute(
        "INSERT INTO events (story_id, chapter_id, description, voice, "
        "speaker_id, status, origin, model, tier, profile, run_id, via, "
        "created_at) VALUES (?,?,?,?,?,'provisional','ai',?,?,?,?,?,?)",
        (story["story_id"], chapter_id, statement, voice, speaker,
         res.get("model", ""), res.tier, getattr(res, "profile", ""), run_id,
         str(item.get("via") or "scan")[:20], db_next.now()))
    eid = cur.lastrowid
    con.commit()
    if sent:
        anchors.cite(con, "event", eid, sid, primary=True,
                     cited_by=item.get("cited_by") or "lexical",
                     certainty=item.get("certainty"))
    confidence.apply(con, "event", eid,
                     regime=res.get("confidence_regime", "python"))
    return eid


def take_facts(con: sqlite3.Connection, items: list[dict], *, res,
               run_id: int | None = None, task: str = "extract") -> Outcome:
    """Admit proposed facts. `items` are {entity_id, statement, sentence_id,
    stated} as a model proposed them, already mapped to real ids by the caller.
    """
    out = Outcome()
    gate = gate_for("fact", res)
    seen: set[tuple] = set()

    # NEVER DENY A FACT - his ruling of 2026-08-31 for Everything: "never
    # denies any fact, but just keeps 0.49 and below in the queue to be tested
    # by a human eye". `hold` turns THREE of this door's refusals into rows
    # that reach the queue carrying the reason they were held.
    #
    # THREE, not all of them. A fabricated sentence number, an unknown or
    # merged entity, a claim he has already rejected and a sentence of his own
    # prose copied out are not weak claims - the first three are broken
    # references and the last is his own wording handed back to him. Those
    # stay refused at every profile, his ruling on each.
    #
    # A waived row NEVER PROMOTES ITSELF. Two of the three leave a claim that
    # anchors perfectly - a quotation, and a fact attributed to the wrong
    # Julia - so held without that rule they would score their way to canon
    # unread, which is the exact opposite of what he asked for. `facts.waived`
    # carries the reason and `oversight.sweep` skips any row that has one.
    waive = str(res.get("weak_facts", "refuse")).lower() == "hold"
    waived = ""

    for item in items:
        waived = ""
        entity_id = item.get("entity_id")
        # PACKAGING OFF (his ruling, 2026-09-04): no ask teaches the
        # shape with an example any more, so the shape is corrected
        # here instead of requested there.
        statement = tidy(item.get("statement"))
        sid = item.get("sentence_id")
        why = out_of_window(con, entity_id,
                            item.get("chapter_id")
                            or _chapter_of(con, item.get("sentence_id")))
        if why:
            if waive and entity_id and statement:
                # It reaches the queue as what it is: a misattribution for him
                # to reassign, rather than a row nobody ever sees.
                waived = f"outside its active life: {why}"
                _log(con, "waived", run_id, task, target_kind="fact",
                     target_id=entity_id, detail=_why(waived, statement))
            else:
                out.refused.append((item, f"outside its active life: {why}"))
                _log(con, "rejected", run_id, task, target_kind="fact",
                     detail=_why(f"outside its active life: {why}", statement))
                continue
        if not entity_id or not statement:
            # LOGGED, not just counted. Nine facts were refused on a real run
            # and the exception list showed NONE of them, because this was the
            # one refusal that never wrote to the instrument - so "9 refused"
            # in the run log had no matching account anywhere. An unconstrained
            # retry answers with bare strings and the subject is read off the
            # front of the claim; when that misses, this is where it lands.
            why = ("no entity named" if not entity_id
                   else "no statement")
            out.refused.append((item, why))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why(why, statement or str(item.get("trigger_mention")
                                                   or "")))
            continue
        if not _alive(con, entity_id):
            why = "its entity was merged or deleted while this chapter was read"
            out.refused.append((item, why))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why(why, statement))
            continue

        sent = _sentence(con, sid) if sid else None
        if sid and sent is None:
            # A citation to a sentence that does not exist is not a weak fact,
            # it is a fabricated reference. Refused whatever the gate says.
            out.refused.append((item, f"sentence {sid} does not exist"))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why(f"unknown sentence {sid}", statement))
            continue

        subj, pred, obj = nlp.structure(statement)
        if not (pred or obj):
            subj, pred, obj = subj, "", nlp.normalise(statement)

        # ALREADY RULED OUT. Same fingerprint `review._remember` stored, so a
        # claim he turned away does not come back next scan. The world comes
        # from the entity rather than the signature: every caller already
        # resolved the entity, and threading a new argument through four doors
        # to learn something the row already knows is the worse trade.
        if refused_before(con, _world_of(con, entity_id), "fact",
                          nlp.fingerprint(entity_id, pred, obj)):
            out.refused.append((item, "he already rejected this claim"))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why("already ruled out", statement))
            continue

        # 1. Collapse WITHIN the reply. A model restating the same fact twice in
        #    one chapter never produces two rows, and no threshold is involved.
        key = (entity_id, sid, pred, obj)
        if key in seen:
            out.collided.append(entity_id)
            _log(con, "collision", run_id, task, target_kind="fact",
                 target_id=entity_id,
                 detail=_why("restated within one reply", statement))
            continue
        seen.add(key)

        # NO CITATION AT ALL is not a weak claim, it is an unevidenced one.
        # `hold` softens a citation that fails to VERIFY; it cannot soften the
        # absence of one, because there would be nothing for the queue to
        # judge it against - and the prompt's own rule is that a claim you
        # cannot point at a sentence for should not be reported. Softening the
        # fact gate let these through until this was caught: a model naming a
        # sentence that does not exist produces `sentence_id` None, which is
        # indistinguishable here from offering no citation.
        if sent is None and gate != "admit":
            if waive:
                # The one where holding costs nothing: with no citation the
                # row scores `anchored` 0 and lands under every bar on its
                # own, so the queue is where it was always going to end up.
                waived = waived or "no sentence cited"
                _log(con, "waived", run_id, task, target_kind="fact",
                     detail=_why("no sentence cited", statement))
            else:
                out.refused.append((item, "no sentence cited"))
                _log(con, "rejected", run_id, task, target_kind="fact",
                     detail=_why("no sentence cited", statement))
                continue

        # The last-resort length backstop. Shape is handled upstream by
        # `extract._split_claims`, which cuts a paragraph into one claim per
        # sentence rather than refusing it.
        _bad = _too_long(statement) or _welded(statement)
        if _bad:
            if waive:
                # Rough material rather than a finished claim: he asked to see
                # it and cut it himself instead of losing it.
                waived = waived or _bad
                _log(con, "waived", run_id, task, target_kind="fact",
                     detail=_why(_bad, statement))
            else:
                out.refused.append((item, _bad))
                _log(con, "rejected", run_id, task, target_kind="fact",
                     detail=_why(_bad, statement))
                continue

        # A FACT IS A RESTATEMENT, not a quotation. Checked before anything
        # else scores it, because a copied sentence anchors perfectly and
        # would sail through every check after this one.
        if (sent is not None
                and res.get("fact_wording", "must_restate") == "must_restate"
                and _is_quotation(con, sid, statement)):
            out.refused.append((item, "copied from the manuscript, not restated"))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why("copied from the manuscript, not restated",
                             statement))
            continue

        backed = anchors.verify(con, sid, statement) if sent else False
        if not backed and sent is not None:
            # THE CLAIM IS USUALLY RIGHT AND THE POINTER SLIPPED. Look for the
            # sentence that does back it before treating this as a weak fact:
            # a correct claim refused over an off-by-two citation is good work
            # thrown away, and the author cannot tell the two failures apart
            # from the queue.
            moved, score = anchors.relocate(con, sid, statement)
            if moved and moved != sid:
                _log(con, "recited", run_id, task, target_kind="fact",
                     value=round(score, 3),
                     detail=_why("citation moved to the sentence that backs it",
                                 statement))
                # THE LABEL FOLLOWS THE CITATION. `relocate` is the lexical
                # test picking a sentence on word overlap, and it runs AFTER
                # the caller may have set `cited_by` to `model` - so a
                # citation the model chose could be silently moved somewhere
                # the model never looked while the record went on saying
                # "something read both and said this sentence states the
                # claim". That is finding 12d again, running the other way:
                # the default decided what the record said about how a
                # citation was established.
                #
                # A moved citation was established by the words agreeing, so
                # it says `lexical` - and the model's own certainty goes with
                # the pick it was measured on rather than being inherited by
                # a sentence it never saw.
                if item.get("cited_by") == "model":
                    _log(con, "recited", run_id, task, target_kind="fact",
                         detail=_why(
                             "the model's citation did not hold and the words "
                             "chose another sentence", statement))
                    item = {**item, "cited_by": "lexical", "certainty": None}
                sid, sent, backed = moved, _sentence(con, moved), True

        # STILL NOT BACKED BY ANY ONE SENTENCE - it may be a COMPOSITE, a fact
        # that should have been two. Cite every sentence it rests on rather
        # than half of it: a single citation for a composite is HALF RIGHT,
        # which is worse than none, because the author cannot tell an
        # over-packed claim from a hallucinated one by reading it.
        extra: list[int] = []
        if not backed and sent is not None:
            spread = anchors.cover(con, sid, statement)
            if spread:
                sid, extra = spread[0], spread[1:]
                sent, backed = _sentence(con, sid), True
                _log(con, "composite", run_id, task, target_kind="fact",
                     value=len(spread),
                     detail=_why(f"rests on {len(spread)} sentences; consider "
                                 "splitting it", statement))
        # An anchor that was only ever a place to search FROM cannot stand
        # as the citation. If nothing in the chapter backs the claim, the
        # claim has no evidence - and saying so is the whole point of this
        # door.
        if item.get("anchor_only") and not backed:
            out.refused.append((item, "no sentence cited, and none backs it"))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why("no sentence cited, and none backs it", statement))
            continue

        if not backed and gate == "hold":
            # Held, not hidden: it enters and scores 0 on anchoring, so the
            # queue gets it. Recorded so the instrument can say how often the
            # gate is softening rather than refusing.
            _log(con, "held", run_id, task, target_kind="fact",
                 detail=_why("cited sentence does not back the claim; held "
                             "for review", statement))
        if not backed and gate == "reject":
            out.refused.append((item, "cited sentence does not back the claim"))
            _log(con, "rejected", run_id, task, target_kind="fact",
                 detail=_why("cited sentence does not back the claim",
                             statement))
            continue

        # 2. Meet what already exists. A matching fingerprint gains a SOURCE.
        #
        # ONLY IF THE SENTENCE ACTUALLY BACKS IT. This path used to cite
        # whatever the model named, unchecked - so a second proposal of a good
        # fact with a slipped sentence number hung a WRONG source on it, and
        # the review card showed the author "Timothy is a peasant from
        # Starton" evidenced by "the spear ejected itself from his chest".
        # Support accumulating is the point; support accumulating junk is not.
        existing = _existing_fact(con, entity_id, pred, obj, sid, statement)
        if existing is not None:
            if sent and backed and anchors.cite(con, "fact", existing, sid):
                out.sourced.append(existing)
                confidence.apply(con, "fact", existing,
                                 regime=res.get("confidence_regime", "python"))
            else:
                out.collided.append(existing)
                _log(con, "collision", run_id, task, target_kind="fact",
                     target_id=existing,
                     detail=_why("same sentence, reworded", statement))
            continue

        # A MOMENT IS NOT A FACT (2026-09-04, his ruling). The durability
        # check upstream nominated this claim on mechanical cues and the
        # MODEL ruled it `momentary` - a cue alone never reaches this branch.
        # What the verdict does is the profile's dial:
        #
        #   refile   file it as the EVENT it is, on the same citation. Where
        #            the chapter already recorded it as an event (the echo
        #            cue), that event gains the citation instead of a
        #            near-duplicate being minted beside it.
        #   hold     it enters as a fact, waived - the queue gets it with
        #            its reason, and a waived row never promotes itself.
        #
        # After the dedup above on purpose: a restated claim accumulating a
        # citation on an existing row is cheaper and right either way.
        if item.get("durability") == "momentary":
            mode = str(res.get("fact_durability", "off")).lower()
            why_moment = item.get("durability_why") or "reads as a moment"
            if mode == "refile":
                eid = _refile_as_event(con, item, statement, sid, sent,
                                       backed, entity_id, res=res,
                                       run_id=run_id, task=task)
                if eid:
                    out.refiled.append(eid)
                    _log(con, "refiled", run_id, task, target_kind="fact",
                         target_id=eid,
                         detail=_why(f"a moment, not a lasting truth "
                                     f"({why_moment})", statement))
                    continue
                # No chapter to hang an event on: fall through to `hold`,
                # because losing the claim is the one outcome he ruled out.
                mode = "hold"
            if mode == "hold":
                waived = waived or ("reads as a moment, not a lasting "
                                    "truth")
                _log(con, "held", run_id, task, target_kind="fact",
                     detail=_why(f"a moment, not a lasting truth "
                                 f"({why_moment})", statement))

        # WHOSE WORD IS THIS (plan 6.1). 71% of his sentences carry a
        # quotation mark, so most of what the pipeline reads is somebody
        # TALKING - and a thing a character SAYS is a different kind of
        # evidence from a thing the narrator states. The prompt has always
        # said "record the truth itself, not that they said it", which is
        # right for the STATEMENT and threw the attribution away entirely.
        # The columns carry it now, so the statement stays clean and the page
        # can still say "according to Henrek".
        #
        # Mechanical, free, and from the sentence the claim is CITED to - not
        # from the claim's own wording, which is exactly what the prompt asks
        # the model to strip out.
        voice, speaker = _voice_for(
            con, sent, item, _world_of(con, entity_id))
        cur = con.execute(
            "INSERT INTO facts (entity_id, statement, subj, pred, obj, stated, "
            "trigger_mention, waived, voice, speaker_id, status, origin, "
            "model, tier, profile, run_id, via, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,'provisional','ai',?,?,?,?,?,?)",
            (entity_id, statement, subj, pred, obj,
             1 if item.get("stated", True) else 0,
             item.get("trigger_mention", ""), waived[:200], voice, speaker,
             res.get("model", ""), res.tier,
             getattr(res, "profile", ""), run_id,
             # WHICH PASS PROPOSED IT (plan of 2026-09-04): the payload row
             # says, because one take_facts call carries the main pass, the
             # second pass and the sweep together. Unmarked means the main
             # read.
             str(item.get("via") or "scan")[:20], db_next.now()))
        fid = cur.lastrowid
        con.commit()
        if sent:
            # HOW IT WAS ESTABLISHED, MEASURED - not a default parameter.
            # `cited_by` was `item.get("cited_by", "lexical")`, so a citation
            # nothing had verified was filed under the word that means "the
            # words genuinely agree". Eleven primary citations on a
            # 48-chapter run shared ZERO content words with their claim and
            # every one of them said `lexical`; one cited the sentence
            # "Yeah". The caller still speaks for what IT knows - `model`
            # when something read both, `rarity` for the mechanical guess -
            # and only the unlabelled case is decided here, by the same test
            # `confidence` will run.
            how = item.get("cited_by")
            if not how:
                every = [sid, *extra]
                # EVIDENCE IS CUMULATIVE HERE TOO. A composite fact rests on
                # two sentences, each stating half: neither verifies alone and
                # both together do, and `confidence` has known that since it
                # was written. Labelling each half `unverified` on its own
                # would say the pair backs nothing - which is how the first
                # version of this scored a properly cited composite at 0.13.
                # The label answers "do the words agree", and for a composite
                # the answer is yes, in combination.
                agree = (anchors.verify(con, sid, statement)
                         or (len(every) > 1
                             and anchors.backs(con, every, statement)))
                how = "lexical" if agree else "unverified"
            anchors.cite(con, "fact", fid, sid, primary=True, cited_by=how,
                         certainty=item.get("certainty"))
            for other in extra:
                anchors.cite(con, "fact", fid, other,
                             cited_by=item.get("cited_by") or how,
                             certainty=item.get("certainty"))
            # Fill the legacy `chapter_id` cache from the citation that just
            # went in, so the column can never disagree with the thing it
            # caches. See db_next.LEGACY_COLUMNS: the old wiki and timeline
            # read this, `citations` remains the truth, and both go when
            # those surfaces cross over.
            if sent["source_kind"] == "chapter":
                con.execute("UPDATE facts SET chapter_id=? WHERE id=?",
                            (sent["source_id"], fid))
                con.commit()
        confidence.apply(con, "fact", fid,
                         regime=res.get("confidence_regime", "python"))
        out.created.append(fid)

        # Misfiling is measurable at the door: a fact cited to a chapter where
        # its entity is never mentioned is what `ownership` exists to fix.
        if sent and sent["source_kind"] == "chapter":
            seen_here = con.execute(
                "SELECT 1 FROM mentions WHERE entity_id=? AND chapter_id=?",
                (entity_id, sent["source_id"])).fetchone()
            if not seen_here:
                _log(con, "misfiled", run_id, task, target_kind="fact",
                     target_id=fid,
                     detail=f"entity not mentioned in chapter {sent['source_id']}")
    con.commit()
    return out


# --------------------------------------------------------------------------
# Threads - where the cap actually bites
# --------------------------------------------------------------------------
# HOW MUCH OF A QUESTION A FACT HAS TO ACCOUNT FOR before it is worth
# calling an answer. A placeholder like every other number in this rebuild,
# and set where it is because a question and its answer share their SUBJECT
# and their topic words while the interrogative scaffolding ("who", "how
# will", "specifically") is stripped by `nlp.question_core` before this sees
# either. Below it the pair is two sentences about one character.
ANSWERED_MATCH = 0.55
# How many candidate facts a question is allowed to take to the model. The
# question is "do any of these answer it", and a list longer than this is a
# different, harder question that a 14B answers worse.
ANSWER_CANDIDATES = 5


def answering_facts(con: sqlite3.Connection, world_id: int, description: str,
                    entity_ids=()) -> list:
    """Facts already on the record that may answer this question.

    HIS NOTE 2026-09-02: *"there's some questions being asked that are
    answered by the facts of the situation."* A thread is a question the
    story RAISES and has not yet answered — so a question the record can
    already answer was never a thread, and opening one puts a permanent
    "unresolved" mark on something the wiki knows perfectly well.

    MECHANICAL AND FREE, and a NOMINATION rather than a verdict: it compares
    the question's core against each fact's statement, which is the same
    sketch comparison the duplicate check uses, on the same stripped form.
    Whether a fact genuinely ANSWERS a question is semantic, and that is what
    the dial buys.
    """
    core = nlp.question_core(description or "")
    if not core.strip():
        return []
    sk = nlp.sketch(core)
    ids = [int(i) for i in entity_ids if i]
    where, args = "e.world_id=?", [world_id]
    if ids:
        where += f" AND f.entity_id IN ({','.join('?' * len(ids))})"
        args += ids
    scored = []
    for r in con.execute(
            "SELECT f.id, f.statement, f.entity_id FROM facts f "
            f"JOIN entities e ON e.id=f.entity_id WHERE {where} AND "
            "f.status != 'obsolete'", args):
        s = nlp.similarity(nlp.sketch(r["statement"] or ""), sk)
        if s >= ANSWERED_MATCH:
            scored.append((s, dict(r)))
    scored.sort(key=lambda x: -x[0])
    return [dict(r, match=round(s, 3))
            for s, r in scored[:ANSWER_CANDIDATES]]


def _answer_chapter(con: sqlite3.Connection, fact_id: int):
    """`(chapter_id, ordinal, sentence_id)` of a fact's earliest citation.

    The chapter is what decides which of his three outcomes applies, and the
    sentence is what becomes the payoff citation.
    """
    row = con.execute(
        "SELECT ch.id, ch.ordinal, c.sentence_id FROM citations c "
        "JOIN sentences s ON s.id=c.sentence_id "
        "JOIN chapters ch ON ch.id=s.source_id "
        "WHERE c.target_kind='fact' AND c.target_id=? AND "
        "s.source_kind='chapter' ORDER BY ch.ordinal, c.id LIMIT 1",
        (fact_id,)).fetchone()
    return (row["id"], row["ordinal"], row["sentence_id"]) if row \
        else (None, None, None)


def _world_of_story(con: sqlite3.Connection, story_id: int) -> int:
    row = con.execute("SELECT world_id FROM stories WHERE id=?",
                      (story_id,)).fetchone()
    return row["world_id"] if row else 0


def take_threads(con: sqlite3.Connection, items: list[dict], *, res,
                 story_id: int, run_id: int | None = None,
                 task: str = "extract", judge=None, same=None,
                 shape=None) -> Outcome:
    """Admit proposed threads.

    Opening a thread used to be the one wholly unguarded write in the app: no
    dedup, no ruling, and a per-chapter cap that existed only in the prompt.
    That produced 104 threads, 98 machine-made, with visible duplicate pairs.
    Here the cap is enforced and near-duplicates gain a source instead of a row.

    THREE RULINGS ARE HANDED IN rather than made here, because this module
    is the door and has never asked a model anything: `judge` says whether
    the record already answers a question, `same` says whether two questions
    are one, and `shape` says which questions the book could answer at all.
    Each is a nomination the mechanics made first; each is absent on a
    profile that did not buy it, and an absent ruling leaves the mechanical
    outcome standing - which is what happened before the ruling existed.
    """
    out = Outcome()
    world_id = _world_of_story(con, story_id)
    # THE CUT HAPPENS BEFORE THE LOOP, so a compound question can become two
    # items and each faces the whole door on its own - the cap, the dedup and
    # the length guard. Doing it inside the loop is what made the second half
    # unreachable: there was nowhere for a second row to go.
    split = str(res.get("thread_split", "first")).lower()
    try:
        words = int(res.get("thread_words", MAX_THREAD_WORDS))
    except (TypeError, ValueError):
        words = MAX_THREAD_WORDS
    spread = []
    for item in items:
        desc = tidy(item.get("description"))
        halves = split_questions(desc) if desc else [desc]
        if len(halves) > 1:
            if split == "both":
                _log(con, "cut", run_id, task, target_kind="thread",
                     detail=_why("two questions in one; both kept", desc))
            else:
                _log(con, "cut", run_id, task, target_kind="thread",
                     detail=_why("two questions in one; kept the first", desc))
                halves = halves[:1]
        for half in halves:
            spread.append({**item, "description": half})

    # THE SHAPE CUE, AND WHO RULES ON IT. `_interpretive` and `_orphan` are
    # the six-word test and the pronoun test: on his record they removed 170
    # of 204 junk questions, and they stay. What `thread_shape` decides is
    # whether that test is the VERDICT or a nomination. On `ask`, every
    # candidate the test marks is put to the model in ONE question for the
    # chapter - can the book state an answer to this? - and the model rules;
    # the reread has treated the same mark as a note rather than the answer
    # since it was written, and the door now agrees with it where the
    # profile pays for the agreement.
    #
    # AN ABSENT RULING LEAVES THE REFUSAL STANDING. If the question was not
    # asked - no callback, or the call failed - the candidate is refused as
    # it was before the ruling existed, and the log says the ruling did not
    # run. Admitting 170 junk questions because a model was down would be the
    # cue deciding the opposite of what it says.
    shape_mode = str(res.get("thread_shape", "refuse")).lower()
    cues = [(_interpretive(tidy(it.get("description")))
             or _orphan(tidy(it.get("description")))) for it in spread]
    ruled = None
    if shape_mode == "ask" and shape is not None and any(cues):
        marked = [tidy(it.get("description"))
                  for it, cue in zip(spread, cues) if cue]
        try:
            verdicts = shape(marked)
        except Exception:                                     # noqa: BLE001
            verdicts = None
        if isinstance(verdicts, (list, tuple)) and len(verdicts) == len(marked):
            ruled = iter(list(verdicts))
    for item, cue in zip(spread, cues):
        desc = tidy(item.get("description"))
        sid = item.get("sentence_id")
        chapter = item.get("planted_chapter")
        if not desc:
            out.refused.append((item, "empty description"))
            continue
        if cue:
            kept = bool(next(ruled)) if ruled is not None else False
            if kept:
                _log(con, "overruled", run_id, task, target_kind="thread",
                     detail=_why("shape cue; the model ruled the book can "
                                 "answer it", desc))
            else:
                why = cue if (shape_mode != "ask" or shape is None) \
                    else cue + "; the ruling did not run" if ruled is None \
                    else cue + "; the model agreed"
                out.refused.append((item, why))
                _log(con, "rejected", run_id, task, target_kind="thread",
                     detail=_why(why, desc))
                continue

        sent = _sentence(con, sid) if sid else None
        if sid and sent is None:
            out.refused.append((item, f"sentence {sid} does not exist"))
            _log(con, "rejected", run_id, task, target_kind="thread",
                 detail=_why(f"unknown sentence {sid}", desc))
            continue

        # ONE QUESTION, AND A SHORT ONE. The shape guards `_welded` and
        # `_too_long` have protected facts since the door was built and
        # threads had none at all - so a real run produced questions like
        # "What is Utarou's specific plan to create Monster Girls using Legacy
        # Skills AND HOW WILL Hope react to being named", 43 words and two
        # questions welded together.
        #
        # THIS IS WHY THREADS DO NOT CLOSE. A compound question cannot be
        # settled - answer either half and the other half is still open - so
        # it stays open for the life of the book however well the payoff check
        # reads. Fifteen of his twenty-three open threads were this shape.
        #
        # CUT, NOT REFUSED, where there is a usable question in front of the
        # join: refusing all fifteen would throw the material away instead of
        # fixing it. What survives the cut still has to pass the length guard.
        # ALREADY CUT ABOVE, and this is the belt to that brace: a half
        # that is somehow still compound - two question words either side of
        # a full stop, which the cut declines to split - is refused here as
        # it always was.
        bad = _compound(desc) or _thread_too_long(desc, words)
        if bad:
            out.refused.append((item, bad))
            _log(con, "rejected", run_id, task, target_kind="thread",
                 detail=_why(bad, desc))
            continue

        # Cross-chapter near-duplicates: the same plot question raised twice.
        # EARLIEST WINS - the later one becomes a citation on the first.
        #
        # COMPARED ON THE QUESTION'S CORE, and at a lower bar than everything
        # else. Measured on his record: the relocation question was recorded
        # three times, in chapters 9, 11 and 16, and the closest pair scored
        # 0.58 against a door bar of 0.75 - so all three entered. A question
        # carries scaffolding no other kind has ("How will X SPECIFICALLY
        # ..."), which is shared noise between unrelated threads and dilutes
        # the words that actually distinguish them. Stripping it lifted that
        # pair to 0.67, which is why the bar moves too.
        sk = nlp.sketch(nlp.question_core(desc))
        match = None
        for r in con.execute(
                "SELECT id, description, planted_chapter FROM threads WHERE "
                "story_id=? AND status != 'obsolete' "
                "ORDER BY planted_chapter, id", (story_id,)):
            other = nlp.sketch(nlp.question_core(r["description"]))
            if nlp.similarity(other, sk) >= THREAD_MATCH:
                match = r
                break
        if match is not None:
            # A NOMINATION, NOT A VERDICT (2026-09-04). Two short questions
            # that share a proper name share most of their sketch, so the
            # bar merged "where is her brother" with "why did she leave" and
            # nothing he could act on ever saw it. Where the profile bought
            # the reread (`same` is handed in), the pair is put to the model
            # as one small question and the model rules; a no admits the
            # question as its own row. Where it did not, or the ruling did
            # not run, the fold stands as it always did - and either way it
            # is RECORDED as an accepted proposal on the earlier thread, so
            # it is a decision on the record rather than a line in the
            # instrument log.
            verdict = None
            if same is not None:
                try:
                    verdict = same(desc, match["description"])
                except Exception:                             # noqa: BLE001
                    verdict = None
            if verdict is False:
                _log(con, "overruled", run_id, task, target_kind="thread",
                     target_id=match["id"],
                     detail=_why(f"nominated as a duplicate of thread "
                                 f"{match['id']}; the model ruled it a "
                                 "different question", desc))
            else:
                if sent and anchors.cite(con, "thread", match["id"], sid):
                    out.sourced.append(match["id"])
                else:
                    out.collided.append(match["id"])
                how = ("the model agreed" if verdict is True
                       else "the ruling did not run" if same is not None
                       else "by wording alone")
                _log(con, "collision", run_id, task, target_kind="thread",
                     target_id=match["id"],
                     detail=_why(f"same question, later chapter; {how}",
                                 desc))
                con.execute(
                    "INSERT INTO proposals (world_id, target_kind, "
                    "target_id, action, proposed, reason, run_id, status, "
                    "created_at) VALUES (?,'thread',?,'fold',?,?,?,"
                    "'accepted',?)",
                    (world_id, match["id"], desc,
                     f"asks the same question as thread {match['id']}, "
                     f"{how}; kept as a source of it", run_id,
                     db_next.now()))
                continue

        # DOES THE RECORD ALREADY ANSWER IT? (plan 8, his note 2026-09-02:
        # "there's some questions being asked that are answered by the facts
        # of the situation"). A thread is a question the story RAISES and has
        # NOT yet answered, so a question the wiki can already answer was
        # never a thread — and opening one puts a permanent "unresolved" mark
        # on something the record knows perfectly well.
        #
        # HIS RULING, 2026-09-02, three outcomes and they are not the same:
        #
        #   answered by an EARLIER chapter -> not a thread at all. Logged,
        #       never admitted: the story had already settled it before this
        #       chapter asked, so it was never an open question.
        #   answered by THIS chapter       -> admitted CLOSED, with the
        #       answering fact's sentence as its payoff citation, so the wiki
        #       can list the questions the book asks AND answers.
        #   answered LATER                 -> not visible from here; the
        #       payoff pass closes it, exactly as before.
        #
        # `judge` is passed IN rather than called from here. This module is
        # the door and has never asked a model anything: `extract` owns the
        # calls, `intake` owns the rulings, and inverting that to save one
        # parameter would put a second model-calling path in the one place
        # every model-made row has to pass through.
        answer = None
        mode = str(res.get("thread_answered", "mechanical")).lower()
        if mode != "off":
            cands = answering_facts(con, world_id, desc,
                                    item.get("entity_ids") or ())
            if cands and mode == "ask" and judge is not None:
                answer = judge(desc, cands)
            elif cands:
                # A STRONG MECHANICAL MATCH RULES ALONE where the profile did
                # not buy the reading — and only a strong one. The bar to
                # ACT on a match is above the bar to nominate it, because
                # acting means refusing a thread outright.
                best = cands[0]
                answer = best if best["match"] >= ANSWERED_MATCH + 0.15 \
                    else None
        if answer:
            a_ch, a_ord, a_sent = _answer_chapter(con, answer["id"])
            this_ord = con.execute(
                "SELECT ordinal FROM chapters WHERE id=?",
                (chapter,)).fetchone() if chapter else None
            this_ord = this_ord["ordinal"] if this_ord else None
            if a_ord is not None and this_ord is not None and a_ord < this_ord:
                out.refused.append(
                    (item, "the record already answers this, in chapter "
                           f"{a_ord:g}"))
                _log(con, "rejected", run_id, task, target_kind="thread",
                     detail=_why(f"answered in chapter {a_ord:g} by fact "
                                 f"{answer['id']}", desc))
                continue

        # THE CAP, LAST OF ALL. It ran FIRST until 2026-09-04, so with a cap
        # of two the model's first two candidates could both be duplicates of
        # threads already open, or questions the record had already settled -
        # and the genuinely new third and fourth were logged `cap_exceeded`
        # and lost. The cap exists to stop a model inventing a plot question
        # per paragraph, not to spend its budget on the candidates the door
        # was about to refuse anyway.
        #
        # Counted straight from the database, with no running tally beside
        # it: each insert below commits, so the count is already current and
        # a second counter would count this reply's own rows twice. AND
        # RETIRED ROWS DO NOT COUNT - a question the reread ruled was never a
        # thread must not hold a place against a real one.
        if chapter:
            already = con.execute(
                "SELECT COUNT(*) c FROM threads WHERE planted_chapter=? AND "
                "status != 'obsolete'", (chapter,)).fetchone()["c"]
            # FROM THE CHAPTER'S LENGTH, his ruling of 2026-09-04. A flat two
            # offered a 476-word chapter and a 2,026-word one the same budget;
            # one per 500 words gives his book 1 to 4 with a median of 2.
            cap = thread_cap(con, chapter, res)
            if already >= cap:
                out.capped += 1
                _log(con, "cap_exceeded", run_id, task, target_kind="thread",
                     detail=_why(f"chapter {chapter} already has {already}, "
                                 f"cap is {cap}", desc),
                     value=already + 1)
                continue

        cur = con.execute(
            "INSERT INTO threads (story_id, description, planted_chapter, "
            "status, origin, model, tier, profile, run_id, via, created_at) "
            "VALUES (?,?,?,'provisional','ai',?,?,?,?,?,?)",
            (story_id, desc, chapter, res.get("model", ""), res.tier,
             getattr(res, "profile", ""), run_id,
             str(item.get("via") or "scan")[:20], db_next.now()))
        tid = cur.lastrowid
        con.commit()
        if sent:
            anchors.cite(con, "thread", tid, sid, primary=True)
        # ASKED AND ANSWERED IN ONE CHAPTER. Admitted closed rather than
        # refused, because "the book asks this and answers it here" is worth
        # keeping — it is the shape of a scene that pays off immediately, and
        # a wiki that lists those is more useful than one that lists only the
        # questions still hanging.
        if answer:
            _a_ch, _a_ord, a_sent = _answer_chapter(con, answer["id"])
            con.execute(
                "UPDATE threads SET thread_state='paid_off', "
                "resolved_chapter=? WHERE id=?", (chapter, tid))
            if a_sent:
                anchors.cite(con, "thread", tid, a_sent, role="payoff",
                             cited_by="model" if mode == "ask" else "rarity")
            _log(con, "repaired", run_id, task, target_kind="thread",
                 target_id=tid,
                 detail=_why("raised and answered in the same chapter", desc))
        confidence.apply(con, "thread", tid,
                         regime=res.get("confidence_regime", "python"))
        out.created.append(tid)
    con.commit()
    return out


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------
# THE ONE RELATIONSHIP VOCABULARY, carried across from the old pipeline
# rather than reinvented: `extraction.REL_TYPES` plus the catch-all. A free
# string here would put "friend", "friends", "friendly" and "ally" in four
# rows that no query can ever join up again.
# THE TABLE IS THE AUTHORITY (plan section 7). These two names stay because
# `extraction.py` and three tests import them, and they are now VIEWS of the
# table rather than a second copy of the vocabulary.
REL_TYPES = ties.TYPES

# TYPES WHERE ORDER IS THE MEANING. "Utarou has Perfect Immortality" does not
# reverse - the other direction is nonsense - so these must NOT be normalised
# into id order the way a mutual tie is. `directed_from` records which end the
# arrow leaves.
#
# `has` exists because a character's tie to a SKILL, an item or a title had
# nowhere to go: the vocabulary was entirely person-to-person, so the model
# filed "Utarou possesses the skill Perfect Immortality" as `other` and the
# meaning was lost.
DIRECTED = ties.DIRECTED


def take_relationships(con: sqlite3.Connection, items: list[dict], *, res,
                       run_id: int | None = None,
                       task: str = "extract") -> Outcome:
    """Admit proposed relationships. `items` are
    {entity_a, entity_b, type, note, sentence_id, chapter_id}.

    THIS DOOR DID NOT EXIST. The scan asked the model for relationships on
    every chapter, parsed the answer, and dropped it - twelve seconds of a
    sixty-six second chapter spent on output that went in the bin, while
    `oversight.KINDS` and `review.TABLE` both already listed `relationship`
    as a reviewable kind and found nothing to review.

    A relationship is between TWO entities, so it needs both to exist: a name
    the roster does not know is a refusal, not a silent half-edge.
    """
    out = Outcome()
    seen: set[tuple] = set()
    for item in items:
        a, b = item.get("entity_a"), item.get("entity_b")
        rtype = ties.clean(item.get("type") or "other")
        if not a or not b:
            out.refused.append((item, "one or both entities are unknown"))
            _log(con, "rejected", run_id, task, target_kind="relationship",
                 detail=_why("unknown entity", str(item.get("note") or "")))
            continue
        # BOTH ENDS RE-CHECKED AT THE DOOR, for the reason `_alive` gives: the
        # ids arrived here minutes after they were resolved, and a merge in the
        # queue since then leaves one dangling. Two FKs, so twice the chance.
        if not (_alive(con, a) and _alive(con, b)):
            why = "an entity was merged or deleted while this chapter was read"
            out.refused.append((item, why))
            _log(con, "rejected", run_id, task, target_kind="relationship",
                 detail=_why(why, str(item.get("note") or "")))
            continue
        if a == b:
            out.refused.append((item, "an entity cannot relate to itself"))
            continue
        # THE TABLE DECIDES (plan section 7). It replaces two hand-rolled
        # guards - "`has` is for things, not people" and "a mutual tie joins
        # two of a kind" - and answers a third question neither could: WHICH
        # WAY ROUND the ends go.
        #
        # TWENTY OF FIFTY REFUSALS on his record were the first of those, and
        # every one was a real tie the vocabulary had nowhere to put: Utarou
        # owns Rhiney, May tames Rhinoplasty. `pet`, `guardian`, `serves`,
        # `member_of`, `leads`, `is_from`, `lives_in` and `located_in` are
        # where they land now.
        #
        # AND A TIE THAT FITS NOTHING IS NOT REFUSED. It becomes `other`
        # carrying its note, because the model committed to a real
        # relationship and losing it is worse than filing it imprecisely
        # (rule 4). The refusal that remains is the one about the ROW, not
        # about the vocabulary: an entity that is gone, a fabricated sentence.
        kinds = {r["id"]: (r["type"] or "") for r in con.execute(
            "SELECT id, type FROM entities WHERE id IN (?,?)", (a, b))}
        placed, swap, why_place = ties.place(
            rtype, kinds.get(a, ""), kinds.get(b, ""))
        if swap:
            # "Dryholm is Henrek's home town" and "Henrek is from Dryholm" are
            # the same fact; a model asked for one gives whichever the
            # sentence puts first. Reading its answer is not correcting it.
            a, b = b, a
            _log(con, "repaired", run_id, task, target_kind="relationship",
                 detail=_why(why_place, rtype))
        if placed != rtype:
            # NOMINATED, NOT DROPPED. It lands as `other` with the reason on
            # the instrument, so the Lab can count how often the vocabulary
            # still runs out and `secondlook` can put the survivors to the
            # model where the profile buys that.
            _log(con, "misfiled", run_id, task, target_kind="relationship",
                 detail=_why(why_place, str(item.get("note") or "")))
            out.retyped += 1
            # AND THE END THAT DID NOT FIT IS NOMINATED (plan 4.4). A tie
            # sent to `other` is usually not a wrong TIE but a wrong KIND:
            # `Utarou leads Dryholm Watch` fails only because the Watch is
            # filed `concept`, which is where the entities ask puts anything
            # it was unsure about. Saying nothing here loses the one moment
            # the record had a concrete reason to doubt that kind.
            #
            # ONLY A KIND THE RECORD IS ALREADY UNSURE ABOUT. `concept` is
            # the bucket the entities ask fills whenever it does not know —
            # 60% of his first complete run — so doubting one costs nothing.
            # A `character` was positively typed, and "Utarou has Henrek" is
            # the TIE being wrong, not Henrek being an item: nominating him
            # would let a bad relationship retype a real person. The cue
            # nominates; it does not get to choose what it nominates about.
            a_wrong, b_wrong = ties.misfits(rtype, kinds.get(a, ""),
                                            kinds.get(b, ""))
            if a_wrong and (kinds.get(a) or "concept") == "concept":
                out.retype_nominees.add(a)
            if b_wrong and (kinds.get(b) or "concept") == "concept":
                out.retype_nominees.add(b)
        rtype = placed
        ch = item.get("chapter_id") or _chapter_of(con, item.get("sentence_id"))
        why = out_of_window(con, a, ch) or out_of_window(con, b, ch)
        if why:
            out.refused.append((item, f"outside its active life: {why}"))
            _log(con, "rejected", run_id, task, target_kind="relationship",
                 detail=_why(f"outside its active life: {why}", rtype))
            continue
        sid = item.get("sentence_id")
        sent = _sentence(con, sid) if sid else None
        if sid and sent is None:
            out.refused.append((item, f"sentence {sid} does not exist"))
            _log(con, "rejected", run_id, task, target_kind="relationship",
                 detail=_why(f"unknown sentence {sid}", rtype))
            continue
        # Mutual ties are ONE edge whichever way round they arrive - A-ally-B
        # and B-ally-A - and the table's UNIQUE is on the ORDERED pair, so
        # normalising here is what actually prevents the mirrored duplicate.
        # A DIRECTED tie must survive that normalisation intact, or "Utarou
        # has Perfect Immortality" comes back as the skill owning the man.
        directed = rtype in DIRECTED
        lo, hi = (a, b) if (directed or a <= b) else (b, a)
        key = (lo, hi, rtype)
        if key in seen:
            out.collided.append(0)
            _log(con, "collision", run_id, task, target_kind="relationship",
                 detail=_why("restated within one reply", rtype))
            continue
        seen.add(key)
        existing = con.execute(
            "SELECT id FROM relationships WHERE entity_a=? AND entity_b=? "
            "AND type=?", (lo, hi, rtype)).fetchone()
        if existing:
            # Already on the record: cite the new sentence at it rather than
            # filing a second edge. Support accumulates; edges do not.
            if sent:
                anchors.cite(con, "relationship", existing["id"], sid)
                confidence.apply(con, "relationship", existing["id"],
                                 regime=res.get("confidence_regime", "python"))
            out.sourced.append(existing["id"])
            continue
        cur = con.execute(
            "INSERT INTO relationships (entity_a, entity_b, type, note, "
            "directed_from, first_seen_chapter, status, origin, model, tier, "
            "profile, run_id, via, created_at) "
            "VALUES (?,?,?,?,?,?,'provisional','ai',?,?,?,?,?,?)",
            (lo, hi, rtype, (item.get("note") or "").strip(),
             lo if directed else None,
             item.get("chapter_id"), res.get("model", ""), res.tier,
             getattr(res, "profile", ""), run_id,
             str(item.get("via") or "scan")[:20], db_next.now()))
        rid = cur.lastrowid
        con.commit()
        if sent:
            anchors.cite(con, "relationship", rid, sid, primary=True)
        confidence.apply(con, "relationship", rid,
                         regime=res.get("confidence_regime", "python"))
        out.created.append(rid)
    con.commit()
    return out


def take_aliases(con: sqlite3.Connection, items: list[dict], *, res,
                 world_id: int, text: str = "", run_id: int | None = None,
                 task: str = "extract") -> Outcome:
    """Admit other names for entities already on the record.

    THE ASK CAME BACK IN 2026-08-31, having been dropped in the rebuild.
    v0.3.0 collected `new_aliases` and `situational` ones and the new pipeline
    asked for neither, so 48 chapters produced eleven aliases - all of them
    from mechanical name-containment, none situational.

    The guards here are the ones that matter for a name:

      - it must name an entity ALREADY ON THE RECORD. An alias is a second
        name for a known thing; if the thing is unknown this is an entity
        proposal wearing the wrong hat, and the entities call is where that
        belongs.
      - it must not BE the entity's name, or one it already carries.
      - it must actually appear in the chapter. A model asked for other names
        will happily supply one the book never uses, and an alias nothing
        says is worse than no alias: `mentions` counts it, so it inflates how
        present an entity looks.
      - it must not already name a DIFFERENT entity. "Julia" cannot become an
        alias of "Pink Julia" while a Julia exists in her own right; that is a
        merge, and a merge is a human ruling.
    """
    out = Outcome()
    for item in items:
        who = (item.get("entity") or "").strip()
        alias = tidy(item.get("alias"))
        scope = (item.get("scope") or "always").strip().lower()
        if scope not in ("always", "situational"):
            scope = "always"
        if not who or not alias:
            out.refused.append((item, "an alias needs both names"))
            continue
        row = con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND "
            "name=? COLLATE NOCASE", (world_id, who)).fetchone()
        if row is None:
            out.refused.append((item, f"{who!r} is not on the record"))
            _log(con, "rejected", run_id, task, target_kind="alias",
                 detail=_why(f"unknown entity {who!r}", alias))
            continue
        if alias.lower() == row["name"].lower():
            out.refused.append((item, "that is the entity's own name"))
            continue
        clash = con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND "
            "name=? COLLATE NOCASE AND id!=?",
            (world_id, alias, row["id"])).fetchone()
        if clash is not None:
            # Two entities, one name: that is a MERGE and a person rules on it.
            out.refused.append(
                (item, f"{alias!r} is already {clash['name']!r} in its own right"))
            _log(con, "collision", run_id, task, target_kind="alias",
                 target_id=row["id"],
                 detail=_why(f"{alias!r} names another entity", alias))
            continue
        # IT MUST ACTUALLY APPEAR. A model asked for other names will supply
        # one the book never uses, and an alias nothing says is worse than no
        # alias: `mentions` counts it, so it inflates how present an entity
        # looks. That is exactly how `Wyvern cave` came to carry 43 mentions
        # of a creature.
        if text and not re.search(rf"\b{re.escape(alias)}\b", text,
                                  re.IGNORECASE):
            out.refused.append((item, "that name is not in this chapter"))
            _log(con, "rejected", run_id, task, target_kind="alias",
                 detail=_why("not used in this chapter", alias))
            continue
        if con.execute("SELECT 1 FROM aliases WHERE entity_id=? AND "
                       "alias=? COLLATE NOCASE",
                       (row["id"], alias)).fetchone():
            out.collided.append(row["id"])
            continue
        con.execute(
            "INSERT INTO aliases (entity_id, alias, scope, status, origin, "
            "model, tier, profile, run_id, via, created_at) VALUES "
            "(?,?,?,'provisional','ai',?,?,?,?,?,?)",
            (row["id"], alias, scope, res.get("model", ""), res.tier,
             getattr(res, "profile", ""), run_id,
             str(item.get("via") or "scan")[:20], db_next.now()))
        out.created.append(con.execute(
            "SELECT last_insert_rowid() i").fetchone()["i"])
    con.commit()
    return out


def take_events(con: sqlite3.Connection, items: list[dict], *, res,
                story_id: int, run_id: int | None = None,
                task: str = "extract") -> Outcome:
    out = Outcome()
    seen: set[tuple] = set()
    for item in items:
        desc = tidy(item.get("description"))
        sid = item.get("sentence_id")
        if not desc:
            out.refused.append((item, "empty description"))
            continue
        sent = _sentence(con, sid) if sid else None
        if sid and sent is None:
            out.refused.append((item, f"sentence {sid} does not exist"))
            _log(con, "rejected", run_id, task, target_kind="event",
                 detail=_why(f"unknown sentence {sid}", desc))
            continue
        # AN EMPTY STRING IS NOT A DATE. It reads as "one was recorded"
        # everywhere downstream - the timeline then holds an event it cannot
        # place and cannot show as undated either. At the DOOR, because that
        # is where a rule stops being a request.
        when = (item.get("in_world_date") or "").strip() or None

        key = (sid, nlp.normalise(desc))
        if key in seen:
            out.collided.append(0)
            _log(con, "collision", run_id, task, target_kind="event",
                 detail=_why("restated within one reply", desc))
            continue
        seen.add(key)

        # WHOSE ACCOUNT THIS IS (plan 6.1). `events.voice` and
        # `events.speaker_id` have been in the schema since the rebuild
        # started, `review` renders voice for facts AND events, and the event
        # door never set either — so an event a character merely CLAIMED
        # happened was recorded in the same ink as one the narration states.
        # The sentence was already read three lines above; only the reading
        # was missing.
        world_id = con.execute("SELECT world_id FROM stories WHERE id=?",
                               (story_id,)).fetchone()
        voice, speaker = _voice_for(con, sent, item,
                                    world_id=world_id["world_id"]
                                    if world_id else 0)
        cur = con.execute(
            "INSERT INTO events (story_id, chapter_id, description, "
            "in_world_date, voice, speaker_id, status, origin, model, tier, "
            "profile, run_id, via, created_at) "
            "VALUES (?,?,?,?,?,?,'provisional','ai',?,?,?,?,?,?)",
            (story_id, item.get("chapter_id"), desc, when, voice, speaker,
             res.get("model", ""), res.tier, getattr(res, "profile", ""), run_id,
             str(item.get("via") or "scan")[:20], db_next.now()))
        eid = cur.lastrowid
        con.commit()
        if sent:
            anchors.cite(con, "event", eid, sid, primary=True)
        confidence.apply(con, "event", eid,
                         regime=res.get("confidence_regime", "python"))
        out.created.append(eid)
    con.commit()
    return out
