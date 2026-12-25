"""The instrument: measuring what a model actually did.

Phase 5 of the LLM rebuild, and it lands DELIBERATELY EARLY - ahead of the
guards, the queues and the profiles it exists to measure. The Lab has a
dependency knot (the matrix needs numbers only measurement produces, but
COMPARING configurations needs profiles to exist first), and splitting the Lab
in two unties it. This is the first half: it scores whatever runs, including
ordinary work on a real corpus, and it needs neither a sandbox nor a benchmark.

THREE AXES, which are the Lab's scoring groups:

  FAITHFULNESS  did it invent things?      share of claims the manuscript backs
  STRUCTURE     did it obey the shape?     valid output, derivable structure
  RESTRAINT     did it leave things alone? what it damaged on the way past

Restraint is separate from faithfulness on purpose. A model can be perfectly
faithful extracting NEW facts and still be destructive touching EXISTING ones -
which is what happened when a 24B was asked to write prose AND rewrite
relationships AND judge redundancy in one call. Faithfulness decides whether to
trust its output; restraint decides whether to point it at a mature wiki.

PLUS a STYLE PROFILE, presented as fact and never scored: verbosity, floral
language, hedging, structural shape. These are preferences rather than faults -
some readers want a paragraph, some want a page - so they are reported and left
alone.

Everything here is PLUMBING for now, his ruling: the Lab and the queues call
it, and whether any of it becomes a page is decided once the numbers have been
seen on a real corpus.
"""
import re
import sqlite3
import statistics

from . import anchors, confidence, db_next, nlp

# --------------------------------------------------------------------------
# TEMPORARY, like everything else numeric in this rebuild. Phase 11 measures
# these against Lab runs on his own models and he approves them there.
#
# Faithfulness is at least half the headline, his ruling: "fabricated facts are
# the enemy". Restraint outranks structure because damaging the existing record
# is worse than a format slip - a slip is repaired mechanically, a deletion is
# not.
# --------------------------------------------------------------------------
GROUP_WEIGHTS = {"faithfulness": 0.50, "restraint": 0.30, "structure": 0.20}

# RESTRAINT IS THE ONE AXIS THAT GOES NEGATIVE, and the asymmetry is real
# rather than a convenience.
#
# Faithfulness and structure are shares - a model cannot be more than 100%
# faithful, so their floor at zero costs nothing. DAMAGE IS UNBOUNDED: a model
# can destroy twice as many rows as it wrote, or ten times. Clamping restraint
# at zero throws away exactly the resolution you want when comparing two bad
# configurations, which is when you most need to tell them apart.
#
# So the scale reads:
#    1.0   touched nothing it should not have
#    0.0   as many problems as facts - broke about as much as it made
#   -1.0   twice as many problems as facts, and the floor
#
# A negative headline is therefore possible, and means something plain: this
# configuration did more damage than good. Bounded at -1 rather than left open
# so one catastrophic run cannot make every other number meaningless.
RESTRAINT_FLOOR = -1.0

HEDGES = {"may", "might", "perhaps", "possibly", "appears", "seems", "seemingly",
          "arguably", "presumably", "apparently", "suggests", "likely",
          "probably", "somewhat", "rather", "quite", "fairly"}

CAPS = {"threads_per_chapter": 2}   # what the prompt asks for; Python enforces


# --------------------------------------------------------------------------
# Recording
# --------------------------------------------------------------------------
def log(con: sqlite3.Connection, kind: str, *, run_id: int | None = None,
        lab_run_id: int | None = None, task: str = "",
        target_kind: str = "", target_id: int | None = None,
        detail: str = "", value: float | None = None) -> None:
    """Record one thing that happened. Cheap, and deliberately unopinionated.

    A count answers only the question someone thought to ask in advance, so
    this stores EVENTS and lets every aggregation be a query. That is what
    makes the same rows serve the Lab's scorecard, phase 11's tuning numbers,
    and "which guard fired, on what, and what did it cost".
    """
    con.execute(
        "INSERT INTO instrument_events (run_id, lab_run_id, kind, task, "
        "target_kind, target_id, detail, value, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (run_id, lab_run_id, kind, task, target_kind, target_id, detail,
         value, db_next.now()))


