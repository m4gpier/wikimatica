"""Oversight: how much of what a model decided reaches him for a ruling.

His words, and the enlargement that drove most of this plan: *"I want EVERYTHING
an LLM decides to have the ability to be approved or denied, with a new setting
for the profiler as well, 'Authorial Oversight' or, laziness."*

On his corpus that is roughly 2,900 machine decisions per full pass. Everything
here exists to make that volume survivable WITHOUT the escape being "trust it" -
laziness must show fewer items, never less doubtful ones.

ONE NAMED LEVEL, FOUR DIALS UNDERNEATH, his ruling. The level is the thing he
sets; the four mechanisms of §8.1 are what it expands into, and any one of them
can still be overridden on its own through the same six-layer matrix as
everything else.

    Maximum   nothing is promoted without him. The wiki genuinely stops.
    High      only the near-certain promote; a tenth is audited anyway.
    Medium    the shipped default - a working wiki and a short exception list.
    Low       most things promote; the doubtful still do not.
    Off       everything promotes. The audit is off, and he sees nothing.

THE NAMES ARE DELIBERATELY NOT Strict / Medium / Fast. Oversight is orthogonal
to guidance: guidance controls what the machine is ASKED and what Python checks
(free), oversight controls what reaches HIM (his time). Strict guidance with low
oversight - checks hard, applies confidently - is what an overnight run wants,
and sharing one word would have made that sentence unsayable.

THE BAR IS THE STORED CONFIDENCE OF §6, not a hidden threshold, and it is ONE
number doing two jobs: at or above it a row promotes, below it the row waits.
That is what makes laziness safe in the only way that matters - a lower bar
promotes MORE, but it can never promote something the bar was protecting,
because the two are the same line. Rows below the bar stay `provisional`
however low oversight is set.

PROTECTION IS A SECOND, HIGHER BAR - his ruling, 2026-08-30, closing open item
5. A high-confidence auto-approval gains `no-destroy`; everything below that
becomes canon but stays destroyable, so a later tidy-up, merge or sweep can
still fix what the sweep let through. Without the split, an unreviewed row would
be immune to the very sweeps meant to catch it.

EVERY NUMBER IN THIS FILE IS TEMPORARY. They are his to set once the Lab has run
on his own models - see §12.11 and [[tradeoff-defaults-are-his-call]]. What is
settled here is the SHAPE.
"""
import json
import sqlite3
import zlib

from . import confidence, db_next, instrument, matrix, review

# Every kind a model can create, and every kind he can therefore rule on.
# EVERY KIND A SCAN PRODUCES, his ruling 2026-08-31: *"make it so that
# confident facts of any kind are auto approved."* Entities and aliases were
# excluded because nothing promoted them - which left 144 entities sitting in
# his queue after a 48-chapter run, every one of them scored and most of them
# obviously real.
KINDS = ("fact", "event", "relationship", "thread", "entity", "alias")

# The two whose score is DERIVED rather than summed from signals. They promote
# on the same bar as everything else; only the arithmetic behind the number
# differs, and `confidence.score` does not know how to produce it.
DERIVED = ("entity", "alias")

LEVELS = ("maximum", "high", "medium", "low", "off")
DEFAULT_LEVEL = "medium"

# The four mechanisms of §8.1, expanded per level.
#
#   bar           at or above this confidence a row promotes; below it, it waits
#   kind_delta    PER-KIND STRICTNESS: added to the bar for that kind, so facts
#                 can be held to a higher standard than events without needing
#                 four separate levels
#   protect_above the second, higher bar: promotion at or above this also grants
#                 `no-destroy`
#   audit         SAMPLED AUDIT: this percentage of otherwise-promotable rows is
#                 held back anyway, so a model can be judged without reviewing
#                 thousands of rows
#
# TEMPORARY. Every one of these is his to set from Lab numbers.
LEVEL_TABLE = {
    # Above 1.0, so nothing clears it: confidence is capped at 1.0 by
    # construction. Not a magic number - a deliberate "no".
    "maximum": {"bar": 1.01, "protect_above": 1.01, "audit": 0,
                "kind_delta": {}},
    "high":    {"bar": 0.85, "protect_above": 0.95, "audit": 10,
                "kind_delta": {"fact": 0.05, "relationship": 0.05}},
    "medium":  {"bar": 0.65, "protect_above": 0.90, "audit": 5,
                "kind_delta": {"fact": 0.05, "event": -0.05, "thread": -0.05}},
    "low":     {"bar": 0.40, "protect_above": 0.85, "audit": 3,
                "kind_delta": {"fact": 0.05, "event": -0.10, "thread": -0.10}},
    # At zero nothing is below the bar, so everything promotes - which is what
    # Off means. The protection bar still applies: Off is "do not ask me", not
    # "protect everything from every later correction".
    "off":     {"bar": 0.0, "protect_above": 0.85, "audit": 0,
                "kind_delta": {}},
}

