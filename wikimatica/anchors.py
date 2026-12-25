"""Citations: writing them, verifying them, and keeping them pointing at the
right prose after the author edits a chapter.

The unit is a SENTENCE, numbered by Python before any call is made, so a
model's citation is a small integer - the easiest possible thing to get right,
and the only form that can be checked for free. Everything here operates on the
rebuilt schema (`db_next`); nothing in the running app calls it.

Three things live here:

  build       split a source into numbered sentences (offsets, never text)
  cite/verify record a citation, and check the sentence actually backs it
  reanchor    survive an edit - re-point what can be re-pointed, and be honest
              about what cannot
"""
import math
import sqlite3
import threading

from . import db_next, nlp

# How much of a claim's content must appear in the sentence it cites before we
# call that "anchored". Lexical, not semantic: it catches an invented citation,
# it does NOT catch a claim that inverts its source ("fears swords" versus
# "owns a sword" share every content word). Semantic support is a paid check.
#
# One of the numbers the tuning pass sets from real Lab runs. 0.5 is a starting
# point, not a measured value, and it is labelled as such.
ANCHOR_OVERLAP = 0.5

# How much of a sentence must survive an edit before it is still the same
# sentence. Above this the citation DRIFTS - the evidence changed but still
# says roughly this, so the row keeps its ruling and its confidence goes stale.
# Below it the citation BREAKS. Also a placeholder for phase 11.
DRIFT_MATCH = 0.75


# One tokeniser, shared with sketching, so the two can never
# disagree about what counts as a word.
_content_words = nlp.content_words


# --------------------------------------------------------------------------
# Building
# --------------------------------------------------------------------------
def source_text(con: sqlite3.Connection, source_kind: str, source_id: int) -> str:
    col = "text" if source_kind == "chapter" else "body"
    table = "chapters" if source_kind == "chapter" else "notes"
    row = con.execute(f"SELECT {col} AS t FROM {table} WHERE id=?",
                      (source_id,)).fetchone()
    return (row["t"] if row else "") or ""


def build(con: sqlite3.Connection, source_kind: str, source_id: int) -> int:
    """Number a source's sentences. Returns how many.

    Fresh sources only - use `reanchor` for one that already has citations,
    because this assumes nothing points at the old numbering yet.
    """
    text = source_text(con, source_kind, source_id)
    spans = nlp.split(text)
    con.execute("DELETE FROM sentences WHERE source_kind=? AND source_id=?",
                (source_kind, source_id))
    con.executemany(
        "INSERT INTO sentences (source_kind, source_id, idx, start_char, "
        "end_char, hash, sketch) VALUES (?,?,?,?,?,?,?)",
        [(source_kind, source_id, i, s, e, nlp.sentence_hash(text[s:e]),
          nlp.sketch(text[s:e]))
         for i, (s, e) in enumerate(spans, start=1)])
    table = "chapters" if source_kind == "chapter" else "notes"
    con.execute(f"UPDATE {table} SET splitter_version=?, sentences_built_at=? "
                "WHERE id=?",
                (db_next.SPLITTER_VERSION, db_next.now(), source_id))
    con.commit()
    _forget_rarity(con, source_kind, source_id)
    return len(spans)


def text_of(con: sqlite3.Connection, sentence_id: int) -> str:
    """The prose a sentence id points at, read back out of the source."""
    row = con.execute("SELECT * FROM sentences WHERE id=?",
                      (sentence_id,)).fetchone()
    if not row:
        return ""
    return source_text(con, row["source_kind"],
                       row["source_id"])[row["start_char"]:row["end_char"]]


# --------------------------------------------------------------------------
# Citing and verifying
# --------------------------------------------------------------------------
def verify(con: sqlite3.Connection, sentence_id: int, claim: str) -> bool:
    """Does that sentence exist, and does it share content with the claim?

    EXISTENCE and ANCHORING are what this buys, and both are exact and free.
    Whether the sentence genuinely SUPPORTS the claim is semantic and costs a
    call - which is why the plan says so rather than pretending otherwise.
    """
    sent = text_of(con, sentence_id)
    if not sent:
        return False
    want = _content_words(claim)
    if not want:
        return False
    return len(want & _content_words(sent)) / len(want) >= ANCHOR_OVERLAP


