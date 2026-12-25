"""Checking thread marks: a targeted reread of what the extractor opened.

His ask: *"a Thread Mark LLM check, something that checks all existing thread
marks for validity, adding specificity, the works. A targeted reread of every
mark (or just selected ones most likely)."*

PROPOSALS ONLY. Nothing here changes a row - his ruling, and it is what gives a
call that touches the most damaged table in the database no blast radius at all.
That is also why it can run at any oversight level: the worst a wrong answer
costs is a rejected card.

THE SHAPE IS MECHANICAL CANDIDATES -> ONE SMALL QUESTION, his standing rule.
Python finds the duplicate candidates by sketch similarity before any call is
made, and the model is asked only about the pairs Python could not settle. A
model asked "are any of these 104 threads duplicates" gives a worse answer than
one asked "are these two the same question, yes or no".
"""
import json
import re
import sqlite3

from . import anchors, call, db_next, instrument, nlp, runlog

NL = chr(10)

# Two threads this similar are candidates. Below it Python is confident they
# differ and never asks; above it, intake would already have merged them at
# insert. This band is the genuinely ambiguous middle.
CANDIDATE_LOW = 0.35
CANDIDATE_HIGH = 0.75

SCHEMA = {
    "type": "object",
    "properties": {"threads": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "real": {"type": "boolean"},
            "sharper": {"type": "string"},
            "duplicate_of": {"type": "integer"},
            "why": {"type": "string"},
        },
        "required": ["id", "real"]}}},
    "required": ["threads"]}

# THE CRITERION IS STATED KEEP-FIRST, AND THAT IS THE WHOLE FIX (2026-09-06).
# The 24B run inverted it wholesale: 8 of the 33 threads it retired came back
# reading *"This asks what Utarou will DO - an action/choice that future
# chapters can answer. Not a thread about meaning or significance"*, which is
# this paragraph's own vocabulary with the two halves swapped. It kept the
# interpretive ones for the same reason, in the same call - *"asks about the
# NATURE and DEVELOPMENT of their dynamic"* - so it had not misread the words,
# it had misread which side they were on.
#
# The old wording opened on three negatives ("is not a thread" three times)
# and reached the KEEP case in a subordinate clause halfway down. A smaller
# model reads the last strong association, not the sentence structure. So the
# keep case leads, in the imperative, and says outright that a question about
# what someone will DO is the commonest kind - the exact judgement that was
# inverted.
#
# NO EXAMPLES, his ruling of 2026-09-04 and the reason `tidy` exists: four
# times an example in an ask came back as an answer, and "Who left the sealed
# letter?" is on his record as a thread of chapter 1.
#
# "A QUESTION THE TEXT ALREADY ANSWERS IS NOT A THREAD" IS GONE FROM HERE.
# It took 16 of the 33 - every one of them a thread the book HAD answered,
# handed to this call with `resolved: chapter N` on its line. A paid-off
# thread is the finished work, not a mistake, and `check` no longer sends one.
PROMPT = """You are checking plot threads someone recorded while reading a
manuscript. A thread is an unresolved question the story RAISES and has not yet
answered.

For each thread below you are given the sentences it was drawn from. Judge:

  real          KEEP anything a later chapter could answer by STATING
                something: an outcome, a choice, a fate, an identity, a place,
                whether someone succeeds or fails. Most threads are this kind.
                A question about what a character is going to DO, or whether
                they will manage it, is exactly this kind - keep it. If you
                can imagine one sentence of this book answering it, it is real.
                REFUSE only these three shapes:
                  - a statement of fact rather than a question;
                  - a question about what something MEANS - its significance,
                    the reason behind it, its nature, extent, impact or
                    implications - which no later chapter settles;
                  - a question whose subject is a pronoun naming nobody, which
                    cannot be answered on its own.
                Some are marked [shape] below where the wording looks like one
                of the last two; the mark is a note, not the answer, and you
                may keep one that genuinely asks for a fact.
  sharper       if the wording is vague, give a more specific version. Say
                nothing if it is already specific.
  duplicate_of  if it asks the same question as another thread listed here,
                give that thread's id.

Answer only from the sentences shown.

--- THREADS ---
{threads}
"""


# ------------------------------------------------------------------ payoff
# A THREAD THAT NOTHING CAN CLOSE IS NOT A THREAD, it is a list. The reread
# above asks three questions - is it real, is it worded sharply, is it a
# duplicate - and NONE of them is "has the story answered this". v0.3.0 asked
# it per chapter (`threads_resolved`) and the rebuild asked nobody, so a
# 48-chapter run left every thread open.
#
# THE HARD HALF IS NOT THE QUESTION, IT IS THE EVIDENCE. A payoff happens
# LATER than the planting, and `build_prompt` above shows a thread only the
# sentences it was drawn from - so asked "is this resolved" it can only ever
# say no. Python therefore finds the later text first: chapters, then
# sentences, both mechanically, and the model is shown the few that could
# possibly settle it.
PAYOFF_PROMPT = """A plot thread was opened earlier in this manuscript:

  {desc}

You asked it while reading {planted}. Below is what the book goes on to say,
in the order you would have read it - sentences from the story and events
recorded from it.

You are the READER who asked it. Reading on, do you now know the answer?

  answered   true if a reader would now say they know. The lines do not have
             to use the question's words, and no single line has to contain
             the whole answer - a question about what happens to someone is
             answered by the story SHOWING what happened to them, across
             several lines if that is how it comes. Say false only if you
             would still be waiting to find out.
             A QUESTION IN TWO PARTS counts as answered when its MAIN part
             is: the part the question is really about.
  by         the numbers of the lines that answer it - one or two, best
             first. An empty list if none do.
  answer     WHAT the book answers, in one sentence, as a statement rather
             than an explanation: "Marta left the letter", not "line 4 shows
             that Marta left it". Say nothing here if `answered` is false.
  sure       optionally, how certain you are, from 0 to 1.

--- LATER LINES ---
{lines}
"""

# THE SAME QUESTION, LOOKING THE OTHER WAY (2026-09-04). The payoff reads
# only what comes AFTER the question, which is right - and it means a question
# the book had already settled, which the door's answered check missed, can
# never close: nothing after it answers, nothing before it is ever read, and
# the reread is not shown earlier text either. So where the forward reading
# says no, the earlier text is read as a second question. A close found here
# is recorded with its chapter, and the chapter being EARLIER than the
# planting is what the screens read to say "answered before it was asked"
# rather than claiming a payoff that never came.
PAYOFF_BEFORE_PROMPT = """A plot question was recorded while reading this manuscript:

  {desc}

It was asked while reading {planted}. Nothing the book says AFTER that point
answers it. Below is what the book said BEFORE it, nearest first - sentences
from the story and events recorded from it.

You are the READER who asked it. Had you already been told the answer and
missed it?

  answered   true if these lines already state the answer - a reader who
             remembered them would not have asked. Say false if they are
             merely about the same people or places without settling it.
  by         the numbers of the lines that answer it - one or two, best
             first. An empty list if none do.
  answer     WHAT the book had said, in one sentence, as a statement.
             Say nothing here if `answered` is false.
  sure       optionally, how certain you are, from 0 to 1.

--- EARLIER LINES ---
{lines}
"""

# THE CLOSE IS READ ONCE MORE BEFORE IT LANDS (2026-09-04). Nothing checked
# that the named line supported the stated answer beyond the line number
# being in range, and lexical overlap CANNOT do this: of his eight closes -
# five right, three wrong - `anchors.overlap` scored the worst one 1.00,
# because the answer quoted the line word for word. The line simply did not
# answer the question. So the check is a reading, given only the one line:
# does it state this answer, and does that answer this question. Two
# answers because they fail differently - a line can state the answer to a
# question nobody asked.
VERIFY_PROMPT = """A plot question, a line from the manuscript, and an answer
somebody drew from that line.

  question   {desc}
  line       {line}
  answer     {answer}

Read ONLY the line. Two things to judge, separately:

  stated     does the line itself state what the answer claims? A line that
             is merely about the same people or place does not.
  answers    does that answer settle the question as asked - the thing the
             question wanted to know, not something near it?
  sure       optionally, how certain you are of both, from 0 to 1.
"""

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"stated": {"type": "boolean"},
                   "answers": {"type": "boolean"},
                   "why": {"type": "string"},
                   # Optional, recorded, never scored - `judge_citation`'s
                   # own bargain, extended (2026-09-04).
                   "sure": {"type": "number"}},
    "required": ["stated", "answers"]}


def verify_close(con: sqlite3.Connection, question: str, line: str,
                 answer: str, *, model: str = "", provider=None,
                 run_id: int | None = None, **resolve_kw):
    """`(ok, why)` - does this line state this answer, and does the answer
    settle the question? `ok` is `None` where the check DID NOT RUN, and the
    caller treats that as the check being absent: the close proceeds as it
    did before the check existed, and the log says the reading did not
    happen. A `False` REFUSES the close with its reason.

    Deliberately given the one line and nothing else. Shown the whole
    passage the model finds the answer somewhere in it and says yes; the
    question is whether THIS line, the one the record is about to cite,
    carries it.
    """
    question = " ".join((question or "").split())
    line = " ".join((line or "").split())
    answer = " ".join((answer or "").split())
    if not (question and line and answer):
        return False, "nothing to read: the close names no line or no answer"
    # NO SHAPE EXAMPLE IN THE TEMPLATE (2026-09-06). The one this carried -
    # `{"stated": false, "answers": false, "why": ""}` - is a worked double
    # no, and run 13's 70-of-70 refused closes are what a 24B does with one.
    # `call.ask` appends the rendered shape only where no grammar constrains
    # the reply.
    prompt = VERIFY_PROMPT.format(
        desc=question, line=line[:600], answer=answer[:300])
    try:
        parsed, _res, _ = call.ask(con, "thread-check", prompt,
                                   schema=VERIFY_SCHEMA, model=model,
                                   provider=provider, run_id=run_id,
                                   call_kind="payoff-verify", **resolve_kw)
    except Exception as e:                                    # noqa: BLE001
        return None, f"the reading did not run ({type(e).__name__})"
    # The stated certainty, recorded and never scored (extract's
    # `_self_reports` bargain). No commit: this runs inside the payoff
    # pass's own transaction, which commits at its end as `_propose` does.
    try:
        instrument.log(con, "self_report", run_id=run_id,
                       task="thread-check",
                       detail=f"payoff-verify: {question[:80]}",
                       value=max(0.0, min(1.0,
                                          float((parsed or {}).get("sure")))))
    except (TypeError, ValueError):
        pass
    stated = bool((parsed or {}).get("stated"))
    answers = bool((parsed or {}).get("answers"))
    why = " ".join(str((parsed or {}).get("why") or "").split())[:200]
    if stated and answers:
        return True, why
    if not stated:
        return False, ("the line does not state the answer"
                       + (f": {why}" if why else ""))
    return False, ("the answer does not settle the question"
                   + (f": {why}" if why else ""))


