"""Confidence: how far to trust a row.

THE MEASUREMENT IS UNCONDITIONAL. ONLY THE THRESHOLD MOVES.

Every cited row carries a score, at every profile, always. What a profile
changes is the bar it applies - refuse, hold, or admit. That is what let the
old three-position quote gate dissolve: the trilemma only existed while the
check had three possible answers, and a continuous measure has as many as you
like.

This phase COMPUTES and EXPLAINS. It gates nothing yet; the four hooks
(auto-approval, generation, review ordering, consolidation) arrive with the
matrix in phase 6, and every threshold here is a placeholder for phase 11.

THREE REGIMES, per profile:
  python              Fast. The model is not even asked for a self-report.
  python+selfreport   Strict / Medium. Python scores; the model's own opinion
                      is recorded beside it and never touches the number -
                      which is what makes calibration measurable later.
  model               Freeform. The model's own score IS the value, arriving as
                      an extra field in the same call. Thinner guarantee, and
                      that is what Freeform means.
"""
import re
import sqlite3
import math
import statistics

from . import anchors, db_next

# --------------------------------------------------------------------------
# EVERY NUMBER BELOW IS TEMPORARY.
#
# They were chosen WITH him, against worked examples on real prose, so they are
# informed rather than invented - but his words, 2026-08-29: "they are not
# locked in until they are tested and approved in the final product." Phase 11
# measures them against Lab runs on his own models, and he approves them there.
#
# Until that happens, nothing here may be described as what measurement
# determined, and the curve below is a starting position rather than a result.
# --------------------------------------------------------------------------
# Set against worked examples on real Alice prose, 2026-08-29, to targets he
# gave after reading them. PROVISIONAL - see the note above.
# `scripts/confidence_examples.py` prints the cases. The targets were:
#
#   1 source  0.75    the High floor exactly - the weakest thing still High
#   2 sources 0.80
#   3 sources 0.85
#   4+        0.90    the machine ceiling. 1.0 is reserved for the author.
#   inferred  ~0.45   "would still lose a coin toss, but trust inferences"
#   mis-cited ~0.10
#
# Those numbers fix the arithmetic almost completely: support must be worth
# 0.15 on a (sources-1)/3 curve, and everything else must total 0.75.
# EVERY BASIS SUMS TO 0.90, NOT 1.0. His ruling stands: 0.90 is the machine
# ceiling and 1.0 is reserved for the author, so a row he wrote always sorts
# above the best thing a model ever produced. A weight set totalling 1.0 would
# quietly hand a perfect machine row the author's own number.
CEILING = 0.90

WEIGHTS = {
    "anchored":       0.30,   # how well the manuscript backs this claim
    "grounded":       0.20,   # how much of its wording the source carries
    "anchor_health":  0.15,   # have those sources drifted or broken
    "support":        0.10,   # how many distinct sentences back it
    "stated":         0.05,   # read in the text, or inferred by the model
    "uncontradicted": 0.05,   # does it fight something protected
    "structure":      0.05,   # did S/P/O derivation succeed
}

# ANCHORING IS NOT A YES/NO, because the three ways a citation gets made are
# not equally good evidence and were all scoring 1.0. On his five-chapter run
# that made every model-cited fact "absolutely real" - 51 of 51 - so no fact
# could ever reach the queue however the bar moved.
#
#   the words genuinely agree   a mechanical test anyone can repeat
#   something read both         a judgement, and a 24B's judgement
#   shared uncommon words       a guess, and never counted as backing at all
#
# A claim can still reach the top band on a model citation: 0.80 anchored plus
# close wording plus a second sentence gets there. It just has to earn it.
# `unverified` scores what `rarity` scores - nothing. Both mean "a pointer
# worth keeping that nothing has confirmed", and `backing` already excludes
# them; this is the belt to that brace, so a future path that puts one in the
# backing list cannot make it count.
ANCHORED_BY = {"lexical": 1.0, "model": 0.80, "rarity": 0.0,
               "unverified": 0.0}

# THE TWO OF THOSE A PROFILE MAY SET, and why only two: `rarity` and
# `unverified` are 0.0 because nothing confirmed them, which is a fact about
# what they ARE rather than a trade a profile is entitled to make. Turning
# either into a number would let a profile score a guess as evidence, and that
# is the one thing the citation gate exists to prevent.
#
# HIS RULING, 2026-09-01, and the reason these became dials at all: a citation
# something READ scored 0.80 flat while one the words happened to agree with
# scored 1.00, so on `max` - the profile that buys the reading - the model's
# judgement was structurally worth less than a vocabulary coincidence, with no
# way to say otherwise. `max` sets 0.75 and multiplies by the certainty the
# model states, so a hedged reading scores below a confident one.
#
# RESOLVED FROM THE ROW'S OWN `profile` COLUMN, not from the profile that
# happens to be selected now. `rescore()` recomputes every python-regime row
# with no run around it, and a weight read from the current selection would
# make a score depend on which card was highlighted when he pressed a button -
# the same number meaning two things on two days. A row keeps the bargain it
# was made under.
ANCHOR_DIALS = {"lexical": "anchor_lexical", "model": "anchor_model"}
_ANCHOR_CACHE: dict = {}