# The individually overridable dials, and where each reads from.
OVERRIDES = ("oversight_bar", "oversight_protect", "oversight_audit")


# --------------------------------------------------------------------------
# Which profile is in play
# --------------------------------------------------------------------------
# The stand-in that stood here is gone: `profiles` is real, and it owns which
# one is in play - PER WORLD, with an app-wide default. These two names survive
# because every route already calls them, which was the point of introducing
# them before the profiles existed.


def active_profile(con: sqlite3.Connection, world_id: int | None = None) -> str:
    from . import profiles
    return profiles.active(con, world_id)


def scopes(con: sqlite3.Connection, world_id: int | None = None,
           **extra) -> dict:
    """The matrix scopes a SCREEN resolves under. Routers pass this straight
    through, so a change in how a profile is chosen touches no route."""
    out = {"profile": active_profile(con, world_id)}
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


# --------------------------------------------------------------------------
# Resolving the level and its dials
# --------------------------------------------------------------------------
def dials(con: sqlite3.Connection, **scopes) -> dict:
    """The level, expanded, with any individually overridden dial on top.

    `scopes` are the matrix's: run, entity_id, model, backend, profile. The
    walk itself lives in `matrix`, which is the only module allowed to know the
    precedence order.
    """
    raw, layer = matrix.layered(con, "oversight", **scopes)
    level = str(raw or "").lower()
    if level not in LEVELS:
        level, layer = DEFAULT_LEVEL, "default"
    table = LEVEL_TABLE[level]

    out = {"level": level, "level_from": layer,
           "bar": table["bar"], "protect_above": table["protect_above"],
           "audit": table["audit"], "won": {"bar": f"level:{level}",
                                            "protect_above": f"level:{level}",
                                            "audit": f"level:{level}"}}
    for dial, name in (("bar", "oversight_bar"),
                       ("protect_above", "oversight_protect"),
                       ("audit", "oversight_audit")):
        value, won = matrix.layered(con, name, **scopes)
        if value is not None:
            try:
                out[dial] = float(value)
                out["won"][dial] = won
            except (TypeError, ValueError):
                pass

    # Per-kind strictness, resolved last so an explicit bar override applies to
    # every kind and the deltas ride on top of whichever bar won.
    out["bars"] = {}
    for kind in KINDS:
        delta = table["kind_delta"].get(kind, 0.0)
        value, won = matrix.layered(con, f"oversight_bar_{kind}", **scopes)
        if value is not None:
            try:
                out["bars"][kind] = float(value)
                out["won"][f"bar:{kind}"] = won
                continue
            except (TypeError, ValueError):
                pass
        # Clamped at zero only. NOT clamped at 1.0: `maximum` relies on a bar
        # no score can reach, and a delta must not be able to undo that.
        out["bars"][kind] = max(0.0, round(out["bar"] + delta, 4))
    return out


def audited(kind: str, target_id: int, percent: float) -> bool:
    """Is this row one of the sampled audit?

    DETERMINISTIC, not random: re-running a sweep must pick the same audit set
    rather than accumulating a fresh sample every time, and a test that cannot
    predict the sample cannot assert on it. A CRC of the kind and id is enough
    - the point is an arbitrary but stable spread, not cryptography.
    """
    if percent <= 0:
        return False
    return zlib.crc32(f"{kind}:{target_id}".encode()) % 100 < percent