# The four kinds a citation can point at, and the table each lives in.
CITED = {"fact": "facts", "event": "events",
         "relationship": "relationships", "thread": "threads"}


def forget(con: sqlite3.Connection, target_kind: str, target_id: int) -> int:
    """Drop a row's citations. Call this wherever a cited row is deleted."""
    cur = con.execute("DELETE FROM citations WHERE target_kind=? AND target_id=?",
                      (target_kind, target_id))
    return cur.rowcount or 0


def purge_orphans(con: sqlite3.Connection) -> int:
    """Citations pointing at rows that no longer exist.

    NOT TIDINESS - a correctness bug. `citations` is polymorphic, so no
    foreign key can cascade, and a deleted fact leaves its evidence behind.
    SQLite then hands the next fact the id that was just freed, and that fact
    silently INHERITS the dead one's citations: a claim carrying evidence for
    something else entirely, marked `ok`, counted by confidence, shown to the
    author as its source. Wiping a world between test runs is enough to do it,
    and 101 of 126 citations in the working record were already orphaned when
    this was found.

    Cheap and mechanical, so it runs at startup rather than waiting for
    someone to press Tidy up.
    """
    n = 0
    for kind, table in CITED.items():
        cur = con.execute(
            f"DELETE FROM citations WHERE target_kind=? AND target_id NOT IN "
            f"(SELECT id FROM {table})", (kind,))
        n += cur.rowcount or 0
    # ALWAYS COMMIT, not only when something was deleted. Python's sqlite3
    # opens a write transaction on the first DELETE whether or not it matches a
    # row, and committing only `if n` left that transaction open on a clean
    # database - holding a RESERVED lock that the run's OTHER connection then
    # waited out and died on: "database is locked", on the very next write.
    # Both connections address one file now, so an uncommitted read-nothing is
    # indistinguishable from a write in progress.
    con.commit()
    return n


def relocate(con: sqlite3.Connection, sentence_id: int,
             claim: str) -> tuple[int | None, float]:
    """The sentence in the SAME source that best backs this claim.

    `(sentence_id, overlap)`, or `(None, 0.0)` if nothing clears the bar.

    SMALL MODELS ARE APPROXIMATE WITH SENTENCE NUMBERS. On one real chapter
    they cited [9] for a claim stated in [8], [15] for one stated in [17], and
    [51] for one stated in [55]. Not a constant offset, so it cannot be
    corrected arithmetically - it has to be looked up. The CLAIM was right
    every time; only the pointer slipped, and refusing the claim for the
    pointer's sake threw away good work.

    Ties break toward the sentence the model named, because a model that is
    nearly right about the location is better evidence than one that is not.
    """
    row = con.execute(
        "SELECT source_kind, source_id, idx FROM sentences WHERE id=?",
        (sentence_id,)).fetchone()
    want = _content_words(claim)
    if not row or not want:
        return None, 0.0
    best, best_score, best_gap = None, 0.0, None
    for s in con.execute(
            "SELECT id, idx, start_char, end_char FROM sentences WHERE "
            "source_kind=? AND source_id=? AND idx > 0",
            (row["source_kind"], row["source_id"])).fetchall():
        score = len(want & _content_words(text_of(con, s["id"]))) / len(want)
        gap = abs(s["idx"] - row["idx"])
        if score > best_score or (score == best_score and best_gap is not None
                                  and gap < best_gap):
            best, best_score, best_gap = s["id"], score, gap
    return (best, best_score) if best_score >= ANCHOR_OVERLAP else (None, 0.0)


def confirmed(con: sqlite3.Connection, target_kind: str,
              target_id: int) -> bool:
    """Did something READ a sentence and say it states this claim?

    A citation the citation-check pass chose is evidence of a different kind
    from one the lexical test happened to agree with - and better, because the
    lexical test is a proxy. Rerunning that proxy over a model-confirmed
    citation scored it as unanchored and buried correctly-cited facts in the
    queue at 0.10.

    A `rarity` citation is deliberately NOT confirmation: it is a plausible
    guess offered for a person to check, and it must not score like evidence.
    """
    row = con.execute(
        "SELECT 1 FROM citations WHERE target_kind=? AND target_id=? "
        "AND cited_by='model' AND anchor_state != 'broken' LIMIT 1",
        (target_kind, target_id)).fetchone()
    return bool(row)