def anchor_weights(con: sqlite3.Connection, profile: str = "") -> dict:
    """`ANCHORED_BY` as this profile has it. The shipped table when it says
    nothing, which is every profile but `max` as things stand.

    Cached per profile because `rescore` walks thousands of rows and every one
    of them would otherwise resolve the same two dials from the same files.
    """
    key = profile or ""
    if key in _ANCHOR_CACHE:
        return _ANCHOR_CACHE[key]
    out = dict(ANCHORED_BY)
    if profile:
        try:
            from . import matrix
            res = matrix.resolve(con, "extract", profile=profile)
            for label, dial in ANCHOR_DIALS.items():
                raw = res.get(dial)
                if raw is None:
                    continue
                out[label] = max(0.0, min(1.0, float(raw)))
        except Exception:                                     # noqa: BLE001
            # A PROFILE THAT NO LONGER EXISTS MUST NOT UNSCORE THE RECORD.
            # These rows outlive the profile that made them - he deletes and
            # forks profiles constantly - so an unresolvable name falls back
            # to the shipped table rather than taking `rescore` down with it.
            out = dict(ANCHORED_BY)
    _ANCHOR_CACHE[key] = out
    return out


def forget_anchor_weights() -> None:
    """Drop the cache. Called where a dial can have just changed."""
    _ANCHOR_CACHE.clear()

# --------------------------------------------------------------------------
# NOT EVERY KIND ANSWERS THE SAME QUESTION - his ruling, 2026-08-30.
#
# A fact says "the text states this", and the right test is whether a sentence
# states it. An EVENT says "this happened in this chapter", a RELATIONSHIP
# says "these two are connected", a THREAD says "the story raises this" - and
# none of those is a claim about any one sentence's wording. Judging them with
# the fact test measured the wrong thing and did it silently: on his five
# chapter run, 54 of 72 events, 12 of 16 relationships and 9 of 10 threads
# scored 0.10 while every one of them cited a live sentence in the right
# chapter. The whole record held exactly two confidence values, so no bar set
# anywhere between them could tell anything from anything.
#
# So the three PLACEMENT kinds are scored on whether they are FILED IN THE
# RIGHT PLACE: is the cast they name actually present in the chapter they cite
# (`in_chapter`), and do they share that chapter's distinguishing words
# (`grounded`, graded, where a fact's `anchored` is a yes/no). The remaining
# four signals are shared and mean the same thing in both bases.
PLACEMENT = {
    "in_chapter":     0.35,   # the entities it names are in the chapter it cites
    "grounded":       0.25,   # it shares that chapter's uncommon words
    "anchor_health":  0.15,   # its citations are live and have not drifted
    "support":        0.05,   # more than one sentence carries it
    "uncontradicted": 0.05,   # it does not fight something protected
    "structure":      0.05,   # its derivation succeeded
}

# Corroboration curve. One source contributes NOTHING - it is the baseline a
# fact has to clear, not a bonus - and the fourth is where it saturates.
#
# SOURCES ARE SENTENCES, not chapters. They were chapters until 2026-08-30,
# left over from before citations pointed at sentences - and since a chapter
# is scanned in one pass, every citation on a row came from the same chapter,
# so this term was structurally zero on every row ever scored. That put the
# machine ceiling at 0.75, which is also the `high` floor exactly: every
# believed fact in his record sat precisely on the band boundary.
SUPPORT_STEP = 3

# An inference cannot usually be lexically anchored: it was concluded, not
# read, so its words are not in the text. Scoring `anchored` at zero for that
# punishes it twice for the same one thing - so a DECLARED inference with a
# live citation gets partial credit here, and pays the rest on `stated`.
INFERRED_ANCHORED = 0.35
INFERRED_SCORE = 0.45

FALLBACK_STRUCTURE = 0.5

# Drift bites harder than it did (0.6 -> 0.25), his call. A source that changed
# under a fact is most of the way to being gone.
ANCHOR_WEIGHT = {"ok": 1.0, "rebased": 1.0, "drifted": 0.25, "broken": 0.0}
# THE FIVE BANDS, his ranges 2026-08-30. Fixed cuts on the score, and they
# are DESCRIPTIVE - what the machine DOES at each end is the profile's call,
# overridable per run, not baked in here.
#
#   0.00-0.25  complete trash
#   0.25-0.40  maybe trash
#   0.40-0.60  a coin toss
#   0.60-0.75  probably real
#   0.75-1.00  absolutely real
# Each band carries the WORDS a person reads and a SLUG safe for a class name
# or a query string. Two forms because the words have spaces in them, and a
# template that builds `t-{band}` from the words silently emits a broken class.
BANDS = (("absolutely real", "real",       0.75),
         ("probably real",   "probably",   0.60),
         ("a coin toss",     "coin-toss",  0.40),
         ("maybe trash",     "maybe-trash", 0.25))
TRASH = ("complete trash", "trash")
UNSCORED = ("unscored", "unscored")

# Where a graded overlap counts as fully grounded. A summary is not a
# quotation: measured on real claims, a sentence that genuinely carries an
# event scores 0.23-0.40 of the claim's rarity mass, because the description
# compresses it. So 0.40 is full marks and the scale runs down from there.
# A NUMBER TO TUNE, not a fact - it belongs with the other Lab numbers.
GROUNDED_FULL = 0.40