# --------------------------------------------------------------------------
# The sweep
# --------------------------------------------------------------------------
def _provisional(con: sqlite3.Connection, kind: str, world_id: int) -> list:
    """Unruled machine rows of one kind, in this world.

    The world join comes from `review` rather than being written again here:
    it is the same join, and the schema-drift lesson of this rebuild was that a
    second copy of a join is a second thing to get wrong.
    """
    # `waived` lives on `facts` alone, so the other kinds are handed a
    # constant rather than the query being branched at the call site.
    waived = "t.waived" if kind == "fact" else "'' AS waived"
    return con.execute(
        f"SELECT t.id, t.confidence, t.protection, t.profile, {waived} "
        f"FROM {review.TABLE[kind]} t "
        f"{review._scope(kind)} "
        f"WHERE t.status='provisional' AND t.origin='ai' "
        f"AND {review._world(kind)}=?", (world_id,)).fetchall()


# WHAT EACH PROFILE THROWS BEFORE HE EVER SEES IT - his ruling, 2026-08-30:
# *"Exacting keeps everything, balanced throws trash, quick throws everything
# less than 0.5"*. Read as bands: Balanced discards `complete trash`, Quick
# discards everything below the middle of `a coin toss`.
#
# THROWN MEANS `obsolete`, NOT DELETED. He said throw and that is what this
# does from the workflow's side - out of the queue, never canon, out of the
# way. It stops short of deleting because nobody has looked at these rows: a
# scoring bug would otherwise cost him real extractions with no trace, and the
# lifecycle already has a word for "not current" that keeps the evidence.
# A human rejection still deletes, because a human looked.
THROW_FLOOR = {"strict": 0.0, "medium": 0.25, "fast": 0.50,
               # `max` keeps everything, like Exacting. A profile whose whole
               # purpose is coverage must not discard what it worked to find:
               # its low scores are the point of the queue, not waste.
               "max": 0.0}


def throw_floor(con: sqlite3.Connection, world_id: int | None = None,
                **scopes) -> float:
    """The score below which this profile discards without asking.

    The profile comes from the scopes the caller already resolved, so a run
    override (`--profile`, or the picker on the scan screen) decides this the
    same way it decides every other dial - rather than this reading the
    world's stored choice and disagreeing with the run it is part of.
    """
    prof = scopes.get("profile") or active_profile(con, world_id)
    return THROW_FLOOR.get(prof, 0.0)