def backs(con: sqlite3.Connection, sentence_ids, claim: str) -> bool:
    """Do these sentences, TAKEN TOGETHER, back the claim?

    EVIDENCE IS CUMULATIVE - his ruling, 2026-08-30. `verify` asks the
    question one sentence at a time, which is right for a claim drawn from one
    sentence and wrong for a composite drawn from two. A fact citing [8] and
    [79] where each states half of it IS backed by the manuscript, and scoring
    it as unanchored said the opposite.

    A sentence only counts if it CONTRIBUTES at least two content words the
    others do not. Without that, enough loosely-related citations would union
    their way over the bar by coincidence, which is the failure this whole
    check exists to prevent.
    """
    want = _content_words(claim)
    if not want:
        return False
    got: set = set()
    for sid in sentence_ids:
        add = (want & _content_words(text_of(con, sid))) - got
        if len(add) >= 2 or (not got and add):
            got |= add
    return bool(want) and len(got) / len(want) >= ANCHOR_OVERLAP


_RARITY_CACHE: dict = {}
_RARITY_LOCK = threading.Lock()


def _rarity_key(con: sqlite3.Connection, source_kind: str,
                source_id: int) -> tuple:
    """Key on the database FILE, not the connection.

    The pool (plan 5.2) gives every citation-read worker its own short-lived
    connection, so an `id(con)` key could never hit there — every pooled read
    recomputed the source's weights and its dead entry churned the eviction.
    The file is what the weights are ABOUT. A connection with no file
    (:memory:) stays keyed to itself, because each one IS its own database.
    """
    try:
        row = con.execute("PRAGMA database_list").fetchone()
        db_file = (row[2] if row else "") or f"mem:{id(con)}"
    except sqlite3.Error:
        db_file = f"con:{id(con)}"
    return (db_file, source_kind, source_id)


def _forget_rarity(con: sqlite3.Connection, source_kind: str,
                   source_id: int) -> None:
    """Drop a source's cached weights — its sentences just changed. Called by
    the two writers of `sentences` (`build`, `reanchor`), which is what lets
    the entries outlive a connection safely."""
    with _RARITY_LOCK:
        _RARITY_CACHE.pop(_rarity_key(con, source_kind, source_id), None)


# What a citation can point at. Same four kinds `CITED` covers plus the shape
# each one states its claim in, so one query can describe any of them.
_BACKS = {"fact": ("facts", "statement"), "event": ("events", "description"),
          "relationship": ("relationships", "note"),
          "thread": ("threads", "description")}


def sourced(con: sqlite3.Connection, chapter_id: int) -> list[dict]:
    """Every sentence in this chapter that something cites, and what it backs.

    HIS ASK, 2026-08-30: *"chapter view should show every sentence that's
    cited and every fact it leads to."* This is the other half of the loop -
    an article's appendix sends you to the chapter, and the chapter shows you
    which of its sentences did the work and what came out of each.

    Ordered by position in the chapter, so it reads down the text rather than
    down the record.
    """
    from . import confidence
    rows = con.execute(
        "SELECT DISTINCT c.sentence_id, s.idx FROM citations c "
        "JOIN sentences s ON s.id = c.sentence_id "
        "WHERE c.source_kind='chapter' AND c.source_id=? "
        "ORDER BY s.idx", (chapter_id,)).fetchall()
    out = []
    for r in rows:
        backs = []
        for kind, (table, claim) in _BACKS.items():
            for b in con.execute(
                    f"SELECT t.id, t.{claim} AS claim, t.confidence, t.status "
                    f"FROM citations c JOIN {table} t ON t.id = c.target_id "
                    "WHERE c.target_kind=? AND c.sentence_id=? "
                    "AND t.status != 'obsolete'",
                    (kind, r["sentence_id"])).fetchall():
                backs.append({
                    "kind": kind, "id": b["id"], "claim": b["claim"],
                    "status": b["status"], "confidence": b["confidence"],
                    "band": confidence.band(b["confidence"]),
                    "band_key": confidence.band_key(b["confidence"])})
        if not backs:
            continue          # an orphaned citation names nothing; skip it
        out.append({"sentence_id": r["sentence_id"], "idx": r["idx"],
                    "text": text_of(con, r["sentence_id"]), "backs": backs})
    return out