# WHICH SIGNAL SET EACH KIND IS JUDGED ON. Facts are judged on whether the
# text states them; the other three on whether they are filed in the right
# place. Same machinery, same 0-1 normalisation, same drawer.
# THE PLACEMENT KINDS DO NOT ALL ANSWER THE SAME WAY, measured on his first
# complete 48-chapter run. Averaged over the record:
#
#                 in_chapter   grounded
#   relationship      0.82       0.27
#   thread            0.92       0.09
#
# `in_chapter` - the signal that asks the right question - is doing its job on
# both. `grounded`, the word overlap with the cited sentence, is not measuring
# anything for them: a THREAD IS A QUESTION the chapter raises and never
# states, so it shares no words with any sentence BY CONSTRUCTION, and a
# relationship's note summarises a dynamic rather than quoting one.
#
# At the shared weights that cost a thread 0.23 of its score and a
# relationship 0.18, for failing a test neither can take. 102 of 191
# relationships and 45 of 92 threads sat on "a coin toss" as a result - in the
# queue not because they were doubtful but because the arithmetic suited them
# badly. Events keep the shared weights: they DO quote their chapter, and
# scored well on them.
TIED = {                       # relationships: two named parties, one sentence
    "in_chapter":     0.50,
    "grounded":       0.10,
    "anchor_health":  0.15,
    "support":        0.05,
    "uncontradicted": 0.05,
    "structure":      0.05,
}
RAISED = {                     # threads: a question the chapter never states
    "in_chapter":     0.55,
    "grounded":       0.05,
    "anchor_health":  0.15,
    "support":        0.05,
    "uncontradicted": 0.05,
    "structure":      0.05,
}

BASIS = {"fact": WEIGHTS, "event": PLACEMENT,
         "relationship": TIED, "thread": RAISED}

# WHICH KINDS ARE JUDGED ON PLACEMENT. Named rather than inferred by comparing
# a kind's weight table to PLACEMENT by identity - that test was true only
# while all three shared one dict, and silently sent relationships and threads
# down the FACT branch the moment they got tables of their own.
PLACEMENT_KINDS = frozenset({"event", "relationship", "thread"})

# Where each kind believes it belongs, when it has no citation to ask.
HOME_COLUMN = {"event": "chapter_id", "thread": "planted_chapter",
               "relationship": "first_seen_chapter"}

CLAIM_COLUMN = {
    "fact": "statement", "event": "description",
    "relationship": "note", "thread": "description",
}
TABLE = {"fact": "facts", "event": "events",
         "relationship": "relationships", "thread": "threads"}


def _band(value: float | None) -> tuple:
    if value is None:
        return UNSCORED
    for name, key, floor in BANDS:
        if value >= floor:
            return name, key
    return TRASH


def band(value: float | None) -> str:
    """The five words a writer sees. The number stays in the drawer."""
    return _band(value)[0]


def band_key(value: float | None) -> str:
    """The same band as a slug, for a class name or a filter parameter."""
    return _band(value)[1]


# --------------------------------------------------------------------------
# The signals
# --------------------------------------------------------------------------
def _cited_chapters(con: sqlite3.Connection, kind: str, target_id: int) -> set:
    """The chapters this row's citations point into."""
    return {r["source_id"] for r in con.execute(
        "SELECT DISTINCT source_id FROM citations WHERE target_kind=? AND "
        "target_id=? AND source_kind='chapter'", (kind, target_id)).fetchall()}


def _cast_named(con: sqlite3.Connection, chapter_id: int, text: str) -> set:
    """Entity ids this text names, out of the cast of that chapter's world.

    Same word-boundary discipline `mentions` uses, through the same `_pattern`
    helper, so "Hope" does not match "hope" and the two never disagree about
    who a sentence names.
    """
    row = con.execute(
        "SELECT s.world_id w FROM chapters c JOIN works k ON c.work_id=k.id "
        "JOIN stories s ON k.story_id=s.id WHERE c.id=?", (chapter_id,)).fetchone()
    if row is None:
        return set()
    found = set()
    for e in con.execute("SELECT id, name FROM entities WHERE world_id=?",
                         (row["w"],)).fetchall():
        pat = _pattern(e["name"])
        if pat and pat.search(text):
            found.add(e["id"])
    return found


def _mentioned_in(con: sqlite3.Connection, ids, chapter_id: int) -> float:
    """The share of these entities the chapter actually mentions."""
    if not ids:
        return 0.0
    got = {r["entity_id"] for r in con.execute(
        "SELECT entity_id FROM mentions WHERE chapter_id=?",
        (chapter_id,)).fetchall()}
    return len(set(ids) & got) / len(ids)