PAYOFF_SCHEMA = {
    "type": "object",
    "properties": {"answered": {"type": "boolean"},
                   # A LIST, since 2026-08-31. Demanding the ONE sentence that
                   # settles a question makes a two-part thread unanswerable by
                   # construction, and eleven of his twenty-three open threads
                   # were two-part.
                   "by": {"type": "array", "items": {"type": "integer"}},
                   # THE ANSWER, not the reasoning. His ruling of 2026-09-01:
                   # a closed thread should read as a question and its
                   # answer, and the answer should be a CLAIM a later pass
                   # can question - which "line 4 shows that..." is not.
                   "answer": {"type": "string"},
                   # Optional, recorded, never scored.
                   "sure": {"type": "number"}},
    "required": ["answered", "by"]}

# SEVERAL QUESTIONS, ONE CALL (`payoff_batch` != 1, his ruling 2026-09-04:
# batching the payoff is a profile option). The SAME question as the single
# prompt, asked of each - never a different job - with every question's lines
# numbered within that question alone, and the door keeping only an answer
# whose line was offered for THAT question. A model that muddles two
# questions loses an answer rather than misfiling one, exactly as
# `judge_citations` already arranges for claims.
PAYOFF_BATCH_PROMPT = """Plot questions were asked by a reader earlier in this
manuscript, each while reading the chapter given with it. Under each question
is what the book goes on to say AFTER it, in the order you would have read it
- sentences from the story and events recorded from it, numbered within that
question alone.

You are the READER who asked them. For each question, reading on, do you now
know the answer? Answer once per question:

  question   its number, exactly as given
  answered   true if a reader would now say they know. The lines do not have
             to use the question's words, and no single line has to contain
             the whole answer. Say false only if you would still be waiting
             to find out. A QUESTION IN TWO PARTS counts as answered when its
             MAIN part is: the part the question is really about.
  by         the numbers of THAT question's own lines that answer it - one or
             two, best first. Never a number from another question's lines.
             An empty list if none do.
  answer     WHAT the book answers, in one sentence, as a statement rather
             than an explanation. Say nothing here if `answered` is false.
  sure       optionally, how certain you are, from 0 to 1.

{questions}
"""

PAYOFF_BATCH_BEFORE_PROMPT = """Plot questions were recorded while reading
this manuscript, each while reading the chapter given with it. Nothing the
book says AFTER each was asked answers it. Under each question is what the
book said BEFORE it, nearest first - sentences from the story and events
recorded from it, numbered within that question alone.

You are the READER who asked them. For each question: had you already been
told the answer and missed it? Answer once per question:

  question   its number, exactly as given
  answered   true if those lines already state the answer - a reader who
             remembered them would not have asked. Say false if they are
             merely about the same people or places without settling it.
  by         the numbers of THAT question's own lines that answer it - one or
             two, best first. Never a number from another question's lines.
             An empty list if none do.
  answer     WHAT the book had said, in one sentence, as a statement.
             Say nothing here if `answered` is false.
  sure       optionally, how certain you are, from 0 to 1.

{questions}
"""

PAYOFF_BATCH_SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {"question": {"type": "integer"},
                       "answered": {"type": "boolean"},
                       "by": {"type": "array", "items": {"type": "integer"}},
                       "answer": {"type": "string"},
                       "sure": {"type": "number"}},
        "required": ["question", "answered"]}}},
    "required": ["answers"]}

# How many later chapters, and how many sentences from them, one thread may be
# shown. Placeholder numbers like every other in this rebuild.
# WHAT ONE THREAD'S EVIDENCE MAY FILL. It was three chapters at two
# sentences and two events each - eight lines, every time, for every thread,
# whatever the book held. A token budget and a line cap instead, the pair
# `retrieval.pack` already takes and Lite Search already uses: the budget
# fills the window, and the cap is what stops a weak model losing track of
# which line it is talking about.
#
# STILL PLACEHOLDERS, like every number in this rebuild.
PAYOFF_TOKENS = 1800
PAYOFF_LINES = 24
# HOW FAR EITHER SIDE OF A MATCHED LINE THE PASSAGE REACHES. A payoff rewords,
# so it is next to the words the index matched rather than among them.
PAYOFF_NEIGHBOURS = 6
# WHAT A RARE-WORD HIT IS WORTH ABOVE A GENERAL ONE. Large on purpose: a line
# carrying the question's one identifying word beats a hundred lines that are
# merely about the same subject, and on his record that was the difference
# between an answer reaching the model and not.
RARE_BOOST = 5.0
# KEPT: `payoff_fallback` still reads later EVENTS where retrieval finds
# nothing at all, and `payoff_reach: always` still decides whether that
# happens. The sieve is gone; the belt and braces are not.
#
# AND IT MEANS SOMETHING AGAIN: how many chapters the evidence may be drawn
# FROM, so the budget buys passages rather than fragments. Four, because his
# questions are usually about a person and a person's answer arrives over a
# stretch - measured at 11 chapters and two lines each before this.
PAYOFF_CHAPTERS = 4
# HOW MANY CHAPTERS ON A READER USUALLY GETS THEIR ANSWER. Not a cutoff - a
# decay: a chapter this far past the planting is worth half one immediately
# after it, so a late chapter has to be twice as relevant to displace an
# early one. Set from the shape of his book rather than measured; it is a
# placeholder like the rest.
PAYOFF_SOON = 6
PAYOFF_SENTENCES = 8
# A chapter has to share this much of the thread's own wording before it is
# worth reading sentences out of. Below it, nothing in the chapter is about
# this question.
#
# LOW ON PURPOSE, and it started at 0.34 and missed the obvious case. A payoff
# REWORDS: "Who left the sealed letter under the gate?" is answered by "she
# broke the seal - the letter was from her brother", which shares exactly one
# content word out of five. A thread and its payoff are related by MEANING,
# and this stage has no meaning available - it is a cheap sieve whose whole
# job is to hand the model a few pages instead of the book. Set it high and
# the sieve throws away the answer before anything can read it.
PAYOFF_CHAPTER_FLOOR = 0.15

# How much book has to come AFTER a thread before asking whether the book
# answered it. Below this the question is not answerable yet and the call is
# spent proving that.
PAYOFF_MIN_LATER = 2


# WHERE THE EVIDENCE STARTS. His report, 2026-09-04: "many of the questions
# could've been answered within the same chapter as well."
#
# He is right, and it was structural: `_later_chapters`, `payoff_candidates`
# and `payoff_fallback` all filtered `c.ordinal > planted`, so the planting
# chapter was excluded whole. A question raised on the first page of a
# chapter and settled on its ninth could never be closed - and his chapters
# run to a median of 88 sentences, so that is most of a chapter of evidence
# thrown away per thread, 204 times.
#
# THE CUT IS THE SENTENCE, NOT THE CHAPTER. Everything after the line the
# thread was drawn from is evidence; everything before it is not, because a
# question cannot be answered before it is asked. All 204 of his live threads
# cite a sentence in their own planting chapter, so the cut is available for
# every one of them.
def _planted_at(con: sqlite3.Connection, thread_id: int,
                planted_chapter: int | None) -> int:
    """The index, within its own chapter, of the line this thread was drawn
    from, or `-1` when nothing says.

    AND `-1` MEANS THE CHAPTER STAYS OUT, his standing rule: an unavailable
    check is an ABSENT check. Without the line, "after the question" cannot
    be answered, and reading it as "all of it" offers the sentence that
    RAISED the question as the one that settles it. All 204 of his live
    threads carry a citation in their planting chapter, so being strict here
    costs nothing real."""
    if not planted_chapter:
        return -1
    row = con.execute(
        "SELECT MIN(s.idx) i FROM citations c JOIN sentences s "
        "ON c.sentence_id = s.id WHERE c.target_kind='thread' AND "
        "c.target_id=? AND s.source_kind='chapter' AND s.source_id=?",
        (thread_id, planted_chapter)).fetchone()
    return row["i"] if row and row["i"] is not None else -1


def _after_planting(con: sqlite3.Connection, chapter_id: int,
                    idx: int) -> list[int]:
    """Event ids in this chapter recorded from a line after `idx`.

    An event's place in the chapter is the line it cites; an event with no
    citation has no place and is left out rather than guessed at.
    """
    return [r["id"] for r in con.execute(
        "SELECT DISTINCT ev.id FROM events ev "
        "JOIN citations c ON c.target_kind='event' AND c.target_id=ev.id "
        "JOIN sentences s ON c.sentence_id=s.id "
        "WHERE ev.chapter_id=? AND ev.status != 'obsolete' AND "
        "s.source_kind='chapter' AND s.source_id=? AND s.idx > ? "
        "ORDER BY ev.id", (chapter_id, chapter_id, idx))]