def rarity(con: sqlite3.Connection, source_kind: str, source_id: int) -> dict:
    """`{word: weight}` - how much sharing a word tells you, in this source.

    HIS RULING: match on the UNCOMMON words. A claim and a sentence sharing
    "utarou" tells you almost nothing in a chapter where he is on every page;
    sharing "astrolabe" very nearly settles it. Plain overlap counts both the
    same, which is why it needed half a claim's words to be confident and gave
    up whenever a claim was distilled rather than copied.

    Inverse document frequency over the source's own sentences, so "rare" is
    rare IN THIS CHAPTER rather than in English.
    """
    key = _rarity_key(con, source_kind, source_id)
    with _RARITY_LOCK:
        cached = _RARITY_CACHE.get(key)
    if cached is not None:
        return cached
    rows = con.execute(
        "SELECT id FROM sentences WHERE source_kind=? AND source_id=? "
        "AND idx > 0", (source_kind, source_id)).fetchall()
    total = len(rows) or 1
    seen: dict = {}
    for r in rows:
        for w in _content_words(text_of(con, r["id"])):
            seen[w] = seen.get(w, 0) + 1
    weights = {w: math.log(1 + total / n) for w, n in seen.items()}
    # The compute stays outside the lock: two workers racing the same source
    # both derive the same dict, and the second write is a no-op in substance.
    with _RARITY_LOCK:
        _RARITY_CACHE[key] = weights
        while len(_RARITY_CACHE) > 24:       # one manuscript, not all of them
            _RARITY_CACHE.pop(next(iter(_RARITY_CACHE)))
    return weights


def rank(con: sqlite3.Connection, source_kind: str, source_id: int,
         claim: str, k: int = 5) -> list[tuple[int, int, float]]:
    """`[(sentence_id, idx, score)]`, best first, scored by SHARED RARITY.

    The score is the share of the claim's own rarity weight that a sentence
    accounts for - so a long claim is not penalised for its length, and a
    sentence is rewarded for the words that actually distinguish it.
    """
    want = _content_words(claim)
    if not want:
        return []
    w = rarity(con, source_kind, source_id)
    # A word this source has never seen carries the weight of a word seen once.
    lone = max(w.values(), default=1.0)
    mass = sum(w.get(x, lone) for x in want) or 1.0
    out = []
    for s in con.execute(
            "SELECT id, idx FROM sentences WHERE source_kind=? AND source_id=? "
            "AND idx > 0", (source_kind, source_id)).fetchall():
        shared = want & _content_words(text_of(con, s["id"]))
        if not shared:
            continue
        out.append((s["id"], s["idx"],
                    sum(w.get(x, lone) for x in shared) / mass))
    out.sort(key=lambda r: (-r[2], r[1]))
    return out[:k]


def overlap(con: sqlite3.Connection, sentence_id: int, claim: str) -> float:
    """How much of a claim's DISTINGUISHING weight one sentence accounts for.

    `verify` asks a yes/no question with a hard bar, which is right for a fact
    that says it was read in the text. A summary is not a quotation - an event
    description compresses a paragraph and keeps almost none of its words - so
    the same test scored 54 of his 72 events as unsupported while every one of
    them cited a live sentence in the right chapter.

    This is the graded version, on the same rarity weighting `rank` uses: the
    share of the claim's uncommon-word mass that this sentence covers. It is
    evidence about degree, not a verdict, and it is only ever a component.
    """
    want = _content_words(claim)
    if not want:
        return 0.0
    src_row = con.execute(
        "SELECT source_kind, source_id FROM sentences WHERE id=?",
        (sentence_id,)).fetchone()
    if src_row is None:
        return 0.0
    w = rarity(con, src_row["source_kind"], src_row["source_id"])
    lone = max(w.values(), default=1.0)
    mass = sum(w.get(x, lone) for x in want) or 1.0
    shared = want & _content_words(text_of(con, sentence_id))
    return min(1.0, sum(w.get(x, lone) for x in shared) / mass)