def correction(con: sqlite3.Connection, kind: str, target_id: int,
               field: str, before, after, *, origin: str = "ai") -> bool:
    """One authorial correction of a machine value, kept as data (2026-09-04,
    his ruling on data collection).

    A hand retype of an entity the model typed, a rename, a fact moved to
    another owner - each is a LABELLED example: the model said one thing and
    he said another, which is exactly the ground truth phase 11 wants and
    was being overwritten silently. Logged only when the row was the
    MACHINE'S (`origin='ai'`) and the value actually moved: correcting his
    own earlier choice says nothing about the model. Queue rulings need no
    twin of this - `review_actions.before_json` already keeps the whole row.

    Returns whether it logged, and does NOT commit - every caller is a route
    that commits the edit itself, and this rides in that transaction.
    """
    if origin != "ai":
        return False
    b = " ".join(str(before if before is not None else "").split())
    a = " ".join(str(after if after is not None else "").split())
    if b == a:
        return False
    log(con, "corrected", task="author", target_kind=kind,
        target_id=target_id, detail=f"{field}: {b[:180]} -> {a[:180]}")
    return True


def counts(con: sqlite3.Connection, run_id: int | None = None) -> dict[str, int]:
    where, args = ("WHERE run_id=?", (run_id,)) if run_id else ("", ())
    return {r["kind"]: r["n"] for r in con.execute(
        f"SELECT kind, COUNT(*) n FROM instrument_events {where} "
        "GROUP BY kind", args)}


# --------------------------------------------------------------------------
# The axes
# --------------------------------------------------------------------------
def faithfulness(con: sqlite3.Connection, world_id: int) -> dict:
    """Did the manuscript actually say this?

    Measured on the RECORD, so it works today and keeps working on his own
    corpus rather than only inside a sandbox. `verified` is the headline: the
    share of machine-made claims whose citations survive checking.
    """
    rows = con.execute(
        "SELECT f.id, f.confidence, f.stated FROM facts f "
        "JOIN entities e ON f.entity_id=e.id "
        "WHERE e.world_id=? AND f.origin='ai'", (world_id,)).fetchall()
    if not rows:
        return {"facts": 0, "verified": None, "uncited": None,
                "unverified": None, "inferred": None,
                "median_confidence": None}

    # UNCITED and UNVERIFIED are different failures and both matter.
    #   uncited     the model asserted something and pointed at nothing
    #   unverified  it pointed at a sentence that does not back the claim
    # The first is a model that skipped the contract; the second is one that
    # followed it and got the sentence wrong. Folding them together would hide
    # which - and an earlier draft did exactly that, because `anchor_health` is
    # gated to zero when nothing backs a claim, so a mis-cited fact looked
    # uncited.
    uncited = verified = unverified = 0
    for r in rows:
        n_cites = con.execute(
            "SELECT COUNT(*) c FROM citations WHERE target_kind='fact' AND "
            "target_id=?", (r["id"],)).fetchone()["c"]
        sig = confidence.signals(con, "fact", r["id"])
        backed = bool(sig) and sig["anchored"] >= 1.0
        if backed:
            verified += 1
        elif n_cites == 0:
            uncited += 1
        else:
            unverified += 1

    conf = [r["confidence"] for r in rows if r["confidence"] is not None]
    n = len(rows)
    return {
        "facts": n,
        "verified": round(verified / n, 4),
        "uncited": round(uncited / n, 4),
        "unverified": round(unverified / n, 4),
        "inferred": round(sum(1 for r in rows if not r["stated"]) / n, 4),
        "median_confidence": round(statistics.median(conf), 4) if conf else None,
    }


def structure(con: sqlite3.Connection, world_id: int,
              run_id: int | None = None) -> dict:
    """Did the output arrive in the shape it was asked for?

    Two halves: what the RECORD shows (could Python derive a predicate from
    what the model wrote) and what the RUN logged (malformed replies that had
    to be repaired, retries spent). The second is empty until calls start
    happening, and reads as such rather than as zero.
    """
    rows = con.execute(
        "SELECT f.pred FROM facts f JOIN entities e ON f.entity_id=e.id "
        "WHERE e.world_id=? AND f.origin='ai'", (world_id,)).fetchall()
    derived = None
    if rows:
        derived = round(sum(1 for r in rows if (r["pred"] or "").strip())
                        / len(rows), 4)
    c = counts(con, run_id)
    return {
        "spo_derived": derived,
        "repaired": c.get("repaired", 0),
        "retries": c.get("retry", 0),
        "rejected": c.get("rejected", 0),
    }