def _placement_signals(con: sqlite3.Connection, kind: str, row,
                       cites, claim: str) -> dict:
    """Is this filed in the right place - the question these kinds answer.

    An event does not claim that a sentence says it; it claims that it
    HAPPENED HERE. A relationship claims two people are connected. A thread
    claims the story raises a question. Asking any of them to survive a
    quotation test measures something they never asserted.
    """
    live = [c for c in cites if c["anchor_state"] != "broken"]
    home = _cited_chapters(con, kind, row["id"])
    col = HOME_COLUMN.get(kind)
    if not home and col and col in row.keys() and row[col]:
        home = {row[col]}

    # GROUNDED, graded. The share of the claim's distinguishing words the
    # sentences it cites actually cover, scaled so a real summary reaches
    # full marks - see GROUNDED_FULL.
    if live:
        grounded = min(1.0, statistics.fmean(
            anchors.overlap(con, c["sentence_id"], claim)
            for c in live) / GROUNDED_FULL)
    else:
        grounded = 0.0

    # IN_CHAPTER. For a relationship the parties are named in columns, so the
    # test can be sharper: both in the cited SENTENCE is the strongest thing
    # a mechanism this cheap can see.
    if not home:
        in_chapter = 0.0
    elif kind == "relationship":
        pair = [row["entity_a"], row["entity_b"]]
        best = 0.0
        for c in live:
            text = anchors.text_of(con, c["sentence_id"])
            named = _cast_named(con, next(iter(home)), text)
            if all(p in named for p in pair):
                best = 1.0
                break
        if not best:
            share = max(_mentioned_in(con, pair, ch) for ch in home)
            best = 0.75 if share == 1.0 else (0.4 if share else 0.0)
        in_chapter = best
    else:
        cast = set()
        for ch in home:
            cast |= _cast_named(con, ch, claim)
        # NAMES NOBODY, SO THE TEST CANNOT RUN. An event like "a storm broke"
        # names no entity and must not be punished for it - the words it
        # shares with the chapter are then the only evidence there is.
        in_chapter = (max(_mentioned_in(con, cast, ch) for ch in home)
                      if cast else grounded)

    health = (statistics.fmean(
        ANCHOR_WEIGHT.get(c["anchor_state"], 0.0) for c in cites)
        if cites else 0.0)
    sources = len({c["sentence_id"] for c in live})
    keys = row.keys()
    structure = 1.0
    if "pred" in keys and not (row["pred"] or "").strip():
        structure = FALLBACK_STRUCTURE
    contradicted = con.execute(
        "SELECT COUNT(*) c FROM flags WHERE kind IN ('contradiction',"
        "'continuity') AND "
        "status='open' AND detail LIKE ?", (f"%{kind}:{row['id']}%",)
    ).fetchone()["c"]
    return {
        "in_chapter": in_chapter,
        "grounded": grounded,
        "anchor_health": health,
        "support": min(1.0, max(0, sources - 1) / SUPPORT_STEP),
        "uncontradicted": 0.0 if contradicted else 1.0,
        "structure": structure,
    }


# WHICH FLAG KINDS MEAN "THIS FIGHTS SOMETHING". Two, and that is a fix
# rather than a taxonomy: `continuity.check_run` has always written its
# verdicts as `kind='continuity'` while every reader of the `uncontradicted`
# signal looked for `kind='contradiction'`, so the signal scored a clean 1.0
# on a row the app had already flagged. Both names are read rather than one
# being swept, because `flagcheck` and `extraction` select `continuity` by
# name and renaming it would move the bug rather than fix it.