def neighbours(con: sqlite3.Connection, source_kind: str, source_id: int,
               idx: int, k: int = 5) -> list[tuple[int, int, float]]:
    """The `k` sentences nearest position `idx`, scored 0.0.

    THE ANSWER TO A SHORTLIST THAT CAME BACK EMPTY. `rank` skips any sentence
    sharing no content word with the claim, which is correct for ranking and
    wrong as a gate: a claim distilled from a scene - "Utarou is afraid of the
    forest", off two paragraphs of shaking hands - shares nothing with any one
    sentence, so ranking finds NOTHING and the model is never asked. That is
    the exact case the citation check was built for, refused before it reached
    the call.

    Proximity is the only signal left when vocabulary has run out, and it is a
    real one: a model that names a sentence is usually within a few of the
    right one (`relocate`'s docstring measured the drift). Every score is 0.0
    because these are NOT ranked - they are a neighbourhood, offered so the
    model can read and say none of them if none of them is it.
    """
    rows = con.execute(
        "SELECT id, idx FROM sentences WHERE source_kind=? AND source_id=? "
        "AND idx > 0", (source_kind, source_id)).fetchall()
    rows.sort(key=lambda r: (abs(r["idx"] - idx), r["idx"]))
    return [(r["id"], r["idx"], 0.0) for r in rows[:k]]


def shortlist(con: sqlite3.Connection, source_kind: str, source_id: int,
              claim: str, k: int = 5, near: int | None = None
              ) -> list[tuple[int, int, float]]:
    """The `k` sentences that best match a claim, by SHARED RARITY.

    `[(sentence_id, idx, score)]`, best first. NOT a verdict - a shortlist.
    Ranked by `rank`, so the candidates offered are the ones that share the
    words which actually distinguish this claim from the rest of the chapter.

    `near` IS THE REACH, and it is what stops a lexical test deciding that the
    model does not get to answer. Given a sentence position to work out from,
    a short list is topped up with its neighbours and an EMPTY one becomes a
    neighbourhood - so the claims whose wording matches nothing, which are the
    ones most in need of a reading, are the ones that now get one. Without it
    they returned `[]` and `judge_citation` answered 0 having asked nobody.
    """
    picks = rank(con, source_kind, source_id, claim, k=k)
    if near is None or len(picks) >= k:
        return picks
    have = {sid for sid, _i, _s in picks}
    for row in neighbours(con, source_kind, source_id, near, k=k):
        if len(picks) >= k:
            break
        if row[0] not in have:
            picks.append(row)
    return picks


def cover(con: sqlite3.Connection, sentence_id: int, claim: str,
          limit: int = 2) -> list[int]:
    """Sentences that TOGETHER back this claim, when no one of them does.

    `[]` unless the set clears the bar and genuinely needs more than one.

    A COMPOSITE is a fact that should have been two facts. "Utarou is a
    30-year-old salaryman from Japan who has been reincarnated into a fantasy
    world" fuses sentence 8 and sentence 79 of one chapter: 0.40 from the best
    single sentence, 0.80 from the pair. Any single citation for it is half
    right, which is worse than none - the author reads the one sentence, sees
    it does not say what the claim says, and cannot tell whether the model
    hallucinated or merely over-packed.

    So both are attached. The claim still fails `verify` sentence by sentence,
    so `confidence` scores it low and it waits in the queue - where showing
    BOTH sentences is what makes "this is two facts, split it" obvious.

    Deliberately NOT a looser gate: this only fires when each sentence
    contributes real coverage. A reworded claim that matches nothing stays
    unbacked, which was measured - greedy three-sentence coverage for four
    genuinely reworded claims was 0.15 to 0.30.
    """
    row = con.execute(
        "SELECT source_kind, source_id FROM sentences WHERE id=?",
        (sentence_id,)).fetchone()
    want = _content_words(claim)
    if not row or not want:
        return []
    pool = {s["id"]: _content_words(text_of(con, s["id"]))
            for s in con.execute(
                "SELECT id FROM sentences WHERE source_kind=? AND source_id=? "
                "AND idx > 0", (row["source_kind"], row["source_id"]))}
    got: set = set()
    chosen: list[int] = []
    for _ in range(max(1, limit)):
        best = max(pool, key=lambda i: len((want & pool[i]) - got))
        gain = len((want & pool[best]) - got)
        # A sentence must pull its weight: a token or two of incidental
        # overlap is not evidence, it is coincidence.
        if gain < 2:
            break
        got |= want & pool[best]
        chosen.append(best)
        if len(got) / len(want) >= ANCHOR_OVERLAP:
            break
    if len(chosen) < 2 or len(got) / len(want) < ANCHOR_OVERLAP:
        return []
    return chosen


ROLES = ("source", "payoff", "contradiction")