def _later_chapters(con: sqlite3.Connection, thread_id: int) -> int:
    """How many scanned chapters come after this thread was planted."""
    t = con.execute("SELECT story_id, planted_chapter FROM threads WHERE id=?",
                    (thread_id,)).fetchone()
    if not t:
        return 0
    if not t["planted_chapter"]:
        return PAYOFF_MIN_LATER      # no planting recorded: let it be asked
    row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                      (t["planted_chapter"],)).fetchone()
    if not row:
        return PAYOFF_MIN_LATER
    # CHAPTERS THAT HAVE TEXT, not chapters that were SCANNED. The evidence
    # `payoff_candidates` reads is the chapter's own prose, which exists
    # whether or not the extractor has been over it - and requiring a scan
    # made this count zero for every chapter of a fixture, and for any world
    # part way through its first pass.
    # AT OR AFTER, since 2026-09-04: the rest of the planting chapter is
    # evidence too, so it counts towards "is this answerable yet" - but only
    # where the line the question was drawn from is known.
    known = _planted_at(con, thread_id, t["planted_chapter"]) >= 0
    return con.execute(
        "SELECT COUNT(*) n FROM chapters c JOIN works w ON c.work_id=w.id "
        f"WHERE w.story_id=? AND c.ordinal {'>=' if known else '>'} ? AND "
        "c.text IS NOT NULL AND c.text != ''",
        (t["story_id"], row["ordinal"])).fetchone()["n"]


def _named_in(con, world_id: int, text: str) -> list[int]:
    """Entity ids this thread's own wording names. Mechanical, no call.

    THE WORD SIEVE IS NOT ENOUGH, measured on his record: nine of twenty-three
    open threads reached the model with NO evidence at all, and two of those
    were the most-discussed questions in the book - "the nature of legacy
    skills", "why does this world lack Monster Girls". A twenty-word question
    shares a small FRACTION of itself with any one chapter, so the share never
    clears a floor; but the ENTITIES it names are already indexed per chapter
    in `mentions`, and that is the same question asked in a way the record can
    answer exactly.
    """
    low = (text or "").lower()
    out = []
    for e in con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND "
            "status != 'obsolete'", (world_id,)):
        name = (e["name"] or "").strip().lower()
        if len(name) >= 3 and name in low:
            out.append(e["id"])
    return out


def payoff_reach(con, **scopes) -> str:
    """`candidates` or `always` - may a thread with no shortlist still be
    asked about?"""
    from . import matrix
    value, _ = matrix.layered(con, "payoff_reach", **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})
    return "always" if str(value or "candidates").lower() == "always"         else "candidates"


def _dial(con, name: str, **scopes):
    """One thread dial as the run resolves it, falling back to the default.

    `matrix.layered` walks the stored layers and answers `None` where no
    layer sets the dial; the DEFAULT is the matrix's own and lives there,
    so it is read from there rather than restated here.
    """
    from . import matrix
    value, _ = matrix.layered(con, name, **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})
    return matrix.DEFAULTS.get(name) if value is None else value


def payoff_verify(con, **scopes) -> bool:
    """Is a proposed close READ before it lands? (`payoff_verify`)"""
    return str(_dial(con, "payoff_verify", **scopes) or "off").lower() == "on"


def payoff_before(con, **scopes) -> bool:
    """When nothing after the question answers it, is the text BEFORE it
    read as a second question? (`payoff_before`)"""
    return str(_dial(con, "payoff_before", **scopes) or "off").lower() == "on"


def payoff_soon(con, **scopes) -> float:
    """How many chapters on a reader usually gets the answer - the decay's
    half-distance. 0 means no decay. (`payoff_soon`)"""
    try:
        return max(0.0, float(_dial(con, "payoff_soon", **scopes) or 0))
    except (TypeError, ValueError):
        return float(PAYOFF_SOON)


def payoff_batch(con, **scopes) -> int:
    """How many payoff questions share one call (`payoff_batch`). 1 asks
    each alone, exactly as this pass was built; 0 puts every question in one
    call, which is what a call-limited backend wants."""
    raw = _dial(con, "payoff_batch", **scopes)
    if str(raw).strip().lower() == "all":
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 1


def payoff_fallback(con: sqlite3.Connection, thread_id: int,
                    limit: int = 12) -> list[dict]:
    """The later chapters' recorded EVENTS, when the shortlist found nothing.

    WHY THIS EXISTS. `payoff_candidates` shortlists by shared wording or by
    the entities a thread names, and a payoff frequently has neither: "Who
    left the knife?" is answered by "Marta confessed", which shares no content
    word with the question and names somebody the question never did. The
    thread was then declared still-open having asked nobody - a lexical test
    ruling on a plot question, which is the one thing it is least equipped
    for.

    EVENTS RATHER THAN PROSE, because prose without a shortlist is the whole
    rest of the book and there is no honest way to pick five sentences out of
    it. The events are one line each, already the record's own summary of what
    happened, and dense enough that a dozen of them cover a stretch of book
    the model can actually reason about. Nothing is applied on them alone: the
    answer still has to name a line it was shown.
    """
    t = con.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
    if not t:
        return []
    after = con.execute(
        "SELECT ordinal FROM chapters WHERE id=?",
        (t["planted_chapter"],)).fetchone() if t["planted_chapter"] else None
    floor = after["ordinal"] if after else -1
    # THE PLANTING CHAPTER IS IN, from the line after the question onward.
    # Its own events are the closest evidence there is, and excluding them
    # was why a thread the chapter itself settled stayed open for the book.
    planted_idx = (_planted_at(con, thread_id, t["planted_chapter"])
                   if t["planted_chapter"] else -1)
    keep = (_after_planting(con, t["planted_chapter"], planted_idx)
            if planted_idx >= 0 else [])
    marks = ",".join("?" * len(keep)) if keep else "NULL"
    return [{"sentence_id": None, "chapter_id": r["id"], "ordinal": r["ordinal"],
             "kind": "event",
             "text": " ".join((r["description"] or "").split())}
            for r in con.execute(
                "SELECT c.id, c.ordinal, ev.description FROM events ev "
                "JOIN chapters c ON ev.chapter_id=c.id "
                "JOIN works w ON c.work_id=w.id "
                f"WHERE w.story_id=? AND ev.status != 'obsolete' AND "
                f"(c.ordinal > ? OR ev.id IN ({marks})) "
                "ORDER BY c.ordinal, ev.id LIMIT ?",
                (t["story_id"], floor, *keep, limit))]


# WORDS A QUESTION OPENS WITH, which are capitalised for grammar rather than
# because they name anything.
_QUESTION_OPENERS = frozenset(
    "what who why when where how which whose is are was were will would do "
    "does did can could should the a an in on at of to for and but or if".split())


def _names_in(text: str) -> list:
    """The things a question NAMES: words it capitalises mid-sentence.

    Sentence-initial capitals prove nothing - every question has one - so the
    first word is skipped unless it appears capitalised again later. A
    quoted term counts however it is cased: `the 'Humility' skill` is the
    author marking a name as surely as a capital does.
    """
    # A QUOTE MARK ONLY OPENS ONE AT A WORD BOUNDARY. The apostrophe in
    # `Lucian's instant death` is the same character as an opening single
    # quote, and read as one it offered `s instant death` as a term to search
    # the book for.
    out = []
    quoted = re.findall(r"(?:^|\s)['\u2018\u201c]([A-Za-z][\w' -]{2,40})",
                        text or "")
    parts = re.findall(r"[A-Za-z][\w'-]*", text or "")
    for i, w in enumerate(parts):
        if not w[:1].isupper():
            continue
        if i == 0 or w.lower() in _QUESTION_OPENERS:
            continue
        out.append(w)
    # A RUN OF CAPITALS IS ONE NAME. `Perfect Immortality` split into words
    # gave `perfect`, and the search came back with "Improved night vision,
    # perfect" and "running away is perfect for a cat girl" - the adjective
    # outvoting the skill. The phrase is offered first and its words after,
    # so a name that the index cannot match whole still reaches something.
    runs = re.findall(r"(?:[A-Z][\w'-]+(?:\s+[A-Z][\w'-]+)+)", text or "")
    for q in quoted:
        runs.append(q.strip())
    for q in quoted:
        out.extend(re.findall(r"[A-Za-z][\w'-]*", q))
    out = [r for r in runs if len(r) > 3] + out
    # POSSESSIVES CARRY THE NAME, not the apostrophe: `Hope's` is `Hope`.
    return [w.split("'")[0] for w in out if len(w.split("'")[0]) > 2]


def rare_terms(con: sqlite3.Connection, world_id: int, text: str,
               keep: int = 3) -> list[str]:
    """The question's most distinctive words, rarest first.

    Rarity is counted in CHAPTERS, through the index the search already
    keeps: a word in one chapter of ninety-five identifies a scene, and a
    word in eighty identifies nothing. Free - one indexed count per word, and
    a question has a handful.

    A word nothing matches is dropped rather than kept as the rarest of all:
    a name the author has since changed, or a word the model invented, would
    otherwise become the whole search.
    """
    # THE INDEX FIRST. `retrieval.gather` rebuilds it before asking, and this
    # runs BEFORE the first gather - so on a stale index every count came
    # back zero, every word was dropped as unmatched, and the whole rare-term
    # search silently turned itself off. Found by the test, which changes a
    # chapter and asks immediately.
    from . import search as _search
    _search._rebuild(con)
    # WHAT THE QUESTION NAMES, before what is merely uncommon in it. A word
    # capitalised where the sentence did not just begin is the manuscript's
    # own mark for a thing in the world - the same test `extract.proper_noun`
    # applies to a candidate entity - and it is the difference between
    # searching `Night Vision` and searching `origin`.
    words = _names_in(text) or nlp.content_words(text)
    seen, scored = set(), []
    for w in words:
        w = w.lower()
        if len(w) < 3 or w in seen:
            continue
        seen.add(w)
        try:
            n = con.execute(
                "SELECT COUNT(*) n FROM fts_chapters WHERE fts_chapters "
                "MATCH ?", (f'"{w}"',)).fetchone()["n"]
        except Exception:                                     # noqa: BLE001
            continue          # a phrase FTS cannot parse is not a rare term
        # A PHRASE BEATS ITS OWN WORDS at equal rarity: `Perfect Immortality`
        # in two chapters and `perfect` in two chapters are not equally
        # useful, and only one of them is what the question is about.
        if " " in w:
            n -= 0.5
        if n:
            scored.append((n, w))
    scored.sort()
    return [w for _n, w in scored[:keep]]