def signals(con: sqlite3.Connection, kind: str, target_id: int) -> dict:
    """Each signal, normalised 0-1, higher meaning more trustworthy.

    Returned by name so the drawer can show the working. A weighted sum is
    only as explainable as its parts are visible, so every caller gets the
    parts rather than just the total.
    """
    row = con.execute(f"SELECT * FROM {TABLE[kind]} WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return {}
    claim = row[CLAIM_COLUMN[kind]] or ""

    if kind in PLACEMENT_KINDS:
        cites = con.execute(
            "SELECT * FROM citations WHERE target_kind=? AND target_id=?",
            (kind, target_id)).fetchall()
        return _placement_signals(con, kind, row, cites, claim)

    cites = con.execute(
        "SELECT * FROM citations WHERE target_kind=? AND target_id=?",
        (kind, target_id)).fetchall()

    if cites:
        live = [c for c in cites if c["anchor_state"] != "broken"]
        backing = [c for c in live
                   if anchors.verify(con, c["sentence_id"], claim)]
        # EVIDENCE IS CUMULATIVE. A composite fact rests on two sentences, each
        # stating half of it - neither verifies alone, both together do. Asking
        # only the one-sentence question scored a properly cited composite as
        # unanchored, which is the opposite of true. `backs` requires every
        # contributing sentence to add real coverage, so loosely related
        # citations cannot union their way over the bar.
        if not backing and len(live) > 1 and anchors.backs(
                con, [c["sentence_id"] for c in live], claim):
            backing = list(live)
        # A CITATION SOMETHING READ AND CONFIRMED IS BACKING. The lexical test
        # is a proxy for support, and a claim that rewords its source fails it
        # while being perfectly cited - "Utarou suffered extreme depression for
        # approximately one year" against "Utarou was extremely depressed, and
        # this persisted for the next year". Eleven facts of thirty-eight on
        # one run were in exactly that position: right sentence, scored as
        # though they had none.
        if not backing and anchors.confirmed(con, kind, target_id):
            backing = [c for c in live if c["cited_by"] == "model"]
        # ANCHORED IS A YES/NO, and SUPPORT counts only the citations that
        # actually back the claim. Both halves of that matter:
        #
        # The first draft scored `anchored` as the FRACTION of citations that
        # verify, which made the score non-monotonic - a fact citing one good
        # sentence scored 0.87, and the SAME fact citing that sentence plus a
        # weaker second one scored 0.76. More evidence made it look worse,
        # which is indefensible. A claim is either backed by the manuscript or
        # it is not; how WELL backed is what `support` is for.
        #
        # So a spurious extra citation now neither helps nor hurts, and every
        # genuine one helps. There is no way to lower a score by adding
        # evidence.
        # The best evidence wins, so an extra weak citation never lowers a
        # score - the non-monotonicity argument above still holds, it is just
        # graded now instead of binary.
        weights = anchor_weights(
            con, row["profile"] if "profile" in row.keys() else "")

        def _weigh(c) -> float:
            """One citation's worth, which for a read one includes how sure
            the reader said it was.

            A citation with no certainty recorded is taken at full weight -
            that is every citation made before the check started asking, and
            every model that answers with the sentence number alone. Absent is
            not the same answer as zero, the same distinction `judge_entities`
            had to learn about an unavailable check.
            """
            base = weights.get(c["cited_by"], 0.0)
            if c["cited_by"] != "model":
                return base
            try:
                sure = c["certainty"]
            except (KeyError, IndexError):
                sure = None
            return base if sure is None else base * max(0.0, min(1.0,
                                                                 float(sure)))

        anchored = max((_weigh(c) for c in backing), default=0.0)
        # A citation whose words genuinely agree is verified whatever it was
        # filed as, and outranks the label it carries - AT THE PROFILE'S OWN
        # LEXICAL WEIGHT rather than at a hard 1.0. This line was the real
        # home of "the mechanical test outranks everything": settable weights
        # above it would have changed nothing while it overwrote them.
        if any(anchors.verify(con, c["sentence_id"], claim) for c in backing):
            anchored = max(anchored, weights.get("lexical", 1.0))
        health = statistics.fmean(
            ANCHOR_WEIGHT.get(c["anchor_state"], 0.0) for c in cites)
        sources = len({c["sentence_id"] for c in backing})
    else:
        anchored = health = 0.0
        sources = 0

    keys = row.keys()
    inferred = "stated" in keys and not row["stated"]

    # A declared inference still has a SOURCE, just not a quotable one, so it
    # takes partial credit here rather than zero. Without this an honest
    # inference is punished twice - once on `anchored` for not being quotable
    # and again on `stated` for not being stated - which are the same fact
    # about it counted twice.
    if inferred and any(c["anchor_state"] != "broken" for c in cites):
        anchored = max(anchored, INFERRED_ANCHORED)

    # "Stated in the text" is a claim ABOUT a source, so it cannot be worth
    # anything when nothing anchors it: a row asserting it was read somewhere,
    # with nowhere to point, is weaker evidence than an honest inference rather
    # than stronger.
    if inferred:
        stated = INFERRED_SCORE
    elif anchored > 0:
        stated = 1.0
    else:
        stated = 0.0

    # Anchor health describes the QUALITY OF SUPPORT, and quality of support is
    # meaningless when nothing supports the claim. A pristine, unmoved citation
    # to a sentence about something else is not health. Same reasoning as
    # `stated` above, and between them they are what takes a mis-cited fact
    # from 0.30 down to 0.10.
    if not anchored:
        health = 0.0

    # `structure` is NOT gated the same way: it is a dedup-quality signal about
    # the statement itself, true or false, so it survives having no source.
    structure = 1.0
    if "pred" in keys and not (row["pred"] or "").strip():
        structure = FALLBACK_STRUCTURE

    contradicted = con.execute(
        "SELECT COUNT(*) c FROM flags WHERE kind IN ('contradiction',"
        "'continuity') AND "
        "status='open' AND detail LIKE ?", (f"%{kind}:{target_id}%",)
    ).fetchone()["c"]

    # HOW MUCH OF THE CLAIM THE SOURCE ACTUALLY CARRIES, graded, where
    # `anchored` asks whether it carries it at all. A fact that tracks its
    # sentence closely is better evidence than one that merely got a nod.
    grounded = 0.0
    if anchored:
        live_c = [c for c in cites if c["anchor_state"] != "broken"]
        if live_c:
            grounded = min(1.0, statistics.fmean(
                anchors.overlap(con, c["sentence_id"], claim)
                for c in live_c) / GROUNDED_FULL)

    return {
        "anchored": anchored,
        "grounded": grounded,
        "support": min(1.0, max(0, sources - 1) / SUPPORT_STEP),
        "stated": stated,
        "anchor_health": health,
        "uncontradicted": 0.0 if contradicted else 1.0,
        "structure": structure,
    }


def score(con: sqlite3.Connection, kind: str, target_id: int) -> tuple[float, dict]:
    """(value, breakdown). The breakdown is what the drawer renders.

    Each entry carries the raw signal, its weight and what it CONTRIBUTED, so
    "why did this score 0.41" is answerable by reading a table rather than by
    reasoning about an average.
    """
    sig = signals(con, kind, target_id)
    if not sig:
        return 0.0, {}
    w = BASIS[kind]
    breakdown = {name: {"value": round(v, 3), "weight": w[name],
                        "contributed": round(v * w[name], 4)}
                 for name, v in sig.items()}
    total = sum(b["contributed"] for b in breakdown.values())
    return round(total, 4), breakdown


# --------------------------------------------------------------------------
# THE READING BASIS (plan 6.2) — what `model` MEANS on Everything
# --------------------------------------------------------------------------
# MY RECOMMENDATION, HIS TO OVERTURN. The plan hands section 6.2 to me and
# says so; this is the recommendation built, not a ruling of his, and the
# alternative he may prefer is in the plan beside it: no score at all on
# Everything, only the three facts stated plainly.
#
# WHY THE WORDS STOP BEING THE MEASURE. On his own 48-chapter run nearly
# every fact was RIGHT and the lexical score was measuring retrieval instead
# of truth: a claim that rewords its source scored as though it had no source
# at all, and `Utarou suffered extreme depression for approximately one year`
# against `Utarou was extremely depressed, and this persisted for the next
# year` is the case. Everything is the profile that pays for a reading of
# every claim (`citation_check: full`), so on that profile the reading is the
# better evidence and the vocabulary overlap is only how the shortlist was
# chosen.
#
# FOUR INPUTS, the plan's four, in the plan's order of weight. They total
# CEILING, like every other basis here: 0.90 is the machine ceiling and 1.0
# stays his.
READ_WEIGHTS = {
    "read":           0.50,   # how sure the model was when it read the source
    "agreement":      0.20,   # a second independent source saying the same
    "uncontradicted": 0.15,   # does it fight something already canon
    "voice":          0.05,   # is its only source one character's word
}

# WHAT HEARSAY SCORES on the voice signal. A claim whose only source is a
# character SPEAKING about somebody else is a weaker thing than the same
# claim narrated, and 6.1 finally gave the record somewhere to say so. The
# penalty is deliberately small — a character is usually right about their
# own world, and this is a hedge, not a doubt.
HEARSAY = 0.0


def _hearsay(row) -> float:
    """The `voice` signal: 1.0 unless this claim rests on somebody's word.

    A NARRATED CLAIM TAKES NO PENALTY, and neither does a character speaking
    ABOUT THEMSELF — "I was born in Dryholm" from Henrek is the best evidence
    about Henrek there is. What takes the penalty is Henrek asserting
    something about May, which is exactly the shape a wiki should hedge.
    """
    keys = row.keys()
    if "voice" not in keys or "speaker_id" not in keys:
        return 1.0
    if (row["voice"] or "narrator") == "narrator":
        return 1.0
    speaker = row["speaker_id"]
    if not speaker:
        # Speech with nobody named. `chapter_voices` leaves the speaker out
        # rather than guessing, and an ABSENT speaker is not evidence that it
        # is hearsay — the same distinction an unavailable check has to make.
        return 1.0
    subject = row["entity_id"] if "entity_id" in keys else None
    return 1.0 if subject and speaker == subject else HEARSAY


def reading_covers(kind: str) -> bool:
    """Does any pass actually READ this kind's citations?

    The reading basis (6.2) is a measurement of what `judge_citation` said,
    and that check reads FACT claims and nothing else — so for every other
    kind the basis is starved by construction, not by evidence. Run 2
    (2026-09-06) proved it live: 91% of its event citations were `lexical`,
    events averaged 0.21 under the model regime against facts' 0.57, and 0
    of its 1,136 events and relationships could ever clear a 0.50 bar. A
    kind this returns False for scores on the python basis whatever the
    profile's regime says, because an unavailable check is an absent check.
    The day a pass reads another kind's citations, it joins the tuple.
    """
    return kind in ("fact",)


def read_signals(con: sqlite3.Connection, kind: str, target_id: int) -> dict:
    """The four reading signals, normalised 0-1. Free: every input is stored.

    Being free is what makes this a REGIME rather than an extra call — the
    certainty was recorded when `judge_citation` answered, the sources are the
    citation rows, the contradiction is a flag, and the voice is 6.1's column.
    Nothing here asks a model anything, so `rescore` can reproduce it.
    """
    row = con.execute(f"SELECT * FROM {TABLE[kind]} WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return {}
    cites = con.execute(
        "SELECT * FROM citations WHERE target_kind=? AND target_id=?",
        (kind, target_id)).fetchall()
    live = [c for c in cites if c["anchor_state"] != "broken"]

    # READ: the best certainty any reading of this claim reported. Only a
    # citation something READ counts — a lexical or rarity pick chose what the
    # model would read and is not itself a reading, which is the whole point
    # of the regime. A reading with no certainty recorded is taken at full,
    # because absent is not the same answer as zero.
    read = 0.0
    for c in live:
        if c["cited_by"] != "model":
            continue
        try:
            sure = c["certainty"]
        except (KeyError, IndexError):
            sure = None
        read = max(read, 1.0 if sure is None
                   else max(0.0, min(1.0, float(sure))))

    sources = len({c["sentence_id"] for c in live})
    contradicted = con.execute(
        "SELECT COUNT(*) c FROM flags WHERE kind IN ('contradiction',"
        "'continuity') AND "
        "status='open' AND detail LIKE ?", (f"%{kind}:{target_id}%",)
    ).fetchone()["c"]
    return {
        "read": read,
        "agreement": min(1.0, max(0, sources - 1) / SUPPORT_STEP),
        "uncontradicted": 0.0 if contradicted else 1.0,
        "voice": _hearsay(row),
    }


def read_score(con: sqlite3.Connection, kind: str,
               target_id: int) -> tuple[float, dict]:
    """`(value, breakdown)` on the reading basis, the same shape `score`
    returns — so the drawer, the queue card and the Lab render it without
    knowing which basis made the number."""
    sig = read_signals(con, kind, target_id)
    if not sig:
        return 0.0, {}
    breakdown = {name: {"value": round(v, 3), "weight": READ_WEIGHTS[name],
                        "contributed": round(v * READ_WEIGHTS[name], 4)}
                 for name, v in sig.items()}
    return round(sum(b["contributed"] for b in breakdown.values()), 4), breakdown


def current(con: sqlite3.Connection, kind: str,
            target_id: int) -> tuple[float, dict]:
    """`(value, breakdown)` on the basis THIS ROW WAS MADE UNDER.

    Everything that recomputes a score outside `apply` must come through
    here. The sweep decides promotion from a recomputed number, the queue
    block and the card stream show one, and the drawer explains one — and if
    any of them recomputes on the lexical basis a row that was scored by
    reading, the number he is shown is not the number the row carries and
    the sweep promotes against a measurement nobody made. Two measurements
    wearing one name is the fault this whole regime column exists to prevent.

    A row that was SELF-scored keeps its stored number: nothing local can
    reproduce a model's own opinion, so recomputing it would silently swap it
    for a different measurement.
    """
    row = con.execute(
        f"SELECT confidence, confidence_regime AS reg, model_self_report AS "
        f"sr FROM {TABLE[kind]} WHERE id=?", (target_id,)).fetchone()
    if row is None:
        return 0.0, {}
    if row["reg"] == "model":
        if row["sr"] is not None:
            return float(row["confidence"] or 0.0), {}
        # A row stamped `model` before `reading_covers` existed (run 2's
        # 990 events) is read on the basis that can actually measure it.
        if reading_covers(kind):
            return read_score(con, kind, target_id)
    return score(con, kind, target_id)


# --------------------------------------------------------------------------
# Writing it down
# --------------------------------------------------------------------------
def apply(con: sqlite3.Connection, kind: str, target_id: int,
          regime: str = "python", self_report: float | None = None,
          model_score: float | None = None) -> float | None:
    """Compute and store. Returns the value written.

    AUTHOR ROWS SCORE 1.0, his ruling. He is the authority, so his own facts
    sort to the top rather than to the bottom of a queue ordered worst-first.
    `origin='author'` is what tells them apart from a machine row that earned
    the same number - the score alone cannot, and that is the accepted cost.
    """
    row = con.execute(f"SELECT origin FROM {TABLE[kind]} WHERE id=?",
                      (target_id,)).fetchone()
    if row is None:
        return None

    if row["origin"] == "author":
        value = 1.0
    elif regime == "model" and model_score is not None:
        # Freeform: the model scores its own work. Nothing mechanical overrides
        # it, which is the whole meaning of Freeform - and the reason the
        # guarantee is thinner there.
        value = max(0.0, min(1.0, model_score))
    elif regime == "model" and reading_covers(kind):
        # AND WHERE NOBODY ASKED FOR A SELF-SCORE, THE READING IS THE SCORE.
        # This branch used to store a flat 0.0 — `intake` calls `apply` with
        # the regime and no `model_score`, because nothing in the extraction
        # ask requests one, so every row a freeform tier produced was scored
        # zero and looked like a fabrication. It was latent rather than live
        # only because `extract` floors at tier strict, so no fact had ever
        # reached it.
        value, _ = read_score(con, kind, target_id)
    else:
        # A KIND NO PASS READS SCORES ON THE PYTHON BASIS, whatever the
        # regime says (2026-09-06, run 2). The citation check reads FACT
        # claims and nothing else, so on the reading basis an event or a
        # relationship is starved by construction: 91% of the run's event
        # citations were `lexical`, events averaged 0.21 against facts'
        # 0.57, and 0 of 1,136 could ever clear Everything's 0.50 bar — a
        # measurement nobody makes deciding what reaches him. An unavailable
        # check is an absent check; the stamp below says what actually
        # measured the row.
        if regime == "model":
            regime = "python"
        value, _ = score(con, kind, target_id)

    con.execute(
        f"UPDATE {TABLE[kind]} SET confidence=?, confidence_regime=?, "
        "confidence_at=?, model_self_report=? WHERE id=?",
        # THE SELF-REPORT IS ALSO WHAT TELLS THE TWO `model` ROWS APART. One
        # was scored by the model saying a number, the other by reading back
        # what it said when it cited — the first cannot be reproduced without
        # a call and the second is free, so `rescore` needs to know which it
        # is holding, and the column already says it.
        (value, regime, db_next.now(),
         model_score if regime == "model" else
         (self_report if regime == "python+selfreport" else None), target_id))
    con.commit()
    return value


def rescore(con: sqlite3.Connection, kinds: tuple = tuple(TABLE)) -> int:
    """Recompute every PYTHON-derived score. Free, because every input is
    already stored - which is exactly why the regime is recorded per row.

    A SELF-SCORED row is skipped: reproducing it would need a call, and
    silently replacing it with a mechanical number would make two different
    measurements wear the same name. A row on the READING basis (6.2) is
    recomputed like any other, because every one of its four inputs is stored
    — and it must be, or a citation that drifted or a contradiction raised
    afterwards would never reach the number. `model_self_report` is what
    separates them.
    """
    n = 0
    for kind in kinds:
        rows = con.execute(
            f"SELECT id, confidence_regime AS reg FROM {TABLE[kind]} WHERE "
            "origin='ai' AND (confidence_regime IS NULL OR "
            "confidence_regime != 'model' OR model_self_report IS NULL)"
        ).fetchall()
        for r in rows:
            use_read = r["reg"] == "model" and reading_covers(kind)
            value, _ = (read_score(con, kind, r["id"]) if use_read
                        else score(con, kind, r["id"]))
            # A `model` stamp on a kind the reading cannot measure is
            # corrected as it is rescored, so the row says what actually
            # measured it — two measurements must not wear one name.
            if r["reg"] == "model" and not use_read:
                con.execute(f"UPDATE {TABLE[kind]} SET confidence=?, "
                            "confidence_regime='python', confidence_at=? "
                            "WHERE id=?", (value, db_next.now(), r["id"]))
            else:
                con.execute(f"UPDATE {TABLE[kind]} SET confidence=?, "
                            "confidence_at=? WHERE id=?",
                            (value, db_next.now(), r["id"]))
            n += 1
    con.commit()
    return n


# --------------------------------------------------------------------------
# Entities and aliases: derived, not measured
# --------------------------------------------------------------------------
# AN ENTITY WITH NO FACTS FALLS BACK TO HOW OFTEN THE BOOK NAMES IT - his
# ruling, 2026-08-30, replacing "it scores nothing". That was right while
# nothing queued entities; once everything queues, `unscored` has no band and
# drops out of the system entirely. And the two cases genuinely differ:
#
#   Starton         0 facts,  1 mention    noise the model coined
#   Blessed Beings  0 facts,  3 mentions
#   King            0 facts, 20 mentions   a GAP in extraction, not junk
#
# CAPPED BELOW "probably real", because an entity nothing has been said about
# is unproven however often it is named - the most a mention count can earn is
# a coin toss. Log, not linear: mention counts are heavy-tailed, and the
# difference between one and three matters far more than 30 against 40.
# DERIVED FROM THE BANDS, not typed: the ceiling is the top of "a coin toss",
# a hair under the "probably real" floor, so no factless entity can ever read
# as probably real however often the book names it. Moving a band cut moves
# this with it rather than leaving a stale constant behind.
MENTION_CAP = round(dict((k, f) for _n, k, f in BANDS)["probably"] - 0.01, 4)
MENTION_FULL = 12


def entity_score(con: sqlite3.Connection, entity_id: int) -> float | None:
    """His ruling: an entity is as confident as its MEDIAN fact.

    Median rather than mean on purpose - one fabricated fact should not drag a
    well-attested character down, and one perfect fact should not rescue a page
    built of guesses. With no facts at all it falls back to mentions, above.
    """
    vals = [r["confidence"] for r in con.execute(
        "SELECT confidence FROM facts WHERE entity_id=? AND confidence IS NOT "
        "NULL AND status!='obsolete'", (entity_id,)).fetchall()]
    if vals:
        return round(statistics.median(vals), 4)
    said = con.execute(
        "SELECT COALESCE(SUM(count), 0) n FROM mentions WHERE entity_id=?",
        (entity_id,)).fetchone()["n"]
    if not said:
        return 0.0          # named nothing, said nothing: complete trash
    return round(MENTION_CAP * min(
        1.0, math.log(1 + said) / math.log(1 + MENTION_FULL)), 4)


def _pattern(term: str) -> re.Pattern | None:
    """Same discipline `mentions._alias_pattern` uses, so the two agree: a
    single-word alias matches case-sensitively ('Hope' must not match 'hope'),
    a multi-word one does not."""
    term = (term or "").strip()
    if len(term) < 2:
        return None
    body = re.escape(term)
    if " " in term:
        body = f"(?i:{body})"
    return re.compile(rf"\b{body}\b")


def alias_score(con: sqlite3.Connection, alias_id: int) -> float | None:
    """His ruling: score an alias by how often it is USED, against the name.

    A name the book actually uses is a name the extractor got right. A form
    that appears twice in a hundred chapters is far more likely to be a model's
    guess - so rarity is the signal, and it points at exactly the alias worth
    a second look.

    Ratio against the canonical name, capped at 1.0: used as often as the name
    or more is as confident as this gets. A legitimate rare nickname will score
    low, which is correct - low means LOOK AT THIS, not WRONG.
    """
    row = con.execute(
        "SELECT a.alias, e.name, e.world_id FROM aliases a "
        "JOIN entities e ON a.entity_id=e.id WHERE a.id=?",
        (alias_id,)).fetchone()
    if row is None:
        return None
    pa, pn = _pattern(row["alias"]), _pattern(row["name"])
    if pa is None:
        return None

    text = "\n".join(r["text"] for r in con.execute(
        "SELECT c.text FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
        (row["world_id"],)).fetchall())
    if not text:
        return None

    hits = len(pa.findall(text))
    name_hits = len(pn.findall(text)) if pn else 0
    if hits == 0:
        return 0.0
    if name_hits == 0:
        return 1.0          # the book only ever uses this form
    return round(min(1.0, hits / name_hits), 4)


def refresh_derived(con: sqlite3.Connection, world_id: int) -> dict[str, int]:
    """Entity and alias scores, for a whole world. Both are derived from things
    already computed, so this is free and can run after any rescore."""
    out = {"entities": 0, "aliases": 0}
    for r in con.execute("SELECT id FROM entities WHERE world_id=?",
                         (world_id,)).fetchall():
        v = entity_score(con, r["id"])
        con.execute("UPDATE entities SET confidence=?, confidence_regime=?, "
                    "confidence_at=? WHERE id=?",
                    (v, "python", db_next.now(), r["id"]))
        out["entities"] += 1
    for r in con.execute(
            "SELECT a.id FROM aliases a JOIN entities e ON a.entity_id=e.id "
            "WHERE e.world_id=?", (world_id,)).fetchall():
        v = alias_score(con, r["id"])
        con.execute("UPDATE aliases SET confidence=?, confidence_regime=?, "
                    "confidence_at=? WHERE id=?",
                    (v, "python", db_next.now(), r["id"]))
        out["aliases"] += 1
    con.commit()
    return out