def cite(con: sqlite3.Connection, target_kind: str, target_id: int,
         sentence_id: int, primary: bool = False,
         cited_by: str = "lexical", certainty: float | None = None,
         role: str = "source") -> bool:
    """Attach a source to a row. True if this was new, False if already known.

    The UNIQUE on (target_kind, target_id, sentence_id) does the real work: a
    model rewording the same fact out of the same sentence collides here and
    becomes nothing rather than a second row. This function makes that
    collision a normal outcome rather than an exception to handle.

    `certainty` IS ONLY EVER THE MODEL'S OWN, so it is dropped for any other
    kind of citation rather than being carried in beside a label that would
    make it meaningless. A number on a `lexical` row would read as "the words
    agree, 60% worth" - and the lexical test does not answer that question.

    `role` SAYS WHAT THE SENTENCE PROVES (plan 8, and 12.2 designed it). The
    column has existed since P1 with a CHECK naming three values and NOTHING
    HAS EVER WRITTEN ANYTHING BUT THE DEFAULT - a thread's payoff sentence,
    the one line the whole payoff pass exists to find, was being filed
    indistinguishably from the sentences the thread was drawn FROM. So the
    card could not show the plant and the payoff side by side, because
    nothing on the row said which was which.
    """
    row = con.execute("SELECT source_kind, source_id FROM sentences WHERE id=?",
                      (sentence_id,)).fetchone()
    if not row:
        return False
    how = (cited_by if cited_by in ("lexical", "model", "rarity", "unverified")
           else "lexical")
    sure = None
    if how == "model" and certainty is not None:
        try:
            sure = max(0.0, min(1.0, float(certainty)))
        except (TypeError, ValueError):
            sure = None
    try:
        con.execute(
            "INSERT INTO citations (target_kind, target_id, sentence_id, "
            "source_kind, source_id, is_primary, cited_by, certainty, role, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (target_kind, target_id, sentence_id, row["source_kind"],
             row["source_id"], int(primary), how, sure,
             role if role in ROLES else "source", db_next.now()))
        con.commit()
        return True
    except sqlite3.IntegrityError:
        return False


def support(con: sqlite3.Connection, target_kind: str,
            target_id: int) -> dict[str, int]:
    """Distinct sources, BROKEN OUT BY KIND and never flattened.

    "20 notes and 1 chapter is very strong" reads as exactly that, so the
    weighting stays the author's judgement rather than a ratio chosen for them.
    Broken anchors do not count toward support.
    """
    rows = con.execute(
        "SELECT source_kind, COUNT(DISTINCT source_id) n FROM citations "
        "WHERE target_kind=? AND target_id=? AND anchor_state!='broken' "
        "GROUP BY source_kind", (target_kind, target_id)).fetchall()
    out = {r["source_kind"]: r["n"] for r in rows}
    out["total"] = sum(out.values())
    return out


# A CLAIM THE BOOK KEEPS COMING BACK TO (plan 6.3). Three chapters, and the
# unit is CHAPTERS rather than sentences on purpose: three sentences of one
# paragraph are one telling, and three chapters are the book returning to the
# same ground at three different points. That is a different kind of evidence
# from three citations, which is why `support` alone does not say it.
STABLE_CHAPTERS = 3


def stable(con: sqlite3.Connection, target_kind: str, target_id: int) -> bool:
    """Is this claim backed from `STABLE_CHAPTERS` or more chapters?

    Free, derived, and deliberately NOT a stored column: a citation added,
    moved or broken changes the answer, and a flag written at insert time
    would go stale the first time `reanchor` ran. The article writer prefers
    a stable fact, and a writer reading the page should be able to trust that
    the preference reflects the record as it stands now.
    """
    return support(con, target_kind, target_id).get("chapter", 0) \
        >= STABLE_CHAPTERS


def stable_ids(con: sqlite3.Connection, target_kind: str,
               ids) -> set:
    """Which of these are stable, in ONE query.

    The article writer asks about a hundred facts at once and `stable` is a
    query each — the same shape as the scene-digest loop that read as a hang.
    """
    ids = [int(i) for i in ids]
    if not ids:
        return set()
    marks = ",".join("?" * len(ids))
    return {r["target_id"] for r in con.execute(
        f"SELECT target_id FROM citations WHERE target_kind=? AND "
        f"target_id IN ({marks}) AND anchor_state!='broken' AND "
        "source_kind='chapter' GROUP BY target_id "
        "HAVING COUNT(DISTINCT source_id) >= ?",
        (target_kind, *ids, STABLE_CHAPTERS))}