def payoff_candidates(con: sqlite3.Connection, thread_id: int,
                      soon: float | None = None,
                      before: bool = False) -> list[dict]:
    """`[{sentence_id, chapter_id, ordinal, text, kind}]` that could settle it.

    `soon` is the decay's half-distance in chapters (`payoff_soon`); `None`
    takes the module's own figure and 0 turns the decay off.

    `before=True` TURNS THE CUT ROUND: the evidence is everything BEFORE the
    line the question was drawn from, nearest first, for the case where
    nothing after it answered and the book may have settled it already. The
    same sieve, the same widening and the same packing; only the direction
    of time changes, so the two readings cannot drift apart on anything
    but the one thing that distinguishes them.

    THROUGH THE APP'S OWN SEARCH, since 2026-09-04. "Has the book answered
    this question?" IS a search, and `retrieval` is what the Simple, Lite and
    Deep tiers already stand on: it parses the question, anchors on the
    entities it names THROUGH THEIR ALIASES, expands synonyms, matches loosely
    rather than demanding every word, ranks by relevance and confidence
    together, and packs to a token budget instead of a fixed line count.

    `question=True` is what makes it usable here: a natural-language question
    rarely contains every word of the claim that answers it, so an AND search
    comes back empty. That switch is the one Lite Search uses for the same
    reason.

    THREE THINGS THIS STILL OWNS, because retrieval knows nothing about time:

      * A QUESTION CANNOT BE ANSWERED BEFORE IT IS ASKED. Evidence earlier
        than the planting chapter is dropped, and inside the planting chapter
        only the lines after the one the thread was drawn from count.
      * A THREAD IS NOT EVIDENCE ABOUT ITSELF. `gather` returns matching
        threads too, and the twelve it found for one of his questions were
        its own near-duplicates.
      * AN UNKNOWN PLANTING LINE KEEPS THE CHAPTER OUT, his standing rule:
        an unavailable check is an absent check.
    """
    t = con.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
    if not t:
        return []
    world = con.execute("SELECT world_id FROM stories WHERE id=?",
                        (t["story_id"],)).fetchone()
    if not world:
        return []
    from . import retrieval

    planted_idx = _planted_at(con, thread_id, t["planted_chapter"])
    row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                      (t["planted_chapter"],)).fetchone() \
        if t["planted_chapter"] else None
    planted_ord = row["ordinal"] if row else -1
    half = float(PAYOFF_SOON if soon is None else soon)

    def _outside(chapter_id, ordinal, idx) -> bool:
        """Is this line on the wrong side of the question in time?

        Inside the planting chapter the cut is the SENTENCE, and an unknown
        planting line keeps that chapter out either way (an unavailable
        check is an absent check). In any other chapter the cut is the
        ordinal. `before` reads the other side of the same line."""
        if chapter_id == t["planted_chapter"]:
            if planted_idx < 0 or idx is None:
                return True
            return idx >= planted_idx if before else idx <= planted_idx
        if ordinal is None or planted_ord < 0:
            return False
        return ordinal > planted_ord if before else ordinal < planted_ord

    # THE WHOLE QUESTION, THEN ITS RAREST WORDS. See `rare_terms`: on his
    # thread 89 the whole question returned 107 hits and not one of them
    # mentioned `Humility`, while the word alone returned four and all four
    # were the answer.
    wid = world["world_id"]
    found, seen = [], set()
    for term, boost in [(t["description"], 0.0)] + [
            (w, RARE_BOOST) for w in rare_terms(con, wid, t["description"])]:
        for hit in retrieval.gather(con, wid, term, question=True):
            key = (hit.get("kind"), hit.get("id"),
                   (hit.get("cite") or {}).get("sentence_id"))
            if key in seen:
                continue
            seen.add(key)
            if boost:
                hit["rank"] = (hit.get("rank") or 0) + boost
            found.append(hit)

    kept, widened = [], []
    for hit in found:
        if hit.get("kind") == "thread":
            continue
        cite = hit.get("cite") or {}
        ordinal = hit.get("ordinal")
        if ordinal is None:
            ordinal = cite.get("ordinal")
        if _outside(hit.get("chapter_id"), ordinal, cite.get("idx")):
            continue
        kept.append(hit)
        # A CHAPTER HIT BRINGS THE LINES AROUND IT. `pinpoint` gave two
        # sentences per chapter, chosen by shared words - and the lines that
        # share most words with a question are the lines that ASK it. The
        # answer rewords, so it is found by PROXIMITY or not at all.
        if hit.get("kind") == "chapter" and (hit.get("cite") or {}).get("idx") is not None:
            widened.append(hit)

    for hit in widened:
        cid = hit["chapter_id"]
        at = hit["cite"]["idx"]
        for sid, idx, _s in anchors.neighbours(con, "chapter", cid, at,
                                               k=PAYOFF_NEIGHBOURS):
            if _outside(cid, hit.get("ordinal"), idx):
                continue
            kept.append({
                "kind": "chapter", "id": cid, "chapter_id": cid,
                "ordinal": hit.get("ordinal"), "text": anchors.text_of(con, sid),
                # RANKED BELOW WHAT THE INDEX FOUND: proximity is the weakest
                # signal there is, and it earns its place only because the
                # stronger ones cannot reach a rewording.
                "rank": (hit.get("rank") or 0) - 0.5, "confidence": None,
                "band": "", "band_key": "", "status": None, "fingerprint": None,
                "cite": {"sentence_id": sid, "idx": idx, "chapter_id": cid,
                         "ordinal": hit.get("ordinal")}})

    # HALF AND HALF. Ranked together the record wins on weight alone - 659
    # facts to 84 lines of prose across his 48 threads - and a question the
    # record never turned into a fact is then unanswerable by construction.
    # Packed separately, both reach the model; ordered by chapter, they read
    # as one passage through the book rather than two lists.
    prose = [h for h in kept if h.get("kind") == "chapter"]
    rows = [h for h in kept if h.get("kind") != "chapter"]
    picked = (retrieval.pack(rows, PAYOFF_TOKENS // 2,
                             max_lines=PAYOFF_LINES // 2)
              + retrieval.pack(prose, PAYOFF_TOKENS // 2,
                               max_lines=PAYOFF_LINES // 2))
    def _where(h):
        # `cite` is present and None on a row nothing cited, so `.get("cite",
        # {})` hands back that None rather than the default - the one shape
        # `dict.get` cannot express.
        cite = h.get("cite") or {}
        return (h.get("ordinal") or cite.get("ordinal") or 0,
                cite.get("idx") or 0)

    picked.sort(key=_where)
    # CONCENTRATED INTO PASSAGES. The budget was being spread over every
    # chapter that matched a word - a median of 11 of them, two lines each -
    # and two lines out of a chapter is not a reader reading on, it is a
    # quotation with no context. The chapters are ranked by what their lines
    # are worth together, the best few keep the whole budget, and the rest
    # are dropped rather than each contributing a fragment.
    if picked:
        # SOONEST FIRST, not loudest. Ranking chapters by word-match alone
        # picked 25, 28, 38 and 45 for a chapter-1 question whose answer is
        # in chapters 2 to 8 - late chapters repeat a subject's words, so
        # they always win a lexical contest. A READER IS ANSWERED BY READING
        # ON: the chapters just after the planting are where the answer
        # usually is, and a chapter forty on is usually the same subject
        # again rather than its resolution.
        #
        # A DIAL SINCE 2026-09-04 (`payoff_soon`), not a constant. Fable's
        # objection stands in principle - the biggest questions are answered
        # latest - but the measurement on his book cut the other way: the
        # five right closes were 0 to 6 chapters apart and two of the three
        # wrong ones were 14 and 31. So the decay stays, a book of long arcs
        # widens it, and 0 turns it off. Reading BEFORE the question, the
        # distance runs the other way and the nearest earlier chapter wins.
        weight: dict = {}
        for h in picked:
            cid = h.get("chapter_id") or (h.get("cite") or {}).get("chapter_id")
            ordinal = (h.get("ordinal")
                       or (h.get("cite") or {}).get("ordinal") or 0)
            gap = (max(0, planted_ord - ordinal) if before
                   else max(0, ordinal - planted_ord)) if planted_ord >= 0 \
                else 0
            near = 1.0 / (1.0 + gap / half) if half > 0 else 1.0
            weight[cid] = (weight.get(cid, 0.0)
                           + max(0.0, h.get("rank") or 0.0) * near)
        best = {c for c, _w in sorted(weight.items(), key=lambda kv: -kv[1])
                [:PAYOFF_CHAPTERS]}
        kept_lines = [h for h in picked
                      if (h.get("chapter_id")
                          or (h.get("cite") or {}).get("chapter_id")) in best]
        # NEVER LESS THAN IT HAD. If concentrating leaves too little to judge
        # by - a thread whose evidence is genuinely one line in one chapter -
        # the wider set stands, because a short answer is better than none.
        if len(kept_lines) >= min(len(picked), PAYOFF_LINES // 3):
            picked = kept_lines
    out = []
    for hit in picked:
        cite = hit.get("cite") or {}
        out.append({"sentence_id": cite.get("sentence_id"),
                    "chapter_id": hit.get("chapter_id") or cite.get("chapter_id"),
                    "ordinal": hit.get("ordinal") or cite.get("ordinal"),
                    "kind": hit.get("kind") or "sentence",
                    "text": " ".join((hit.get("text") or "").split())})
    return out


def _land_close(con, t, hit, answer, *, before, verify, world_id,
                run_id=None, auto=False, model: str = "", provider=None,
                say=None, sure=None, **resolve_kw) -> str:
    """Verify where the profile bought it, then record one close. Returns
    `closed` or `refused`.

    ONE implementation, used by the one-question-per-call path and the
    batched one alike: the landing is where a close is read once more, cited
    and proposed, and two copies of it is how a batched close would come to
    mean something different from a single one.

    READ ONCE MORE BEFORE IT LANDS (`payoff_verify`). The model that found
    the answer is not asked again; a fresh call is given only the line and
    the answer, and a no REFUSES the close out loud - in the run log as a
    problem and in the instrument log with its reason - rather than dropping
    it silently. A reading that did not run leaves the close as it was
    before the reading existed, and says so.

    AND THE LINE ITSELF TRAVELS WITH THE CLOSE (plan 8), as a citation with
    role `payoff` written by `authority.resolve` - the one implementation of
    what accepting a proposal means. A candidate reached through
    `payoff_fallback` has no sentence, only a chapter; `None` travels
    honestly rather than being invented. A CLOSE FOUND BEFORE THE QUESTION
    SAYS SO: the chapter it records is earlier than the planting, which is
    what the Threads screen and the timeline read, and the card's reason
    says it in words.
    """
    tid = t["id"]
    if verify:
        line_text = (anchors.text_of(con, hit["sentence_id"])
                     if hit.get("sentence_id") else hit.get("text"))
        ok, why = verify_close(con, t["description"], line_text, answer,
                               model=model, provider=provider,
                               run_id=run_id, **resolve_kw)
        if ok is False:
            if say:
                say(f"    refused the close of thread {tid}: {why}",
                    runlog.PROBLEM)
            instrument.log(con, "rejected", run_id=run_id,
                           task="thread-check", target_kind="thread",
                           target_id=tid,
                           detail=f"close refused: {why} | {answer}")
            return "refused"
        if ok is None and say:
            say(f"    the close of thread {tid} was not re-read "
                f"({why}); it proceeds unread", runlog.PROBLEM)
    where = (f"answered earlier, in chapter {hit['ordinal']}, before "
             f"it was asked" if before
             else f"answered in chapter {hit['ordinal']}")
    # THE STATED CERTAINTY travels with the close and into the instrument -
    # recorded, never scored (extract's `_self_reports` bargain). No commit
    # here: this pass commits once at its end, as `_propose` always has.
    payload = {"thread_state": "paid_off",
               "resolved_chapter": hit["chapter_id"],
               "payoff_sentence": hit.get("sentence_id"),
               "answer": answer,
               "answered_before": bool(before)}
    if sure is not None:
        payload["sure"] = sure
        instrument.log(con, "self_report", run_id=run_id,
                       task="thread-check", target_kind="thread",
                       target_id=tid,
                       detail=f"payoff: {(t['description'] or '')[:80]}",
                       value=sure)
    _settle(con, _propose(
        con, world_id, tid, "update", json.dumps(payload),
        (f"{where}: {answer}" if answer else where), run_id), auto)
    return "closed"


def _ask_payoff_batch(con, bunch, *, before, model: str = "", provider=None,
                      run_id=None, say=None, **resolve_kw) -> list[tuple]:
    """One call over several payoff questions. Returns `(hit, answer)` per
    entry of `bunch`, `(None, "")` where that question was not answered.

    THE ANSWER IS CHECKED PER QUESTION, exactly as the single path checks
    its one: a `question` number outside the list, or a line number outside
    THAT question's own lines, is the model wandering and loses the answer
    rather than misfiling it. A failed call loses the batch and says so;
    the threads stay open, which is what an absent check does.
    """
    blocks = []
    for n, row in enumerate(bunch, start=1):
        t, planted, cands = row["t"], row["planted"], row["cands"]
        lines = NL.join(
            f"  [{i}] (chapter {c['ordinal']}"
            + (", event" if c.get("kind") == "event" else "")
            + f") {c['text'][:200]}"
            for i, c in enumerate(cands, start=1))
        blocks.append(
            f"--- QUESTION {n} (asked while reading "
            + (f"chapter {planted['ordinal']}" if planted
               else "an earlier chapter") + ") ---" + NL
            + "  " + " ".join((t["description"] or "").split()) + NL + lines)
    # No shape example in the template (2026-09-06): the one this carried
    # showed `"answered": false` as its worked item. `call.ask` appends the
    # shape only where no grammar constrains the reply.
    prompt = (PAYOFF_BATCH_BEFORE_PROMPT if before
              else PAYOFF_BATCH_PROMPT).format(questions=NL.join(blocks))
    out: list[tuple] = [(None, "", None)] * len(bunch)
    try:
        parsed, _res, _ = call.ask(con, "thread-check", prompt,
                                   schema=PAYOFF_BATCH_SCHEMA, model=model,
                                   provider=provider, run_id=run_id,
                                   call_kind=("payoff-before" if before
                                              else "payoff"), **resolve_kw)
    except Exception as e:                                    # noqa: BLE001
        if say:
            say(f"    payoff batch of {len(bunch)} unavailable "
                f"({type(e).__name__})")
        return out
    answers = (parsed.get("answers") or []) if isinstance(parsed, dict) else []
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        try:
            n = int(ans.get("question") or 0)
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= len(bunch) or not ans.get("answered"):
            continue
        cands = bunch[n - 1]["cands"]
        raw = ans.get("by")
        raw = raw if isinstance(raw, list) else [raw]
        picks = []
        for x in raw:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if 1 <= i <= len(cands):
                picks.append(i)
        if not picks:
            continue
        # THE FIRST ONE IT NAMED, not the earliest chapter - the ask says
        # "best first", so the model has already ranked them (Fable's
        # finding of 2026-09-04, kept here as in the single path).
        try:
            sure = max(0.0, min(1.0, float(ans.get("sure"))))
        except (TypeError, ValueError):
            sure = None
        out[n - 1] = (cands[picks[0] - 1],
                      " ".join(str(ans.get("answer") or "").split()), sure)
    return out


def check_payoff(con: sqlite3.Connection, thread_ids: list[int], *,
                 world_id: int, model: str = "", provider=None,
                 run_id: int | None = None, say=None, **resolve_kw) -> dict:
    """Has the story answered these threads? Proposals only - one call each,
    or several questions to a call where `payoff_batch` says so.

    PROPOSES `update`, which is the ONE thread action `authority.resolve`
    could already apply - it writes `thread_state` and `resolved_chapter`
    together - and the one nothing had ever proposed.
    """
    made = 0
    asked = 0
    deferred = 0
    reached = 0
    reach = payoff_reach(con, **resolve_kw)
    auto = apply_mode(con, **resolve_kw) == "auto"
    verify = payoff_verify(con, **resolve_kw)
    look_before = payoff_before(con, **resolve_kw)
    soon = payoff_soon(con, **resolve_kw)
    refused = 0         # closes the second reading turned away
    before_n = 0        # closes found BEFORE the question
    before_asked = 0
    # WHAT THIS IS ABOUT TO SPEND, BEFORE IT SPENDS IT. One call per thread
    # that finds candidates, and on `payoff_reach: always` that is very nearly
    # all of them - which is the bargain that profile makes, and it has to be
    # made OUT LOUD. Ninety-four silent calls is indistinguishable from a hang,
    # and was reported as one.
    # WHAT IS STILL OPEN, READ NOW. `job_threads` hands this the SAME list
    # the reread was given, and the reread retires and closes threads - so a
    # row settled sixty seconds ago was still costing a call. On his record
    # the reread has ~170 shape refusals to make before this runs, and every
    # one of them would have been asked about anyway.
    still_open = {r["id"] for r in con.execute(
        "SELECT id FROM threads WHERE status != 'obsolete' AND "
        "COALESCE(thread_state, 'open') = 'open'")}
    settled = [i for i in thread_ids if i not in still_open]
    if settled and say:
        say(f"    payoff: skipping {len(settled)} already settled this run",
            runlog.DETAIL)
    thread_ids = [i for i in thread_ids if i in still_open]
    # WHAT THIS IS ABOUT TO SPEND, BEFORE IT SPENDS IT, and AFTER the filter -
    # a headline quoting a number the pass will not spend is worse than none.
    # Ninety-four silent calls is indistinguishable from a hang, and was
    # reported as one.
    if say and thread_ids:
        say(f"    payoff: up to {len(thread_ids)} question(s) to ask"
            + (" - this profile asks even where nothing shares their wording"
               if reach == "always" else ""), runlog.HEADLINE)
    # HOW MANY QUESTIONS SHARE ONE CALL. At 1 the loop below asks one at a
    # time, the shape this pass was built with; any other value takes the
    # batched flow after it - two rounds, forward then before, so "nothing
    # after it answers" keeps meaning what the per-thread break enforces.
    batch = payoff_batch(con, **resolve_kw)
    one_by_one = thread_ids if batch == 1 else []
    for n, tid in enumerate(one_by_one, start=1):
        # NOT ENOUGH BOOK LEFT TO ANSWER IT. A thread planted in the LAST
        # chapter already costs nothing - it finds no candidates and is
        # skipped before any call - but one planted two chapters from the end
        # spends a real call on a question a single later chapter can almost
        # never settle. Measured on his 48-chapter run: two threads at
        # chapter 47, four candidate lines each, from one chapter.
        #
        # DEFERRED, NOT REFUSED, and counted so the run can say so: these are
        # open because the book has not got there yet, which is a different
        # thing from open because nothing answered them.
        #
        # TWO DIRECTIONS SINCE 2026-09-04. Forward is the payoff and needs
        # book after the question; BACKWARD (`payoff_before`) reads what the
        # book said before it, for a question it had already settled, and
        # needs nothing after - so a deferred thread can still be asked the
        # second question where the profile bought it.
        directions = []
        if _later_chapters(con, tid) >= PAYOFF_MIN_LATER:
            directions.append(False)
        else:
            deferred += 1
        if look_before:
            directions.append(True)
        if not directions:
            continue
        t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
        if not t or t["thread_state"] != "open":
            continue
        # ALREADY ASKED, AND STILL WAITING. `_close_threads` has had this
        # guard since it was written and this path never did, so every rerun
        # proposed the same close again - thread 107 carried two identical
        # cards after runs 4 and 5, and a second card says nothing the first
        # did not. It also spends the call that makes it.
        if con.execute(
                "SELECT 1 FROM proposals WHERE target_kind='thread' AND "
                "target_id=? AND action='update' AND status='pending'",
                (tid,)).fetchone():
            continue
        planted = (con.execute("SELECT ordinal FROM chapters WHERE id=?",
                               (t["planted_chapter"],)).fetchone()
                   if t["planted_chapter"] else None)
        for before in directions:
            cands = payoff_candidates(con, tid, soon=soon, before=before)
            cands_shared = bool(cands)
            if not cands and reach == "always" and not before:
                # NOTHING SHARED ITS WORDING, which is not the same as nothing
                # answering it. On a profile that has decided time is the
                # cheap thing, the later chapters' events are read instead
                # of the question being closed off unasked.
                cands = payoff_fallback(con, tid)
                if cands:
                    reached += 1
            # A LINE WITH NO CHAPTER CANNOT BE LATER THAN ANYTHING. 66 of
            # 1125 candidates rendered as "(chapter None)" - entity rows, and
            # facts whose citation is gone - and the whole question here is
            # whether the book answered this afterwards (or, reading the
            # other way, beforehand).
            cands = [c for c in cands if c.get("ordinal")]
            if not cands:
                continue        # nothing even mentions it: still open, free
            lines = NL.join(
                f"  [{i}] (chapter {c['ordinal']}"
                + (", event" if c.get("kind") == "event" else "")
                + f") {c['text'][:200]}"
                for i, c in enumerate(cands, start=1))
            # NO SHAPE EXAMPLE IN THE TEMPLATE (2026-09-06, run 2's 0 of
            # 83). The renderer here defaulted the boolean to `false`, which
            # made the example a complete worked "no" - and 72 of the run's
            # 83 payoff replies were that example echoed byte-for-byte,
            # whitespace included. `call.ask` appends `call.shape_of`'s
            # rendering only where no grammar constrains the reply; under
            # Ollama's grammar the example was pure bias.
            prompt = (PAYOFF_BEFORE_PROMPT if before else PAYOFF_PROMPT).format(
                desc=t["description"],
                planted=(f"chapter {planted['ordinal']}" if planted
                         else "an earlier chapter"),
                lines=lines)
            asked += 1
            if before:
                before_asked += 1
            # AS IT STARTS, not when it returns. A call to a local model is
            # tens of seconds; a line written afterwards narrates the past
            # and leaves the present blank, which is the state that reads
            # as broken.
            if say:
                say(f"    {n} of {len(thread_ids)}: "
                    + " ".join((t["description"] or "").split())[:80]
                    + (" (on the later events alone)"
                       if not cands_shared else "")
                    + (" (looking before the question)" if before else ""),
                    runlog.HEADLINE)
            try:
                parsed, _res, _ = call.ask(con, "thread-check", prompt,
                                           schema=PAYOFF_SCHEMA, model=model,
                                           provider=provider, run_id=run_id,
                                           call_kind=("payoff-before" if before
                                                      else "payoff"),
                                           **resolve_kw)
            except Exception as e:                            # noqa: BLE001
                if say:
                    say(f"    payoff check for thread {tid} unavailable "
                        f"({type(e).__name__})")
                continue
            if not parsed.get("answered"):
                continue
            # THE ANSWER IS CHECKED, not trusted: a number outside the list
            # it was shown is the model wandering, and a payoff with no line
            # behind it is exactly the kind of plot claim nobody could audit
            # later.
            #
            # A LIST OR A BARE NUMBER, because an unconstrained retry answers
            # with whichever it feels like and both mean the same thing.
            raw = parsed.get("by")
            raw = raw if isinstance(raw, list) else [raw]
            picks = []
            for x in raw:
                try:
                    i = int(x)
                except (TypeError, ValueError):
                    continue
                if 1 <= i <= len(cands):
                    picks.append(i)
            if not picks:
                continue
            # THE FIRST ONE IT NAMED, not the earliest chapter among them.
            # Fable's finding, 2026-09-04: the ask says "one or two, BEST
            # first", so the model has already ranked them - and taking the
            # minimum ordinal instead dated the payoff to a HINT in chapter
            # 5 when the answer it actually meant was in chapter 9.
            # Earliest-wins is right for a plant, where the question was
            # raised first; it is wrong for a payoff, where the model was
            # asked which line answers it.
            hit = cands[picks[0] - 1]
            answer = " ".join((parsed.get("answer") or "").split())
            try:
                sure = max(0.0, min(1.0, float(parsed.get("sure"))))
            except (TypeError, ValueError):
                sure = None
            # THE LANDING IS SHARED with the batched flow: `_land_close`
            # carries the second reading, the payoff citation and the
            # proposal, so a batched close and a single one cannot come to
            # mean different things.
            landed = _land_close(con, t, hit, answer, before=before,
                                 verify=verify, world_id=world_id,
                                 run_id=run_id, auto=auto, model=model,
                                 provider=provider, say=say, sure=sure,
                                 **resolve_kw)
            if landed == "refused":
                refused += 1
                break
            made += 1
            if before:
                before_n += 1
            break

    if batch != 1:
        # THE BATCHED FLOW. The guards are the same four the loop above
        # applies - deferral, an open state, a pending proposal, candidates
        # - collected first, because the questions are independent of one
        # another's answers. Only the DIRECTIONS are ordered, and two rounds
        # keep that order: every eligible question is asked FORWARD first,
        # and only a thread still open (and not refused) after that round is
        # asked the BEFORE question - which is exactly what the per-thread
        # break enforces one at a time.
        forward: list[dict] = []
        eligible: list[dict] = []
        for tid in thread_ids:
            ok_forward = _later_chapters(con, tid) >= PAYOFF_MIN_LATER
            if not ok_forward:
                deferred += 1
            t = con.execute("SELECT * FROM threads WHERE id=?",
                            (tid,)).fetchone()
            if not t or t["thread_state"] != "open":
                continue
            if con.execute(
                    "SELECT 1 FROM proposals WHERE target_kind='thread' AND "
                    "target_id=? AND action='update' AND status='pending'",
                    (tid,)).fetchone():
                continue
            planted = (con.execute(
                "SELECT ordinal FROM chapters WHERE id=?",
                (t["planted_chapter"],)).fetchone()
                if t["planted_chapter"] else None)
            row = {"t": t, "planted": planted}
            # A DEFERRED thread still joins the before round: reading what
            # came before the question needs nothing after it.
            eligible.append(row)
            if ok_forward:
                forward.append(row)
        settled_ids: set = set()
        for before, pool in ((False, forward),
                             (True, eligible if look_before else [])):
            asks = []
            for row in pool:
                if row["t"]["id"] in settled_ids:
                    continue
                cands = payoff_candidates(con, row["t"]["id"], soon=soon,
                                          before=before)
                shared = bool(cands)
                if not cands and reach == "always" and not before:
                    cands = payoff_fallback(con, row["t"]["id"])
                    if cands:
                        reached += 1
                cands = [c for c in cands if c.get("ordinal")]
                if not cands:
                    continue        # nothing even mentions it: open, free
                asks.append({**row, "cands": cands, "shared": shared})
            if not asks:
                continue
            size = len(asks) if batch <= 0 else max(1, batch)
            for s in range(0, len(asks), size):
                bunch = asks[s:s + size]
                asked += len(bunch)
                if before:
                    before_asked += len(bunch)
                # AS IT STARTS, as ever: a batch to a local model is minutes,
                # and a line written afterwards narrates the past.
                if say:
                    say(f"    one call over {len(bunch)} question(s)"
                        + (" (looking before the question)" if before else "")
                        + f" - {s + len(bunch)} of {len(asks)} this round",
                        runlog.HEADLINE)
                got = _ask_payoff_batch(con, bunch, before=before,
                                        model=model, provider=provider,
                                        run_id=run_id, say=say, **resolve_kw)
                for row, (hit, answer, sure) in zip(bunch, got):
                    if hit is None:
                        continue
                    landed = _land_close(
                        con, row["t"], hit, answer, before=before,
                        verify=verify, world_id=world_id, run_id=run_id,
                        auto=auto, model=model, provider=provider, say=say,
                        sure=sure, **resolve_kw)
                    settled_ids.add(row["t"]["id"])
                    if landed == "refused":
                        refused += 1
                    else:
                        made += 1
                        if before:
                            before_n += 1
    con.commit()
    # A HEADLINE, because this is the pass's account of itself and it was
    # filed as detail - hidden unless he ticks "every step" - while a second
    # summary at the call site guessed at the same thing and guessed wrong.
    # It is now the ONLY summary, so it has to carry what he does next.
    # UNCONDITIONAL. A pass that ran and asked nobody anything still ran,
    # and saying nothing is indistinguishable from not running - which is
    # exactly how the payoff spent three runs never executing (finding 22).
    if say and not (asked or deferred):
        say(f"    payoff check: nothing to ask - "
            + ("no open threads" if not thread_ids else
               "every open thread is already settled"), runlog.HEADLINE)
    if say and (asked or deferred):
        # QUESTIONS, NOT CALLS (2026-09-06). `asked` counts both directions,
        # so run 2's summary said "over 83 question(s)" two lines under a
        # headline that had promised "up to 42" - the same questions, counted
        # twice once the before-round joined. The number here is now the
        # forward reads, with the backward reads named beside it.
        say(f"    payoff check over {asked - before_asked} question(s)"
            + (f" ({before_asked} also read back before their asking)"
               if before_asked else "")
            + f": {made} "
            + ("closed" if auto else "proposed closed")
            + (f", {before_n} of them answered before they were asked"
               if before_n else "")
            + (f"; {refused} refused on a second reading" if refused else "")
            + (f"; {reached} asked on the later events alone, nothing shared "
               "their wording" if reached else "")
            + (f"; {deferred} left alone - the book does not go far enough "
               "past them yet" if deferred else "")
            + (" - rule on them in the Queue" if made and not auto else ""),
            runlog.HEADLINE)
    return {"asked": asked, "proposed": made, "applied": made if auto else 0,
            "deferred": deferred, "reached": reached, "refused": refused,
            "before": before_n}


def candidates(con: sqlite3.Connection, story_id: int) -> list[tuple[int, int, float]]:
    """Pairs Python thinks MIGHT be the same question, with their similarity.

    Free, and it is what keeps the model's job small: it never sees the pairs
    that are obviously unrelated, and never re-litigates the pairs that were
    already merged at the door.
    """
    rows = con.execute(
        "SELECT id, description FROM threads WHERE story_id=? ORDER BY id",
        (story_id,)).fetchall()
    sketches = {r["id"]: nlp.sketch(r["description"]) for r in rows}
    out = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            sim = nlp.similarity(sketches[a["id"]], sketches[b["id"]])
            if CANDIDATE_LOW <= sim < CANDIDATE_HIGH:
                out.append((a["id"], b["id"], round(sim, 3)))
    return out


def _context(con: sqlite3.Connection, thread_id: int) -> list[str]:
    return [anchors.text_of(con, c["sentence_id"]).replace("\n", " ")
            for c in con.execute(
                "SELECT sentence_id FROM citations WHERE target_kind='thread' "
                "AND target_id=? AND anchor_state!='broken'", (thread_id,))]


def _shape_note(description: str) -> str:
    """The cue the door would refuse a NEW thread for, as a short note.

    ONE IMPLEMENTATION with the door: `intake` owns what these shapes are, so
    the reread cannot come to disagree with what a scan admits. An empty
    string means the wording looks like a question the book can answer.
    """
    from . import intake
    if intake._interpretive(description):
        return "asks what something means, not what happens"
    if intake._orphan(description):
        return "its subject is a pronoun naming nothing"
    return ""


def retire_cue(con: sqlite3.Connection, thread_id: int,
               description: str = "") -> str:
    """What PYTHON has against this row, or "" if it has nothing.

    HIS RULING, 2026-09-06: a bare `real: false` may not retire a thread
    unattended. THE MECHANICS NOMINATE, THE MODEL RULES - and on the 24B run
    the mechanics nominated NOTHING. Across all eight reread calls Python put
    a `[shape]` mark on ONE line of eighty-nine, and the model retired
    thirty-three, of which twenty-five were wrong. A verdict with nothing
    behind it was landing on the record unread.

    So the model still rules either way; what the cue decides is whether the
    ruling LANDS or waits on a card. Where Python agrees something is off, a
    retirement is two independent judgements and applies as it always did.
    Where Python has nothing, one wrong answer costs a card instead of a
    thread. `sharpen`, `merge` and the close are untouched by this: they
    change a row, and retirement is the only one that takes a question out of
    every later pass - including the payoff, which skips `obsolete`.

    Two things count as a cue, both of them Python's own:
      - the shape the door itself refuses on a new thread (`_shape_note`);
      - no surviving source, which makes the ask unanswerable on its own
        terms - the prompt says to answer from the sentences shown, and there
        are none.
    """
    if not description:
        row = con.execute("SELECT description FROM threads WHERE id=?",
                          (thread_id,)).fetchone()
        description = (row["description"] if row else "") or ""
    shape = _shape_note(description)
    if shape:
        return shape
    if not _context(con, thread_id):
        return "no surviving source to judge it against"
    return ""


def counts(con: sqlite3.Connection, world_id: int) -> dict:
    """`{open, closed, retired}` for a world's threads.

    THREE NUMBERS, because `threads` carries two states and both decide.
    `thread_state` says where the QUESTION stands - open, paid off,
    abandoned - and `status` says where the ROW stands. The reread's
    `invalid` verdict sets `status='obsolete'` and leaves the narrative state
    alone, so anything splitting on `thread_state` by itself counts a retired
    thread as open. That is exactly what the Threads screen did while the
    Timeline did not, off one record, on one day: 215 against 203.

    RETIRED IS ITS OWN NUMBER rather than folded into closed: a thread ruled
    out was never ANSWERED, and counting it as closed would say the book
    resolved something it never raised.
    """
    row = con.execute(
        "SELECT "
        "SUM(t.status != 'obsolete' AND t.thread_state = 'open') AS open_n, "
        "SUM(t.status != 'obsolete' AND t.thread_state != 'open') AS closed_n, "
        "SUM(t.status = 'obsolete') AS retired_n "
        "FROM threads t JOIN stories s ON t.story_id=s.id "
        "WHERE s.world_id=?", (world_id,)).fetchone()
    return {"open": row["open_n"] or 0, "closed": row["closed_n"] or 0,
            "retired": row["retired_n"] or 0}


def build_prompt(con: sqlite3.Connection, thread_ids: list[int]) -> str:
    blocks = []
    for tid in thread_ids:
        t = con.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
        if not t:
            continue
        # THE MECHANICS NOMINATE, THE MODEL RULES - his standing rule, and
        # the reason this is a mark on the line rather than a filter over the
        # list. The door refuses this shape outright on a NEW thread, where
        # nothing is lost by asking again next chapter; a thread already on
        # the record is his, and retiring 170 of them on a regex is a verdict
        # a regex has not earned.
        shape = _shape_note(t["description"])
        lines = [f"[{t['id']}] {t['description']}"
                 + (f"   [shape: {shape}]" if shape else ""),
                 f"      planted: chapter {t['planted_chapter']}"
                 + (f", resolved: chapter {t['resolved_chapter']}"
                    if t["resolved_chapter"] else ", still open")]
        for s in _context(con, tid) or ["      (no surviving source)"]:
            lines.append(f"      source: {s[:160]}")
        blocks.append("\n".join(lines))
    # No shape example in the template (2026-09-06): `call.ask` appends the
    # rendered shape only where no grammar constrains the reply.
    return PROMPT.format(threads="\n\n".join(blocks))


def _propose(con, world_id, tid, action, proposed, reason, run_id) -> int:
    con.execute(
        "INSERT INTO proposals (world_id, target_kind, target_id, action, "
        "proposed, reason, run_id, status, created_at) "
        "VALUES (?,'thread',?,?,?,?,?,'pending',?)",
        (world_id, tid, action, str(proposed), reason, run_id, db_next.now()))
    return con.execute("SELECT last_insert_rowid() i").fetchone()["i"]


def apply_mode(con, **scopes) -> str:
    """`queue` or `auto` - does a thread ruling wait for him, or land?

    His ruling of 2026-08-31, for Everything: *"I want the thread marks to be
    auto accepted on max mode, with the LLM making the judgement call"*, and
    all four actions, not only the close.
    """
    from . import matrix
    value, _ = matrix.layered(con, "thread_apply", **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})
    return "auto" if str(value or "queue").lower() == "auto" else "queue"


def _settle(con, proposal_id: int, auto: bool) -> None:
    """Apply a proposal at once, where the profile says the model may rule.

    THROUGH `authority.resolve`, the same path a click takes, rather than a
    second implementation of what each action means. That also leaves the
    trail: the proposal row is still there, marked accepted, so every ruling
    the model made on its own can be read back afterwards - which is the whole
    difference between automatic and invisible.
    """
    if not auto:
        return
    from . import authority
    authority.resolve(con, proposal_id, "accept")


# HOW MANY THREADS RIDE IN ONE REREAD. The batching used to live in
# `check_story` and `secondlook.job_threads` called `check` DIRECTLY, so a
# second look over a world sent every thread it had in ONE prompt - 94 of
# them, each with its planting and up to three source sentences, to a local
# 24B. It did not fail; it sat there. Nothing narrated, so the screen said
# "starting on 94 threads" and then nothing at all, and the only thing to do
# with it was press Stop.
#
# SO THE BATCHING MOVED INTO `check`, where neither caller can go round it -
# the same reason `_fold_alias` is one function. Twelve, matching
# `secondlook.ALIAS_BATCH`, because these are the same kind of question: a
# short row and a short verdict, many of them.
#
# NOT `granularity`. `check_story` used that dial as the batch size, and it
# means how many output KINDS ride in one EXTRACT call - on Everything it is
# 1, which would have sent ninety-four separate calls to reread ninety-four
# threads. The two numbers were never the same question.
CHECK_BATCH = 12


def batches(con: sqlite3.Connection, world_id: int,
            thread_ids: list[int]) -> list[list[int]]:
    """The reread's batches, BY SUBJECT rather than by id (2026-09-04).

    `duplicate_of` is judged within a batch and always was, so two threads
    asking the same thing from chapters 3 and 19 - forty ids apart - never
    met, and the one verdict that could have folded them could not fire.
    Here a thread's subject is the entities its wording names, resolved
    through names AND aliases by `retrieval.anchor_entities` - measured on
    his record at 40 of 40 open threads, a millisecond each - and threads
    sharing a subject ride together. DERIVED, not stored: the record already
    knows who a question is about, and a column saying so again would be a
    second place for it to be wrong.

    Threads naming nobody fall back to a sketch neighbourhood among
    themselves, and after that to id order, so a thread with no subject is
    still checked. Clusters bigger than a batch are split; smaller ones are
    packed together in order of their earliest thread.
    """
    from . import retrieval
    ids = list(dict.fromkeys(int(i) for i in thread_ids))
    if len(ids) <= 1:
        return [ids] if ids else []
    descs, subjects = {}, {}
    for tid in ids:
        row = con.execute("SELECT description FROM threads WHERE id=?",
                          (tid,)).fetchone()
        descs[tid] = (row["description"] if row else "") or ""
        try:
            subjects[tid] = set(retrieval.anchor_entities(
                con, world_id, retrieval.parse(descs[tid])))
        except Exception:                                     # noqa: BLE001
            subjects[tid] = set()

    parent = {tid: tid for tid in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            # THE EARLIER THREAD IS THE ROOT, so a cluster is ordered by its
            # oldest question the way everything else about threads is.
            parent[max(ra, rb)] = min(ra, rb)

    first_for: dict = {}
    for tid in ids:
        for e in subjects[tid]:
            if e in first_for:
                union(tid, first_for[e])
            else:
                first_for[e] = tid
    nobody = [tid for tid in ids if not subjects[tid]]
    sketches = {tid: nlp.sketch(nlp.question_core(descs[tid]))
                for tid in nobody}
    for i, a in enumerate(nobody):
        for b in nobody[:i]:
            if nlp.similarity(sketches[a], sketches[b]) >= CANDIDATE_LOW:
                union(a, b)
                break

    clusters: dict = {}
    for tid in ids:
        clusters.setdefault(find(tid), []).append(tid)
    out: list[list[int]] = []
    cur: list[int] = []
    for root in sorted(clusters):
        members = sorted(clusters[root])
        for i in range(0, len(members), CHECK_BATCH):
            chunk = members[i:i + CHECK_BATCH]
            if cur and len(cur) + len(chunk) > CHECK_BATCH:
                out.append(cur)
                cur = []
            cur.extend(chunk)
    if cur:
        out.append(cur)
    return out


def check(con: sqlite3.Connection, thread_ids: list[int], *, world_id: int,
          model: str = "", provider=None, run_id: int | None = None,
          say=None, **resolve_kw) -> dict:
    """Reread the given threads, in batches. What was proposed, per action.

    Nothing is applied. Every finding is a card the author rules on, which is
    the whole reason this call has no blast radius despite touching the table
    that most needed the help.

    DUPLICATE DETECTION IS WITHIN A BATCH, and always was - `duplicate_of` is
    checked against `known`, the ids of the threads in this prompt. That is
    why the batches are cut by SUBJECT (`batches`): two questions about one
    person meet in one prompt however far apart their ids are.

    ONLY OPEN THREADS COME IN HERE (2026-09-06). A thread the book has
    ANSWERED was being handed to a validity check whose own criterion read "a
    question the text already answers is not a thread" - with `resolved:
    chapter N` rendered onto its line by `build_prompt`, so the prompt
    supplied both the charge and the evidence. Sixteen of the 24B run's
    thirty-three retirements came back reading *"Already marked as resolved,
    so not an open thread"*, and every one of them was a thread that had paid
    off, several with the payoff sentence already recorded against it.
    Nothing here judges a close - `real`, `sharper` and `duplicate_of` are
    all questions about the ASKING - so a closed thread has nothing to gain
    from the call and a run's finished work to lose. The payoff pass has
    filtered `obsolete` since it was written; this is the same filter, one
    pass earlier.

    IN `check` RATHER THAN IN THE CALLERS, for the reason the batching moved
    here: `check_story` and `secondlook.job_threads` both reach the model
    through this function, and a rule either caller can go round is not a
    rule.
    """
    if not thread_ids:
        return {"checked": 0, "proposed": {}}
    live, skipped = [], {}
    for tid in thread_ids:
        row = con.execute("SELECT status, thread_state FROM threads WHERE "
                          "id=?", (tid,)).fetchone()
        if not row:
            continue
        if row["status"] == "obsolete":
            skipped["retired"] = skipped.get("retired", 0) + 1
        elif row["thread_state"] != "open":
            skipped["closed"] = skipped.get("closed", 0) + 1
        else:
            live.append(tid)
    # SAID, NOT SWALLOWED. A count computed and not rendered is a bug, so the
    # pass reports what it declined to reread as well as what it read.
    if say and skipped:
        say("    " + ", ".join(
            f"{n} {k} thread{'s' if n != 1 else ''} left alone"
            for k, n in sorted(skipped.items())), runlog.DETAIL)
    if not live:
        return {"checked": 0, "proposed": {}, "skipped": skipped}
    parts = batches(con, world_id, live)
    total = {"checked": 0, "proposed": {}}
    for k, part in enumerate(parts, start=1):
        if say and len(parts) > 1:
            say(f"    rereading batch {k} of {len(parts)} "
                f"({len(part)} thread{'s' if len(part) != 1 else ''})",
                runlog.HEADLINE)
        got = _check_batch(con, part, world_id=world_id, model=model,
                           provider=provider, run_id=run_id, say=say,
                           **resolve_kw)
        total["checked"] += got.get("checked", 0)
        total["applied"] = total.get("applied", 0) + got.get("applied", 0)
        total["queued"] = total.get("queued", 0) + got.get("queued", 0)
        total["tier"] = got.get("tier", total.get("tier"))
        for k2, v in got.get("proposed", {}).items():
            total["proposed"][k2] = total["proposed"].get(k2, 0) + v
    total["skipped"] = skipped
    return total


def _check_batch(con: sqlite3.Connection, thread_ids: list[int], *,
                 world_id: int, model: str = "", provider=None,
                 run_id: int | None = None, say=None, **resolve_kw) -> dict:
    """One reread call over one batch. `check` cuts the batches.

    READ THE WHOLE ANSWER BEFORE ACTING ON ANY OF IT (2026-09-06). Every
    verdict used to be applied where it was parsed, so the batch's items could
    not be weighed against each other - and two of them, judged one at a time,
    destroyed each other. Threads 85 and 91 each named the other as a
    duplicate; BOTH were retired, and the same happened to 99 and 106. The
    fold that exists to prevent exactly that could not fire, because
    `real: false` was handled first and returned.

    So: pass one reads, pass two applies, and between them Python holds two
    guarantees a prompt can only ask for -
      - A DUPLICATE IS A FOLD, NOT A RETIREMENT. `duplicate_of` is read
        whatever `real` says. Folding keeps the evidence: the loser's
        citations move to the survivor, where retiring both loses them.
      - A FOLD'S SURVIVOR IS NEVER RETIRED IN THE SAME BATCH, and neither is
        the thread being folded away - the fold already settles it.
    """
    prompt = build_prompt(con, thread_ids)
    parsed, res, _ = call.ask(con, "thread-check", prompt, schema=SCHEMA,
                              model=model, provider=provider, run_id=run_id,
                              **resolve_kw)

    made: dict[str, int] = {}
    known = set(thread_ids)
    auto = apply_mode(con, **resolve_kw) == "auto"

    # ---- pass one: read every verdict, act on none of it.
    retire: dict[int, str] = {}
    folds: dict[tuple, str] = {}
    sharpens: list[tuple] = []
    for item in parsed.get("threads") or []:
        tid = item.get("id")
        if tid not in known:
            continue        # a judgement about a thread nobody asked about
        why = (item.get("why") or "").strip()

        dup = item.get("duplicate_of")
        if dup and dup in known and dup != tid:
            # Earliest wins, as everywhere else: fold the LATER thread into
            # the earlier one rather than whichever the model happened to name
            # first - which also makes a mutual pair ONE proposal, not two.
            keep, drop = sorted((tid, dup))
            folds.setdefault((keep, drop), why)
            continue

        if item.get("real") is False:
            retire[tid] = why
            continue

        sharper = (item.get("sharper") or "").strip()
        if sharper:
            sharpens.append((tid, sharper, why))

    for keep, drop in folds:
        retire.pop(keep, None)
        retire.pop(drop, None)

    # ---- pass two: apply.
    applied = queued = 0
    for (keep, drop), why in sorted(folds.items()):
        _settle(con, _propose(
            con, world_id, drop, "merge", keep,
            why or f"asks the same question as thread {keep}", run_id), auto)
        made["merge"] = made.get("merge", 0) + 1
        applied, queued = (applied + 1, queued) if auto else (applied, queued + 1)

    for tid, why in sorted(retire.items()):
        # HIS RULING, 2026-09-06: unattended only where Python agrees. See
        # `retire_cue` - the model still rules, the cue decides whether the
        # ruling lands now or waits on a card.
        cue = retire_cue(con, tid)
        pid = _propose(con, world_id, tid, "invalid", "", why or
                       "not an unresolved question the story raises", run_id)
        if cue and auto:
            _settle(con, pid, True)
            applied += 1
        else:
            queued += 1
        made["invalid"] = made.get("invalid", 0) + 1

    for tid, sharper, why in sharpens:
        current = con.execute("SELECT description FROM threads WHERE id=?",
                              (tid,)).fetchone()
        if current and nlp.normalise(sharper) != nlp.normalise(
                current["description"]):
            _settle(con, _propose(con, world_id, tid, "sharpen", sharper,
                                  why or "a more specific wording",
                                  run_id), auto)
            made["sharpen"] = made.get("sharpen", 0) + 1
            applied, queued = (applied + 1, queued) if auto else (applied,
                                                                 queued + 1)

    con.commit()
    return {"checked": len(thread_ids), "tier": res.tier, "proposed": made,
            "applied": applied, "queued": queued}


def check_story(con: sqlite3.Connection, story_id: int, *, world_id: int,
                **kw) -> dict:
    """Every thread in a story, batched by the resolved granularity.

    Selected threads are the expected use - his words, "or just selected ones
    most likely" - so this is the deliberate whole-table pass, and it is priced
    like one.
    """
    ids = [r["id"] for r in con.execute(
        "SELECT id FROM threads WHERE story_id=? ORDER BY id", (story_id,))]
    if not ids:
        return {"checked": 0, "proposed": {}}
    # `check` BATCHES ITSELF NOW, so this is the id query and nothing else.
    # It used to size the batch from `granularity`, which is a dial about how
    # many output kinds ride in one extract call - on Everything that is 1,
    # and a whole story's threads would have been reread one call at a time.
    return check(con, ids, world_id=world_id, **kw)