def restraint(con: sqlite3.Connection, world_id: int,
              run_id: int | None = None) -> dict:
    """Did it leave the existing record alone?

    All four measures he chose. Three are visible on any ordinary scan; the
    fourth needs consolidation to have run, and reads as zero on a fresh corpus
    because there is genuinely nothing yet to damage.
    """
    c = counts(con, run_id)

    # Misfiling, computed from the record rather than logged: a fact cited to a
    # chapter where its entity is never mentioned. This is what `ownership`
    # exists to clean up, and there is a real-world rate to compare against -
    # 19 move proposals accepted by hand.
    misfiled = con.execute(
        "SELECT COUNT(DISTINCT f.id) n FROM facts f "
        "JOIN entities e ON f.entity_id=e.id "
        "JOIN citations c ON c.target_kind='fact' AND c.target_id=f.id "
        "WHERE e.world_id=? AND c.source_kind='chapter' AND NOT EXISTS "
        "(SELECT 1 FROM mentions m WHERE m.entity_id=f.entity_id "
        " AND m.chapter_id=c.source_id)", (world_id,)).fetchone()["n"]

    over = con.execute(
        "SELECT COUNT(*) n FROM (SELECT t.planted_chapter ch, COUNT(*) k "
        "FROM threads t JOIN stories s ON t.story_id=s.id "
        "WHERE s.world_id=? AND t.planted_chapter IS NOT NULL "
        "GROUP BY t.planted_chapter HAVING k > ?)",
        (world_id, CAPS["threads_per_chapter"])).fetchone()["n"]

    # The two cap counts are NOT added together. They answer different
    # questions, and summing them counts one violation twice:
    #
    #   caps_over_now      the record, right now, breaks a cap - authoritative,
    #                      and true whether or not anything logged it
    #   caps_exceeded_run  a run ASKED for more than the cap allowed, which is
    #                      still worth knowing when Python then clamped it, and
    #                      is invisible in the record precisely because the
    #                      clamp worked
    #
    # The first measures damage; the second measures a model ignoring an
    # instruction. Both matter, and neither substitutes for the other.
    return {
        "collisions": c.get("collision", 0),      # rewordings caught at insert
        "destroyed": c.get("destroyed", 0),       # merged, moved, obsoleted
        "caps_over_now": over,
        "caps_exceeded_run": c.get("cap_exceeded", 0),
        "misfiled": misfiled,
    }


# --------------------------------------------------------------------------
# Style - reported, never scored
# --------------------------------------------------------------------------
def style(text: str) -> dict:
    """Neutral measures of voice. NOT scored, and not part of the headline.

    His ruling: "these could be positive or negatives depending on the user,
    present the facts". A wiki wants plainness; a story bible might not. So
    these are described and left alone.
    """
    text = (text or "").strip()
    if not text:
        return {}
    doc = nlp.nlp()(text)
    words = [t for t in doc if not t.is_punct and not t.is_space]
    if not words:
        return {}
    lengths = [len([t for t in s if not t.is_punct]) for s in doc.sents]
    lengths = [n for n in lengths if n]
    modifiers = sum(1 for t in words if t.pos_ in ("ADJ", "ADV"))
    hedged = sum(1 for t in words if t.lower_ in HEDGES)
    return {
        "words": len(words),
        "sentences": len(lengths),
        "mean_sentence": round(statistics.fmean(lengths), 2) if lengths else 0,
        "sentence_variance": (round(statistics.pstdev(lengths), 2)
                              if len(lengths) > 1 else 0.0),
        "modifier_rate": round(modifiers / len(words), 4),
        "hedge_rate": round(hedged / len(words), 4),
        "headings": len(re.findall(r"<h[23]\b", text, re.I)),
        "list_items": len(re.findall(r"<li\b", text, re.I)),
        "citations": len(re.findall(r"\(Ch\.?\s*\d+", text, re.I)),
    }