# --------------------------------------------------------------------------
# Surviving an edit
# --------------------------------------------------------------------------
def reanchor(con: sqlite3.Connection, source_kind: str,
             source_id: int) -> dict[str, int]:
    """Re-point citations after the source text changed.

    Match old sentences to new by HASH first (a reformat, a moved paragraph),
    then by content overlap (a light rewrite). What matches is re-pointed and
    marked `rebased`; what does not is marked `broken`, and any row left with
    no surviving source falls back to `provisional` for a fresh ruling.

    A sentence that no longer exists KEEPS ITS ROW, so citations stay
    referential, and takes a NEGATIVE index - nothing can cite it any more, and
    the sign says why without needing a column.
    """
    text = source_text(con, source_kind, source_id)
    old = con.execute(
        "SELECT * FROM sentences WHERE source_kind=? AND source_id=? "
        "ORDER BY idx", (source_kind, source_id)).fetchall()
    spans = nlp.split(text)
    new = [(i, s, e, nlp.sentence_hash(text[s:e]), nlp.sketch(text[s:e]))
           for i, (s, e) in enumerate(spans, start=1)]

    by_hash: dict[str, list[tuple]] = {}
    for item in new:
        by_hash.setdefault(item[3], []).append(item)

    matched: dict[int, tuple] = {}      # old sentence id -> new tuple
    taken: set[int] = set()             # new idx already claimed

    for o in old:
        bucket = by_hash.get(o["hash"], [])
        hit = next((n for n in bucket if n[0] not in taken), None)
        if hit:
            matched[o["id"]] = hit
            taken.add(hit[0])

    # Second pass: a sentence that was EDITED rather than moved.
    #
    # Its original words are gone, but its SKETCH was kept - a bottom-k MinHash
    # of its content words - so how much of it survived is still computable.
    # At or above DRIFT_MATCH it is the same sentence, lightly changed; below,
    # it is a different sentence that happens to sit nearby. Best match wins,
    # and each new sentence can only be claimed once.
    drifted: set[int] = set()
    for o in old:
        if o["id"] in matched:
            continue
        best, best_score = None, 0.0
        for n in new:
            if n[0] in taken:
                continue
            score = nlp.similarity(o["sketch"] or "", n[4])
            if score > best_score:
                best, best_score = n, score
        if best is not None and best_score >= DRIFT_MATCH:
            matched[o["id"]] = best
            taken.add(best[0])
            drifted.add(o["id"])

    stats = {"rebased": 0, "drifted": 0, "broken": 0, "added": 0,
             "reverted": 0, "lapsed": 0, "stale": 0}

    # Clear the numbering space first: UNIQUE(source, idx) would otherwise
    # collide halfway through a renumber.
    con.execute("UPDATE sentences SET idx = -id WHERE source_kind=? AND "
                "source_id=?", (source_kind, source_id))

    for o in old:
        hit = matched.get(o["id"])
        if hit:
            i, s, e, h, sk = hit
            con.execute("UPDATE sentences SET idx=?, start_char=?, end_char=?, "
                        "hash=?, sketch=? WHERE id=?",
                        (i, s, e, h, sk, o["id"]))
            if o["id"] in drifted:
                con.execute("UPDATE citations SET anchor_state='drifted' "
                            "WHERE sentence_id=?", (o["id"],))
                stats["drifted"] += 1
            elif i != o["idx"]:
                con.execute("UPDATE citations SET anchor_state='rebased' "
                            "WHERE sentence_id=? AND anchor_state='ok'",
                            (o["id"],))
                stats["rebased"] += 1
        else:
            con.execute("UPDATE citations SET anchor_state='broken' "
                        "WHERE sentence_id=?", (o["id"],))
            stats["broken"] += 1

    for i, s, e, h, sk in new:
        if i not in taken:
            con.execute(
                "INSERT INTO sentences (source_kind, source_id, idx, "
                "start_char, end_char, hash, sketch) VALUES (?,?,?,?,?,?,?)",
                (source_kind, source_id, i, s, e, h, sk))
            stats["added"] += 1

    table = "chapters" if source_kind == "chapter" else "notes"
    con.execute(f"UPDATE {table} SET splitter_version=?, sentences_built_at=? "
                "WHERE id=?",
                (db_next.SPLITTER_VERSION, db_next.now(), source_id))

    stats["stale"] = _stale_confidence(con)
    stats["reverted"] = _revert_unsupported(con)
    stats["lapsed"] = _lapse_rejections(con)
    con.commit()
    _forget_rarity(con, source_kind, source_id)
    return stats