def sweep(con: sqlite3.Connection, world_id: int, *, run_id: int | None = None,
          kinds=KINDS, dry_run: bool = False, **scopes) -> dict:
    """Promote what oversight is willing to promote. AFTER a run, not during.

    His ruling, and both halves matter: the sampled audit needs a POPULATION to
    sample from, so it cannot run row by row; and a run killed halfway then
    promotes nothing at all rather than promoting an arbitrary prefix of
    itself.

    Confidence is RECOMPUTED here rather than trusted from the row. A citation
    added late in a run changes the score of something written early in it, and
    promotion is the one moment where reading a stale number would be a
    decision rather than a display.
    """
    d = dials(con, **scopes)
    out = {"level": d["level"], "bars": dict(d["bars"]),
           "protect_above": d["protect_above"], "audit": d["audit"],
           "promoted": 0, "protected": 0, "held_low": 0, "held_audit": 0,
           "held_waived": 0, "by_kind": {}}

    # OVERSIGHT OFF MEANS THE MACHINE DECIDES NOTHING, and throwing is
    # deciding. The throw floor is a PROFILE setting and the oversight level
    # is a different axis, but "off" is the one value on either axis that
    # means "do not act on my behalf" - honouring the profile through it
    # would discard rows for someone who just said not to. Caught by
    # `test_review`, which sweeps with oversight off and expects all five
    # facts promoted; three were being thrown instead.
    floor = 0.0 if d["level"] == "off" else throw_floor(con, world_id, **scopes)
    out["throw_floor"] = floor
    out["thrown"] = 0

    # THE ROW KEEPS THE BARGAIN IT WAS MADE UNDER (2026-09-09, his ruling,
    # off runs 10/11: a Quick test scan's world-wide sweep threw 36 of an
    # Everything run's 38 facts at Quick's 0.5 floor). Every model-made row
    # carries its `profile` stamp, so it is judged under THAT profile's
    # bars, floor and audit — the same rule §4.4 already applies to anchor
    # weights on rescore. A row with no stamp (legacy) takes the sweeping
    # run's own dials, as before. The headline dials in `out` stay the
    # run's; `other_profile_rows` says how many rows kept a different
    # bargain.
    _bargains = {scopes.get("profile") or "": (d, floor)}

    def _for(prof: str):
        prof = prof or (scopes.get("profile") or "")
        if prof not in _bargains:
            sc = {**scopes, "profile": prof}
            dp = dials(con, **sc)
            fp = 0.0 if dp["level"] == "off" \
                else throw_floor(con, world_id, **sc)
            _bargains[prof] = (dp, fp)
        return _bargains[prof]

    out["other_profile_rows"] = 0
    for kind in kinds:
        seen = {"promoted": 0, "protected": 0, "held_low": 0,
                "held_audit": 0, "thrown": 0, "held_waived": 0}
        for row in _provisional(con, kind, world_id):
            d_row, floor_row = _for(row["profile"])
            if (row["profile"] or "") and \
                    row["profile"] != (scopes.get("profile") or ""):
                out["other_profile_rows"] += 1
            bar = d_row["bars"][kind]
            # A DERIVED KIND HAS NO SIGNAL TABLE. An entity is the median of
            # its facts and an alias is how often the book uses it, so asking
            # `confidence.score` for one raises rather than returning a number.
            if kind in DERIVED:
                score = (confidence.entity_score(con, row["id"])
                         if kind == "entity"
                         else confidence.alias_score(con, row["id"]))
                if score is None:
                    seen["held_low"] += 1
                    continue
            else:
                score, _ = confidence.current(con, kind, row["id"])
            if not dry_run and score != row["confidence"]:
                con.execute(f"UPDATE {review.TABLE[kind]} SET confidence=? "
                            "WHERE id=?", (score, row["id"]))
            if score < floor_row:
                seen["thrown"] += 1
                if not dry_run:
                    con.execute(
                        f"UPDATE {review.TABLE[kind]} SET status='obsolete' "
                        "WHERE id=?", (row["id"],))
                continue
            # A ROW THAT ENTERED ON A WAIVED GUARD IS NEVER PROMOTED, whatever
            # it scores. `weak_facts: hold` admits a fact the door would have
            # refused - a misattribution, a welded pair, an uncited claim - so
            # that he can see it. Two of those anchor PERFECTLY and would score
            # their way to canon unread, which is the opposite of the ruling
            # that admitted them. Checked before the bar, because the bar is
            # exactly what they would clear.
            if row["waived"]:
                seen["held_waived"] += 1
                seen["held_low"] += 1
                continue
            if score < bar:
                seen["held_low"] += 1
                continue
            if audited(kind, row["id"], d_row["audit"]):
                seen["held_audit"] += 1
                continue
            protect = score >= d_row["protect_above"]
            seen["promoted"] += 1
            seen["protected"] += 1 if protect else 0
            if dry_run:
                continue
            # Only ever an UPGRADE. A row that already carries `locked` or
            # `no-destroy` keeps it: the sweep's job is to promote what nobody
            # has ruled on, never to relax protection someone else granted.
            if protect and row["protection"] == "open":
                con.execute(f"UPDATE {review.TABLE[kind]} SET status='canon', "
                            "protection='no-destroy' WHERE id=?", (row["id"],))
            else:
                con.execute(f"UPDATE {review.TABLE[kind]} SET status='canon' "
                            "WHERE id=?", (row["id"],))
        out["by_kind"][kind] = seen
        for k in seen:
            out[k] += seen[k]

    if not dry_run:
        instrument.log(con, "oversight_sweep", run_id=run_id,
                       detail=json.dumps({"level": d["level"],
                                          "by_kind": out["by_kind"]},
                                         sort_keys=True),
                       value=float(out["promoted"]))
        con.commit()
    return out


# --------------------------------------------------------------------------
# What the block screen opens on
# --------------------------------------------------------------------------
# HIS RULING 2026-08-30: the scope is a CHOICE, and the PROFILE picks which one
# he starts on. This is the first setting whose default is genuinely per-profile
# rather than shared, which makes it the first real customer for phase 9's
# profile table - until that exists, an unset profile gets Medium's.
#
#   strict  everything the chapter produced. The block doubles as an audit of
#           the sweep, and what it let through can be taken back.
#   medium  only what is waiting - the same population the gate holds him for.
#   fast    waiting in full, promoted behind an expander.
PROFILE_BLOCK_SCOPE = {"strict": "all", "medium": "waiting",
                       "fast": "collapsed"}
DEFAULT_BLOCK_SCOPE = "waiting"