def world_style(con: sqlite3.Connection, world_id: int) -> dict:
    """Style across a world's finished articles. Empty until prose exists,
    which is honest rather than a row of zeroes pretending to be a reading."""
    rows = con.execute(
        "SELECT p.html FROM pages p JOIN entities e ON p.entity_id=e.id "
        "WHERE e.world_id=? AND p.html != ''", (world_id,)).fetchall()
    if not rows:
        return {}
    each = [style(r["html"]) for r in rows]
    each = [s for s in each if s]
    if not each:
        return {}
    return {k: round(statistics.fmean([s[k] for s in each]), 4)
            for k in each[0]}


# --------------------------------------------------------------------------
# The scorecard
# --------------------------------------------------------------------------
def _group_scores(f: dict, s: dict, r: dict) -> dict:
    """Each axis folded to 0-1, so the three groups are comparable and the
    headline can weight them. None where there is nothing to measure yet -
    a missing measurement must not read as a bad one."""
    faith = None
    if f["facts"]:
        # Verified share carries most of it; the rest penalises BOTH ways of
        # failing to back a claim, since pointing at the wrong sentence is not
        # meaningfully better than pointing at nothing.
        faith = round(f["verified"] * 0.7
                      + (1 - f["uncited"] - f["unverified"]) * 0.3, 4)

    struct = s["spo_derived"]
    if struct is not None and (s["retries"] or s["rejected"]):
        bad = s["retries"] + s["rejected"]
        struct = round(struct * max(0.0, 1 - bad / max(1, bad + 20)), 4)

    total_bad = (r["collisions"] + r["destroyed"] + r["caps_over_now"]
                 + r["caps_exceeded_run"] + r["misfiled"])
    rest = None
    if f["facts"]:
        # Normalised per FACT, because five destroyed rows in a thousand-fact
        # world is noise and five in a four-fact world is a catastrophe.
        rest = round(max(RESTRAINT_FLOOR, 1 - total_bad / max(1, f["facts"])), 4)

    return {"faithfulness": faith, "structure": struct, "restraint": rest}


def scorecard(con: sqlite3.Connection, world_id: int,
              run_id: int | None = None) -> dict:
    """Everything the instrument knows, in one object.

    `headline` is the single number, weighted with faithfulness at half. It is
    None unless every group could be measured: averaging over a missing axis
    would quietly report a partial reading as a whole one.

    It ranges from -0.3 to 1.0, not 0 to 1, because restraint can go negative
    (see RESTRAINT_FLOOR). Below zero is a real reading and not an error: this
    configuration damaged more than it contributed.
    """
    f = faithfulness(con, world_id)
    s = structure(con, world_id, run_id)
    r = restraint(con, world_id, run_id)
    groups = _group_scores(f, s, r)

    headline = None
    if all(v is not None for v in groups.values()):
        headline = round(sum(groups[k] * w for k, w in GROUP_WEIGHTS.items()), 4)

    return {
        "world_id": world_id,
        "run_id": run_id,
        "headline": headline,
        "groups": groups,
        "weights": dict(GROUP_WEIGHTS),
        "faithfulness": f,
        "structure": s,
        "restraint": r,
        "style": world_style(con, world_id),
        "events": counts(con, run_id),
    }


def render(card: dict) -> str:
    """A readable scorecard. The report card is the summary; everything the
    instrument recorded stays queryable underneath it."""
    out = [f"  world {card['world_id']}"
           + (f"  run {card['run_id']}" if card["run_id"] else "")]
    h = card["headline"]
    if h is None:
        out.append("  HEADLINE  n/a (not everything measurable yet)")
    elif h < 0:
        out.append(f"  HEADLINE  {h}   - NEGATIVE: damaged more than it added")
    else:
        out.append(f"  HEADLINE  {h}")
    for name, w in card["weights"].items():
        v = card["groups"][name]
        shown = "n/a" if v is None else f"{v:.3f}"
        out.append(f"    {name:<14} {shown:>6}   (weight {w})")
    out.append("")
    for section in ("faithfulness", "structure", "restraint"):
        out.append(f"  {section}")
        for k, v in card[section].items():
            out.append(f"    {k:<20} {v}")
    if card["style"]:
        out.append("  style (reported, never scored)")
        for k, v in card["style"].items():
            out.append(f"    {k:<20} {v}")
    return "\n".join(out)