def _stale_confidence(con: sqlite3.Connection) -> int:
    """A drifted source does not cost a row its ruling - the evidence still
    says roughly this, and reverting here would punish the author for fixing a
    typo. It DOES cost the row its score: a source that changed underneath a
    fact is genuinely less certain than one that did not.

    So `confidence_at` is cleared, marking the score stale rather than
    inventing a penalty number. Phase 4 computes confidence for real and takes
    a drifted anchor as one of its inputs; until then this records the fact
    without guessing at its weight.
    """
    # A THREAD WHOSE ANSWER IS GONE IS OPEN AGAIN. Fable's question,
    # 2026-09-04, and the code's answer was no: dropping a paid-off thread to
    # `provisional` left `thread_state='paid_off'`, so the screen still said
    # the book had answered it and the citation proving that pointed at prose
    # the author had deleted. For a writer's tool a rewrite is the normal
    # case, and the honest response to "the line that answered this is gone"
    # is to ask the question again.
    n = con.execute(
        "UPDATE threads SET thread_state='open', resolved_chapter=NULL, "
        "answer=NULL WHERE thread_state='paid_off' AND id IN ("
        "  SELECT c.target_id FROM citations c WHERE c.target_kind='thread' "
        "  AND c.role='payoff' AND c.anchor_state='broken')").rowcount or 0
    for kind, table in (("fact", "facts"), ("event", "events"),
                        ("relationship", "relationships"), ("thread", "threads")):
        cur = con.execute(
            f"UPDATE {table} SET confidence_at=NULL WHERE confidence_at IS NOT "
            "NULL AND id IN (SELECT target_id FROM citations WHERE "
            "target_kind=? AND anchor_state='drifted')", (kind,))
        n += cur.rowcount or 0
    return n


def _revert_unsupported(con: sqlite3.Connection) -> int:
    """His ruling: a row whose evidence is gone goes back to `provisional`.

    Its ruling was made against text that no longer exists, so the ruling is
    stale. He took this knowing the cost - rewriting one chapter can push a few
    hundred facts back into the queue - and the escape is the one-click
    "it reads the same, keep them all" at the other end.
    """
    n = 0
    for kind, table in (("fact", "facts"), ("event", "events"),
                        ("relationship", "relationships"), ("thread", "threads")):
        cur = con.execute(
            f"UPDATE {table} SET status='provisional' WHERE status='canon' "
            "AND id IN (SELECT target_id FROM citations WHERE target_kind=? "
            "GROUP BY target_id "
            "HAVING SUM(CASE WHEN anchor_state!='broken' THEN 1 ELSE 0 END)=0)",
            (kind,))
        n += cur.rowcount or 0
    return n


def _lapse_rejections(con: sqlite3.Connection) -> int:
    """A rejection holds while its sentence holds, and lapses when it does not -
    so a fact the author rejected and has since rewritten gets asked once more,
    rather than staying rejected forever on the strength of prose that is no
    longer there.

    TWO ways a rejection stops applying, and the second is easy to miss:

      the sentence CHANGED   - its stored hash no longer matches, which covers
                               a drifted sentence (re-pointed, new hash)
      the sentence went AWAY - it matched nothing, so it was detached and given
                               a negative index. Its row keeps its ORIGINAL
                               hash, because nothing updated a row that matched
                               nothing - so a hash comparison alone would say
                               "unchanged" about a sentence that no longer
                               exists, and the rejection would outlive its
                               subject forever.
    """
    cur = con.execute(
        "DELETE FROM rejections WHERE sentence_id IS NOT NULL AND ("
        "  sentence_id IN (SELECT id FROM sentences WHERE idx < 0)"
        "  OR (source_hash IS NOT NULL AND source_hash NOT IN "
        "      (SELECT hash FROM sentences WHERE id = rejections.sentence_id))"
        ")")
    return cur.rowcount or 0