def block_scope(con: sqlite3.Connection, **scopes) -> tuple[str, str]:
    """(scope, where it came from). An explicit choice beats the profile."""
    from . import review
    value, layer = matrix.layered(con, "block_scope", **scopes)
    if value in review.BLOCK_SCOPES:
        return value, layer
    profile = (scopes.get("profile") or "").lower()
    if profile in PROFILE_BLOCK_SCOPE:
        return PROFILE_BLOCK_SCOPE[profile], f"profile:{profile}"
    return DEFAULT_BLOCK_SCOPE, "default"


# --------------------------------------------------------------------------
# The review gate
# --------------------------------------------------------------------------
def gate_on(con: sqlite3.Connection, **scopes) -> bool:
    value, _ = matrix.layered(con, "review_gate", **scopes)
    if value is None:
        return False
    return str(value).lower() in ("1", "true", "on", "yes")


def unruled_in(con: sqlite3.Connection, world_id: int, chapter_id: int,
               kinds=KINDS, d: dict | None = None) -> int:
    """How many rows from this chapter will still be WAITING FOR HIM.

    Counted through the CITATION, because that is what ties a row to a chapter:
    a fact's own table has no chapter, and inventing one would duplicate a fact
    that two chapters both support.

    With `d` (resolved dials) it counts what the SWEEP WILL LEAVE, not what is
    merely unruled right now. Those are very different numbers and the first
    version counted the wrong one: the gate stopped a run on 45 provisional
    rows, and the sweep that followed promoted 42 of them - so the gate was
    interrupting him to rule on things oversight had already decided not to
    ask about. The gate and the level have to compose, or one of them is
    theatre. Off then never holds, because nothing waits; Maximum always
    holds, because everything does.

    The score is RECOMPUTED here for the same reason the sweep recomputes it:
    a gate that predicts the sweep must predict it from the same number.
    """
    n = 0
    for kind in kinds:
        rows = con.execute(
            f"SELECT DISTINCT t.id FROM {review.TABLE[kind]} t "
            f"{review._scope(kind)} "
            "JOIN citations ct ON ct.target_kind=? AND ct.target_id=t.id "
            # `sn`, not `s`: the world join borrowed from `review` already
            # aliases `stories` as `s` for events and threads, and two `s`
            # aliases in one statement is an ambiguous-column error rather
            # than a wrong answer - but only for two of the four kinds.
            "JOIN sentences sn ON sn.id=ct.sentence_id "
            "WHERE t.status='provisional' AND t.origin='ai' "
            f"AND {review._world(kind)}=? "
            "AND sn.source_kind='chapter' AND sn.source_id=?",
            (kind, world_id, chapter_id)).fetchall()
        if d is None:
            n += len(rows)
            continue
        bar = d["bars"][kind]
        for r in rows:
            score, _ = confidence.current(con, kind, r["id"])
            if score < bar or audited(kind, r["id"], d["audit"]):
                n += 1
    return n


def gate_holds(con: sqlite3.Connection, world_id: int, chapter_id: int,
               **scopes) -> dict:
    """Should the run stop here?

    HIS RULING: the gate PAUSES EXTRACTION. Not "read everything and hold the
    prose" - the run stops after each chapter until he rules, and nothing
    further is read. The value is in the failure case: a bad model or a bad
    config is caught after ONE chapter instead of seventy. Both escapes stay
    open - the per-run escape hatch, and the do-everything button, which
    bypasses the gate entirely because an unattended job would otherwise
    deadlock.
    """
    if not gate_on(con, **scopes):
        return {"holds": False, "waiting": 0, "reason": "gate off"}
    d = dials(con, **scopes)
    waiting = unruled_in(con, world_id, chapter_id, d=d)
    return {"holds": waiting > 0, "waiting": waiting, "level": d["level"],
            "chapter_id": chapter_id,
            "reason": (f"{waiting} from this chapter will reach you at "
                       f"oversight {d['level']}" if waiting
                       else f"oversight {d['level']} leaves nothing to rule on")}


# --------------------------------------------------------------------------
# What he would see, before he spends anything
# --------------------------------------------------------------------------
def preview(con: sqlite3.Connection, world_id: int, **scopes) -> dict:
    """What a sweep WOULD do, without doing it.

    The same function the dashboard asks so the sampled audit can be "shown by
    default", his ruling - and so "change the level and see what it costs you"
    is a query rather than an experiment on the record.
    """
    return sweep(con, world_id, dry_run=True, **scopes)
