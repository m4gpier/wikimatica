"""The second look: a pass that JUDGES what a scan produced, rather than adding.

His ask, 2026-08-31: *"a sort of second pass that can go through a set of
chapters or entities, basically the refine behaviour but instead of just adding
it's judging, cutting, removing, considering... I basically want something that
can do a cheap max run using this pre existing max run as a basis."*

THE CHEAPNESS IS THE POINT AND IT IS STRUCTURAL. A scan reads every chapter and
asks about everything in it; this reads the RECORD, finds what is doubtful
mechanically, and spends a call only where a judgement is genuinely needed. The
manuscript is re-read only where a specific row has to be checked against it.

EVERYTHING HERE IS PROFILE-SHAPED, his ruling and the reason the matrix exists:
*"various depending on the profile, with overrides available but profiles
setting the default. Max should apply the reversible and queue the destructive.
Quick should destroy everything."* So three dials, all DIRECT, all overridable
at launch the same way a scan's oversight is:

    second_look_jobs    which jobs run          max: all      quick: entities
    second_look_apply   what it may do unasked  max: reversible  quick: all
    second_look_scope   what it runs over       max: world    quick: chapters

WHAT "REVERSIBLE" MEANS, exactly, because the whole safety story rests on it:
a retype, a sharpen, a thread close, an alias fold and an `obsolete` all keep
every row and can be put back. A DELETE and an entity MERGE cannot - a merge
moves facts and drops a row - so those are what `reversible` sends to the queue
and `all` performs.
"""
import json
import sqlite3
import time

from . import (anchors, call, confidence, db_next, extraction, instrument,
               matrix, runlog, threadcheck)

NL = chr(10)

JOBS = ("threads", "facts", "entities", "links", "backfill", "windows",
        "aliases", "durability")
APPLY = ("queue", "reversible", "all")

# --------------------------------------------------------------------------
# WHAT EACH JOB IS CALLED, AND WHAT PRESSING IT MEANS
# --------------------------------------------------------------------------
# `JOBS` above is the vocabulary the dial accepts. This is the same list in
# words a writer reads, and it is the ONE source for every button that
# launches one: the label, the modal it raises, the sentence beside it and
# the settings it applies. A screen that hard-codes any of those is how the
# same pass came to be called two things (his rule 1, and `test_thread_shape`
# fails on it now).
#
# `sets` is the whole point of his 2026-09-04 ask: a button carries the
# settings its job needs, so pressing one is a press rather than a form.
# Everything not named here is left to the profile, which is what keeps a
# preset a shortcut rather than a second profile system.
#
# LABELS ARE SENTENCE CASE, which is what the app does everywhere else -
# `Generate selected`, `Generate prose page`. Three buttons shout and the
# rest do not; these follow the rest.
PRESETS = {
    "threads": {
        "label": "Check the threads",
        "modal": "Checking every thread mark",
        # THE NAME COVERS ALL THREE OUTCOMES, his ruling of 2026-09-04. It
        # was "Close answered threads" on the timeline, and closing is the
        # SMALLEST of the three things the pass does - on his record it
        # retires ~170 and closes a handful.
        "help": ("Retires what was never a thread, sharpens and merges the "
                 "wording, and asks whether the book has answered it. What "
                 "it may do without asking you is set by your profile."),
        "counts": "threads",
        "sets": {"second_look_jobs": "threads"},
    },
    "entities": {
        "label": "Check the cast",
        "modal": "Re-judging the cast",
        "help": ("Re-judges what a name IS and what was never a name at all. "
                 "Only entities the record itself makes doubtful reach a "
                 "call."),
        "counts": "entities",
        "sets": {"second_look_jobs": "entities"},
    },
    "facts": {
        "label": "Check the facts",
        "modal": "Checking facts and their sources",
        "help": ("Duplicates, and claims whose citation never held. The "
                 "claim is re-read against the manuscript where it can be."),
        "counts": "entities",
        "sets": {"second_look_jobs": "facts"},
    },
    "aliases": {
        "label": "Check the other names",
        "modal": "Interrogating the other names",
        "help": ("Every alias on the record, judged as a name, a nickname, a "
                 "misspelling, somebody else's name, or nothing at all."),
        "counts": "entities",
        "sets": {"second_look_jobs": "aliases"},
    },
    "backfill": {
        "label": "Read the early chapters again",
        "modal": "Asking the early chapters about the later cast",
        "help": ("The first chapters were read knowing almost nobody. This "
                 "asks them about the cast the record has learned since."),
        "counts": "entities",
        "sets": {"second_look_jobs": "backfill"},
    },
    "windows": {
        "label": "Find debuts and exits",
        "modal": "Proposing debuts and exits",
        # FREE, and the sentence says so, because a button that costs
        # nothing and a button that costs an hour must not look alike.
        "help": ("Proposes when each entity enters the story and when it "
                 "leaves, from where it is mentioned. No calls, no tokens."),
        "counts": "entities",
        "sets": {"second_look_jobs": "windows"},
    },
    "links": {
        "label": "Tidy the connections",
        "modal": "Tidying relationships and events",
        "help": ("Relationships and events: the mechanical tidy. No calls, "
                 "no tokens."),
        "counts": "entities",
        "sets": {"second_look_jobs": "links"},
    },
    "durability": {
        "label": "Check for moments",
        "modal": "Reading facts for moments",
        "help": ("Finds facts that read like a moment - true in one scene, "
                 "not about the character - and asks the model which are "
                 "lasting. A moment is refiled as an event or queued for "
                 "your ruling, as your profile says."),
        "counts": "entities",
        "sets": {"second_look_jobs": "durability"},
    },
}


def preset(key: str) -> dict:
    """One preset, or `{}` for a name nothing declares.

    Never raises: a stale button in a cached page must not 500 the screen it
    is on, and an unknown job is a missing feature rather than an error.
    """
    return dict(PRESETS.get(key) or {})

SCOPES = ("world", "chapters", "entities", "below_bar", "since_last_run")

# What each job may do at each level. Read as: this action needs at least this
# much permission. `queue` performs nothing at all.
#
# `window` joins the reversible list because a debut or a retirement is two
# nullable columns: setting one takes nothing away and clearing it puts the
# world back exactly as it was.
# `scope`, `misspell` and `reassign` are all one UPDATE of one column and can
# be put back by the same. `drop` is NOT here - see `_drop_alias` for why a
# retired alias is a no-op in this app and removing means deleting.
REVERSIBLE = ("retype", "sharpen", "close", "retire", "fold", "hint", "window",
              "scope", "misspell", "reassign",
              # A machine refile keeps the fact (`obsolete`, citations
              # intact) and the event it creates carries copies - see
              # `review.refile_fact(by='model')`. Everything can be put back.
              "refile")
DESTRUCTIVE = ("delete", "merge")

# The bar `below_bar` means, when nothing else says. The oversight bar is a
# per-profile number and this follows it rather than inventing a second one.
DEFAULT_BAR = 0.50

# A window is only worth proposing for an entity the book actually follows -
# one chapter's mention says nothing about a life.
WINDOW_MIN_CHAPTERS = 3
# And a retirement needs the book to have gone QUIET, not merely moved on: a
# character can always walk back in, and proposing a retirement on a thin gap
# would fight the author rather than help. Placeholder, like every number here.
WINDOW_SILENCE = 10

# How often a long job says where it has got to, when nothing else has
# happened worth reporting. Every item would drown the log; every job would
# leave him watching a blank screen for minutes.
PROGRESS_EVERY = 10


def dials(con: sqlite3.Connection, world_id: int, *, overrides=None,
          **scopes) -> dict:
    """What this pass will do: the profile's defaults with launch overrides on
    top. One place, so the screen, the runner and the pass cannot disagree."""
    over = dict(overrides or {})

    def dial(name, fallback):
        if over.get(name):
            return over[name]
        value, _ = matrix.layered(con, name, **scopes)
        return value if value not in (None, "") else fallback

    raw = str(dial("second_look_jobs", "entities"))
    jobs = (list(JOBS) if raw.strip().lower() in ("all", "*")
            else [j.strip() for j in raw.split(",") if j.strip() in JOBS])
    apply_mode = str(dial("second_look_apply", "queue")).lower()
    if apply_mode not in APPLY:
        apply_mode = "queue"
    scope = str(dial("second_look_scope", "world")).lower()
    if scope not in SCOPES:
        scope = "world"
    return {"jobs": jobs, "apply": apply_mode, "scope": scope,
            "bar": float(over.get("bar") or DEFAULT_BAR)}


def may(apply_mode: str, action: str) -> bool:
    """Is this action within what the profile allows without asking?

    ONE FUNCTION, so no job has to remember the rule. `queue` performs
    nothing; `reversible` performs what can be put back; `all` performs
    everything, which is what Quick is for.
    """
    if apply_mode == "all":
        return True
    if apply_mode == "reversible":
        return action in REVERSIBLE
    return False


def targets(con: sqlite3.Connection, world_id: int, scope: str, *,
            chapter_ids=None, entity_ids=None, bar: float = DEFAULT_BAR
            ) -> dict:
    """`{chapters, entities, threads}` — what this run is about.

    EVERY JOB TAKES THE SAME THREE LISTS, whichever way the selection was
    made, so a job never has to know whether he picked chapters or entities.
    """
    out = {"chapters": [], "entities": [], "threads": []}
    if scope == "chapters" and chapter_ids:
        out["chapters"] = list(chapter_ids)
    elif scope == "entities" and entity_ids:
        out["entities"] = list(entity_ids)
    elif scope == "since_last_run":
        # WHAT THE LAST RUN WROTE, which is his own phrase for this pass -
        # *"a cheap max run using this pre existing max run as a basis"*.
        # Every row carries `run_id` and `created_at` and NOTHING used either
        # to scope work; the newest run id is the whole query.
        last = con.execute(
            "SELECT MAX(run_id) r FROM entities WHERE world_id=? AND "
            "run_id IS NOT NULL", (world_id,)).fetchone()
        rid = last["r"] if last else None
        if rid:
            out["entities"] = [r["id"] for r in con.execute(
                "SELECT id FROM entities WHERE world_id=? AND run_id=? AND "
                "status != 'obsolete'", (world_id, rid))]
            out["threads"] = [r["id"] for r in con.execute(
                "SELECT t.id FROM threads t JOIN stories s ON t.story_id=s.id "
                "WHERE s.world_id=? AND t.run_id=? AND t.status != 'obsolete'",
                (world_id, rid))]
            out["chapters"] = [r["cid"] for r in con.execute(
                "SELECT DISTINCT s.source_id AS cid FROM citations ct "
                "JOIN sentences s ON s.id=ct.sentence_id "
                "JOIN facts f ON f.id=ct.target_id AND ct.target_kind='fact' "
                "WHERE f.run_id=? AND s.source_kind='chapter'", (rid,))]
    elif scope == "below_bar":
        # THE QUEUE'S OWN POPULATION, judged by the model instead of by him.
        # Exactly what oversight held back, which is the pile he would
        # otherwise work by hand.
        out["entities"] = [r["id"] for r in con.execute(
            "SELECT DISTINCT e.id FROM entities e JOIN facts f "
            "ON f.entity_id=e.id WHERE e.world_id=? AND "
            "COALESCE(f.confidence, 0) < ? AND f.status != 'obsolete'",
            (world_id, bar))]
        out["threads"] = [r["id"] for r in con.execute(
            "SELECT t.id FROM threads t JOIN stories s ON t.story_id=s.id "
            "WHERE s.world_id=? AND COALESCE(t.confidence, 0) < ? AND "
            "t.status != 'obsolete'", (world_id, bar))]
    if not any(out.values()) or scope == "world":
        out["chapters"] = [r["id"] for r in con.execute(
            "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
            "ORDER BY w.ord, c.ordinal", (world_id,))]
        out["entities"] = [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND status != 'obsolete' "
            "ORDER BY id", (world_id,))]
    # Threads follow whatever the selection settled on: named directly, else
    # every open thread whose planting is in scope, else the story's own.
    if not out["threads"]:
        if out["chapters"]:
            marks = ",".join("?" * len(out["chapters"]))
            out["threads"] = [r["id"] for r in con.execute(
                f"SELECT t.id FROM threads t JOIN stories s ON t.story_id=s.id "
                f"WHERE s.world_id=? AND t.status != 'obsolete' AND "
                f"(t.planted_chapter IN ({marks}) OR t.planted_chapter IS NULL)",
                (world_id, *out["chapters"]))]
        else:
            out["threads"] = [r["id"] for r in con.execute(
                "SELECT t.id FROM threads t JOIN stories s ON t.story_id=s.id "
                "WHERE s.world_id=? AND t.status != 'obsolete'", (world_id,))]
    return out


def troubled(con: sqlite3.Connection, world_id: int, kind: str,
             kinds=("rejected", "held", "collision", "misfiled", "composite"),
             limit: int = 400) -> list:
    """Rows the INSTRUMENT already said were trouble, newest first.

    THE MAP NOBODY READ. `instrument_events` recorded 312 held, 150 composite,
    138 rejected, 45 collisions and 12 misfiled on his 48-chapter run, each
    carrying the kind and id of what it happened to - and every pass since has
    re-derived its own shortlist from scratch instead of reading it. The
    doubtful rows are already named; targeting from them is free and strictly
    better than guessing again.
    """
    marks = ",".join("?" * len(kinds))
    return [r["target_id"] for r in con.execute(
        f"SELECT DISTINCT target_id FROM instrument_events "
        f"WHERE target_kind=? AND kind IN ({marks}) AND target_id IS NOT NULL "
        f"ORDER BY id DESC LIMIT ?", (kind, *kinds, limit))]


# --------------------------------------------------------------------------
# The jobs
# --------------------------------------------------------------------------
def job_threads(con, world_id: int, ids: list, *, apply_mode: str, model="",
                provider=None, run_id=None, say=None, **scopes) -> dict:
    """Reread every thread in scope, and ask which the story has answered.

    THE DEDICATED BUTTON HE ASKED FOR runs exactly this and nothing else.
    Both halves already exist - `threadcheck.check` judges validity, wording
    and duplication; `check_payoff` asks whether the book answered it - and
    neither had a way to be run on demand over a selection.
    """
    if not ids:
        return {"checked": 0}
    # The pass's own permission decides, not `thread_apply`: a run he launched
    # with "queue everything" must not have one kind quietly applying itself
    # because another dial says so.
    over = dict(scopes.pop("run", None) or {})
    over["thread_apply"] = "auto" if may(apply_mode, "close") else "queue"
    if say:
        say(f"    rereading {len(ids)} thread(s) in batches of "
            f"{threadcheck.CHECK_BATCH}", runlog.HEADLINE)
    out = threadcheck.check(con, ids, world_id=world_id, model=model,
                            provider=provider, run_id=run_id, run=over,
                            say=say, **scopes)
    paid = threadcheck.check_payoff(con, ids, world_id=world_id, model=model,
                                    provider=provider, run_id=run_id, run=over,
                                    say=say, **scopes)
    out["closed"] = paid.get("proposed", 0)
    out["asked_payoff"] = paid.get("asked", 0)
    if say:
        # THE SAME SUMMARY THE SCAN WRITES, in the same words: what was
        # proposed, what is waiting, what the book answered. A retirement that
        # applied itself and one waiting on a card are not the same event, and
        # this line said "invalid" for both.
        waiting = out.get("queued") or 0
        say(f"  threads: {out['checked']} reread, "
            + (", ".join(f"{v} {k}" for k, v in
                         sorted((out.get('proposed') or {}).items()))
               or "nothing to change")
            + (f", {waiting} waiting on the Queue" if waiting else "")
            + f", {out['closed']} answered by the book", runlog.HEADLINE)
    return out


def job_entities(con, world_id: int, ids: list, *, apply_mode: str, model="",
                 provider=None, run_id=None, say=None, **scopes) -> dict:
    """Re-judge what a name IS, and what was never a name at all.

    MECHANICAL SHORTLIST FIRST, his standing shape: only entities the record
    itself makes doubtful reach a call - anything filed `concept`, anything
    whose name the manuscript never capitalises, and anything already carrying
    a duplicate hint from spelling drift.
    """
    from . import extract
    out = {"looked": 0, "retyped": 0, "junk": 0, "hinted": 0}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    rows = [dict(r) for r in con.execute(
        f"SELECT id, name, type, dup_hint_entity_id FROM entities "
        f"WHERE id IN ({marks}) AND status != 'obsolete'", ids)]
    res = matrix.resolve(con, "extract", model=model, **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})

    doubtful = [r for r in rows if r["type"] == "concept"
                or (r["name"] or "")[:1].islower()]
    out["looked"] = len(doubtful)
    if not doubtful:
        return out

    # THE CHAPTER THAT KNOWS EACH ONE BEST, once per entity, free.
    best = {}
    for row in doubtful:
        ch = con.execute(
            "SELECT c.id, c.text FROM chapters c JOIN mentions m "
            "ON m.chapter_id=c.id WHERE m.entity_id=? "
            "ORDER BY m.count DESC LIMIT 1", (row["id"],)).fetchone()
        best[row["id"]] = (ch["text"] if ch else "") or ""

    # TWO BATCHED CALLS, NOT TWO PER ENTITY. `judge_entities` and
    # `judge_types` both take a list, and this pass exists to be the cheap one
    # - asking per row would make a second look cost more than the scan that
    # produced the rows.
    doubts = {r["name"]: "the manuscript never uses this as a name"
              for r in doubtful
              if best[r["id"]] and not extract.proper_noun(best[r["id"]],
                                                           r["name"])}
    # THE MECHANICS NOMINATE; THE MODEL RULES. Retiring on the capitalisation
    # test alone was wrong and this pass proved it on its own fixture: `The
    # Gate` is a real place whose text says "the gate", so the literal name
    # never appears capitalised and a mechanical retirement would have taken
    # it. A cue is not a verdict - his standing rule, and it applies to what
    # is already ON the record exactly as it applies at the door.
    drop: set = set()
    if doubts:
        if say:
            say(f"    asking about {len(doubts)} name(s) the manuscript never "
                "capitalises", runlog.HEADLINE)
        # GROUPED BY THE CHAPTER THAT KNOWS THEM, exactly as the type check
        # below already groups. `judge_entities` reads the text it is given
        # now, and these names come from all over the book - one call carrying
        # one chapter would have handed it evidence for a handful of the names
        # and silence about the rest, which is worse than the honest silence
        # it had before.
        ask_by_text: dict = {}
        name_of = {r["name"]: r["id"] for r in doubtful}
        for name, why in doubts.items():
            ask_by_text.setdefault(
                best.get(name_of.get(name), ""), {})[name] = why
        for text, group in ask_by_text.items():
            kept = extract.judge_entities(con, world_id, group, model=model,
                                          provider=provider, res=res,
                                          run_id=run_id, say=say, text=text)
            if kept is None:      # unavailable: an absent check keeps them
                kept = set(group)
            drop |= set(group) - set(kept)
    for row in doubtful:
        if row["name"] not in drop:
            continue
        out["junk"] += 1
        if may(apply_mode, "retire"):
            con.execute("UPDATE entities SET status='obsolete' WHERE id=?",
                        (row["id"],))
            instrument.log(con, "retired", run_id=run_id, task="second-look",
                           target_kind="entity", target_id=row["id"],
                           detail=f"never used as a name: {row['name']}")
        else:
            _propose(con, world_id, "entity", row["id"], "retire", "",
                     f"“{row['name']}” is never used as a name in the "
                     "manuscript, and a second look agreed", run_id)

    # AND THE TYPES, one call for everything still standing that is a
    # `concept`. The evidence each name needs is its own chapter, so they are
    # asked in groups that share one.
    by_text: dict = {}
    for row in doubtful:
        if row["type"] != "concept" or row["name"] in drop:
            continue
        if best[row["id"]]:
            by_text.setdefault(best[row["id"]], []).append(row)
    for n, (text, group) in enumerate(by_text.items(), start=1):
        if say:
            say(f"    typing {n} of {len(by_text)}: "
                + ", ".join(r["name"] for r in group[:5])
                + (" …" if len(group) > 5 else ""), runlog.HEADLINE)
        got = extract.judge_types(con, world_id, [r["name"] for r in group],
                                  model=model, provider=provider, res=res,
                                  run_id=run_id, say=say, text=text)
        for row in group:
            kind = got.get(row["name"])
            if not kind or kind == row["type"]:
                continue
            out["retyped"] += 1
            if may(apply_mode, "retype"):
                con.execute("UPDATE entities SET type=? WHERE id=?",
                            (kind, row["id"]))
            else:
                _propose(con, world_id, "entity", row["id"], "retype", kind,
                         "a second look at what this is", run_id)
    con.commit()
    if say:
        say(f"  entities: {out['looked']} looked at, {out['retyped']} retyped, "
            f"{out['junk']} never names at all", runlog.HEADLINE)
    return out


def job_facts(con, world_id: int, ids: list, *, apply_mode: str, model="",
              provider=None, run_id=None, say=None, selector="",
              **scopes) -> dict:
    """Duplicates, and claims whose citation never held.

    `consolidate.consolidate_entity` is the duplicate judge and it already
    files proposals rather than applying - so this is the pass that finally
    RUNS it over a selection, which nothing did.
    """
    from . import consolidate, extract
    out = {"entities": 0, "duplicates": 0, "unbacked": 0, "recited": 0}
    if not ids:
        return out
    # THIS JOB HAD NO RESOLUTION AT ALL, because until the unbacked half could
    # ask a question it never needed one: `consolidate` does its own routing
    # from the selector. The re-citation reads dials now, so it resolves like
    # every other job here.
    res = matrix.resolve(con, "extract", model=model, **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})
    for n, eid in enumerate(ids, start=1):
        name = (con.execute("SELECT name FROM entities WHERE id=?",
                            (eid,)).fetchone() or {"name": eid})["name"]
        try:
            # THE ENTITY'S OWN NAME, AS IT STARTS. This job judges one entity
            # at a time against every fact it holds, and each one can be a
            # call: silent, it is two minutes of nothing on his screen.
            # THE SELECTOR, NOT THE BARE MODEL. `consolidate` calls
            # `ai.call_json`, which does its OWN routing from the string it is
            # given - and a bare id with no provider prefix is routed to
            # whichever provider happens to serve the task, which is exactly
            # the misrouting `ai.resolve` was split out to stop. `call.ask`
            # paths take the provider object and want the bare id; this one
            # wants the selector the screen picked.
            got = consolidate.consolidate_entity(
                con, run_id, eid, selector or model, False,
                progress=(lambda m, w=name: say(f"      {w}: {m}"))
                if say else None,
                ask=True)
        except Exception as e:                                # noqa: BLE001
            if say:
                say(f"    duplicate judge unavailable for {name} "
                    f"({type(e).__name__})", runlog.PROBLEM)
            continue
        out["entities"] += 1
        out["duplicates"] += got.get("duplicates", 0)
        if say and (got.get("duplicates") or n % PROGRESS_EVERY == 0
                    or n == len(ids)):
            say(f"    {n} of {len(ids)} entities judged"
                + (f" — {name}: {got['duplicates']} duplicate group(s)"
                   if got.get("duplicates") else ""), runlog.HEADLINE)

    # A CLAIM WHOSE CITATION NEVER HELD. `unverified` says the model named a
    # sentence and the words disagree; the manuscript is re-read for that ONE
    # claim, which is the only place this pass touches the text.
    marks = ",".join("?" * len(ids))
    weak = [dict(r) for r in con.execute(
        f"SELECT f.id, f.statement, ct.sentence_id, s.source_id "
        f"FROM facts f JOIN citations ct ON ct.target_kind='fact' "
        f"AND ct.target_id=f.id JOIN sentences s ON s.id=ct.sentence_id "
        f"WHERE f.entity_id IN ({marks}) AND ct.cited_by='unverified' "
        f"AND s.source_kind='chapter' AND f.status != 'obsolete'", ids)]
    out["unbacked"] = len(weak)
    # THE MODEL READS FIRST, and this is the pass where that matters most.
    # `unverified` means the model named a sentence and the WORDS disagreed -
    # which is the case a reading settles and word overlap by definition
    # cannot. Repairing it by relocating on overlap was the lexical test
    # ruling on the one set of claims it had already failed to judge, and
    # filing the result as `lexical` said the words now agreed when what had
    # happened was that a different sentence's words agreed better.
    #
    # It costs a call each, so it is spent where the profile buys it. Where it
    # does not, the mechanical relocation stands exactly as before - an absent
    # check is an absent check, not a worse answer.
    ask = str(res.get("citation_check", "on")).lower() in ("on", "full")
    for w in weak:
        moved, how, sure = 0, "lexical", None
        if ask:
            pick, said = extract.judge_citation(
                con, w["source_id"], w["statement"], model=model,
                provider=provider, res=res, run_id=run_id, say=say,
                near=extract._idx_of(con, w["sentence_id"]))
            if pick:
                moved, how, sure = pick, "model", said
        if not moved:
            moved, _score = anchors.relocate(con, w["sentence_id"],
                                             w["statement"])
        if moved and moved != w["sentence_id"]:
            out["recited"] += 1
            con.execute("UPDATE citations SET sentence_id=?, cited_by=?, "
                        "certainty=? WHERE target_kind='fact' AND target_id=? "
                        "AND sentence_id=?",
                        (moved, how, sure, w["id"], w["sentence_id"]))
            confidence.apply(con, "fact", w["id"])
    con.commit()
    if say:
        say(f"  facts: {out['entities']} entities judged, "
            f"{out['duplicates']} duplicate group(s), {out['unbacked']} "
            f"unbacked claims, {out['recited']} re-cited", runlog.HEADLINE)
    return out


def job_links(con, world_id: int, ids: list, *, apply_mode: str, say=None,
              **kw) -> dict:
    """Relationships and events: the mechanical tidy, free, no calls.

    Deliberately the smallest job. Everything here is already written and
    already safe; what it lacked was a scoped moment to run in.
    """
    out = {"cross_type": 0, "merged": 0}
    # A REFILE, NOT A DELETION, since 2026-09-06: the pass retypes a tie the
    # table cannot place to `other`, keeping the row - reversible, so it no
    # longer waits on the destructive permission.
    if may(apply_mode, "retype"):
        out["cross_type"] = extraction.prune_cross_type_relationships(
            con, world_id)
    out["merged"] = extraction.consolidate_relationships(con, world_id)
    if say:
        say(f"  links: {out['merged']} relationship(s) merged, "
            f"{out['cross_type']} refiled as plain connections",
            runlog.HEADLINE)
    return out


def blind_spots(con: sqlite3.Connection, world_id: int, chapter_ids: list,
                cap: int = 200) -> list:
    """`[(chapter_id, entity_id, name)]` — a chapter read before it could know.

    THE ASYMMETRY THIS PASS EXISTS FOR. A scan reads forward: chapter 1 is read
    with an empty record and chapter 48 with the whole cast. Measured on his
    48-chapter run — chapter 1 was read knowing THREE entities of the eventual
    119, chapters 1-5 produced 100 facts against the last five chapters' 70,
    and **104 entity-mentions happened in chapters read before that entity
    existed**. The book's heaviest extraction ran under its worst conditions.

    The candidate set is exact and free: `mentions` says who appears in a
    chapter, `entities.created_at` says when the record learned them, and the
    chapter's earliest citation says when it was read. An entity created AFTER
    its chapter was read, and mentioned in it, is a name that chapter could not
    recognise.

    ORDERED BY HOW MUCH THE CHAPTER TALKS ABOUT IT, so a cap spends the calls
    where the loss is largest rather than on whatever sorts first.
    """
    if not chapter_ids:
        return []
    marks = ",".join("?" * len(chapter_ids))
    return [(r["chapter_id"], r["entity_id"], r["name"]) for r in con.execute(
        f"""SELECT m.chapter_id, m.entity_id, e.name, m.count
            FROM mentions m
            JOIN entities e ON e.id = m.entity_id
            JOIN chapters ch ON ch.id = m.chapter_id
            LEFT JOIN (SELECT s.source_id cid, MIN(ct.created_at) t
                  FROM citations ct JOIN sentences s ON s.id = ct.sentence_id
                  WHERE s.source_kind='chapter' GROUP BY s.source_id) r
              ON r.cid = m.chapter_id
            WHERE m.chapter_id IN ({marks})
              AND e.world_id = ? AND e.status != 'obsolete'
              AND e.created_at IS NOT NULL
              -- WHEN THIS CHAPTER WAS READ: its earliest citation, or failing
              -- that when its sentences were numbered. A chapter that yielded
              -- NOTHING has no citation to date itself by - and those are
              -- exactly the chapters this job is most interested in.
              AND e.created_at >= COALESCE(r.t, ch.sentences_built_at, 0)
              AND NOT EXISTS (SELECT 1 FROM facts f
                              JOIN citations c2 ON c2.target_kind='fact'
                                AND c2.target_id = f.id
                              JOIN sentences s2 ON s2.id = c2.sentence_id
                              WHERE f.entity_id = e.id
                                AND s2.source_id = m.chapter_id)
            ORDER BY m.count DESC LIMIT ?""",
        (*chapter_ids, world_id, cap))]


def job_backfill(con, world_id: int, ids: list, *, apply_mode: str, model="",
                 provider=None, run_id=None, say=None, **scopes) -> dict:
    """Ask the early chapters about the cast they had not met yet.

    NOT A RE-SCAN. The chapter has not changed; what changed is the RECORD, so
    the only new question is per (chapter, entity-it-did-not-know) pair - which
    is exactly the shape `extract.sweep_entities` already asks, with the
    chapter body and one name.

    Everything it proposes goes through the SAME DOOR as a first-pass claim:
    split, anchored, deduped, gated, scored. Nothing here has its own way in.
    """
    from . import extract, intake
    out = {"pairs": 0, "asked": 0, "facts": 0}
    pairs = blind_spots(con, world_id, ids)
    out["pairs"] = len(pairs)
    if not pairs:
        return out
    res = matrix.resolve(con, "extract", model=model, **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})
    by_chapter: dict = {}
    for chapter_id, _eid, name in pairs:
        by_chapter.setdefault(chapter_id, []).append(name)
    story = con.execute("SELECT id FROM stories WHERE world_id=? LIMIT 1",
                        (world_id,)).fetchone()
    for n, (chapter_id, names) in enumerate(by_chapter.items(), start=1):
        if say:
            o = (con.execute("SELECT ordinal FROM chapters WHERE id=?",
                             (chapter_id,)).fetchone() or {"ordinal": "?"})
            say(f"    chapter {o['ordinal']} ({n} of {len(by_chapter)}): "
                f"asking about {', '.join(names[:4])}"
                + (f" and {len(names) - 4} more" if len(names) > 4 else ""),
                runlog.HEADLINE)
        # THE BODY WITHOUT ITS ASKS, the same one the sweeps take: this brings
        # its own question and must not be arguing with another.
        body, _ = extract.build_prompt(con, "chapter", chapter_id, world_id,
                                       ("facts",), res=res, asks=False)
        got = extract.sweep_entities(
            con, world_id, chapter_id, names=names, prompt_body=body,
            model=model, provider=provider, res=res, run_id=run_id, say=say)
        out["asked"] += len(names)
        if not got:
            continue
        ids_of = extract._sentence_ids(con, "chapter", chapter_id)
        payload = []
        for it in got:
            eid = extract._entity_id(con, world_id, it.get("entity", ""))
            if not eid:
                continue
            for claim in extract._split_claims(it.get("entity", ""),
                                               it.get("statement", "")):
                payload.append({
                    "entity_id": eid, "statement": claim,
                    "chapter_id": chapter_id,
                    "sentence_id": ids_of.get(it.get("sentence")),
                    "stated": it.get("stated", True),
                    "trigger_mention": it.get("entity", "")})
        if payload:
            done = intake.take_facts(con, payload, res=res, run_id=run_id,
                                     task="second-look")
            out["facts"] += len(done.created)
    if say:
        say(f"  backfill: {out['pairs']} chapter/name pair(s) the chapter could "
            f"not have known, {out['facts']} fact(s) recovered", runlog.HEADLINE)
    return out


def job_windows(con, world_id: int, ids: list, *, apply_mode: str, run_id=None,
                say=None, **kw) -> dict:
    """Propose a debut and a retirement from where an entity is MENTIONED.

    FREE, NO CALLS, AND IT TURNS ON A WHOLE FAMILY OF EXISTING GUARDS. His
    record carries **zero** windows, so `intake.out_of_window`, the roster's
    "not yet in the story" label and the disambiguation cues that read a debut
    are all idle - machinery written, tested, and with nothing to act on.

    `mentions` already knows the first and last chapter each entity appears
    in. A DEBUT is proposed whenever the entity is absent from everything
    before it; a RETIREMENT only when a good stretch of book comes after the
    last mention and says nothing - a character can always walk back in, and
    proposing otherwise on a thin gap would fight the author rather than help.
    """
    out = {"looked": 0, "debut": 0, "retired": 0}
    if not ids:
        return out
    last_ord = con.execute(
        "SELECT MAX(c.ordinal) o FROM chapters c JOIN works w "
        "ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
        "WHERE s.world_id=? AND c.last_extracted_hash = c.content_hash",
        (world_id,)).fetchone()["o"] or 0
    marks = ",".join("?" * len(ids))
    for r in con.execute(
            f"""SELECT e.id, e.name, e.debut_chapter, e.retired_after_chapter,
                       MIN(c.ordinal) first_o, MAX(c.ordinal) last_o,
                       COUNT(*) n
                FROM entities e JOIN mentions m ON m.entity_id = e.id
                JOIN chapters c ON c.id = m.chapter_id
                WHERE e.id IN ({marks}) AND e.world_id = ?
                  AND e.status != 'obsolete'
                GROUP BY e.id HAVING n >= ?""",
            (*ids, world_id, WINDOW_MIN_CHAPTERS)):
        out["looked"] += 1
        first = con.execute(
            "SELECT c.id AS id FROM chapters c JOIN works w ON c.work_id=w.id "
            "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? AND "
            "c.ordinal=?", (world_id, r["first_o"])).fetchone()
        # SYMMETRIC WITH THE RETIREMENT RULE, and for the same reason. "First
        # mentioned in chapter 2" is trivially true of almost everyone - 58 of
        # 64 entities on his book - and a queue full of that is noise, not a
        # ruling. What is worth saying is that a name was ABSENT from a real
        # stretch of book before it arrived, which is what makes a debut a
        # guard rather than a restatement of the mention index.
        if first and not r["debut_chapter"] and r["first_o"] > WINDOW_SILENCE:
            out["debut"] += 1
            _window(con, world_id, r["id"], "debut_chapter", first["id"],
                    f"“{r['name']}” is first mentioned in chapter "
                    f"{r['first_o']} and nowhere before it",
                    apply_mode, run_id)
        if (not r["retired_after_chapter"]
                and last_ord - r["last_o"] >= WINDOW_SILENCE):
            last = con.execute(
                "SELECT c.id AS id FROM chapters c JOIN works w "
                "ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
                "WHERE s.world_id=? AND c.ordinal=?",
                (world_id, r["last_o"])).fetchone()
            if last:
                out["retired"] += 1
                _window(con, world_id, r["id"], "retired_after_chapter",
                        last["id"],
                        f"“{r['name']}” is not mentioned after chapter "
                        f"{r['last_o']}, with {last_ord - r['last_o']} "
                        "chapters read since", apply_mode, run_id)
    con.commit()
    if say:
        say(f"  windows: {out['debut']} debut(s) and {out['retired']} "
            f"retirement(s) from {out['looked']} entities", runlog.HEADLINE)
    return out


def _window(con, world_id, entity_id, column, chapter_id, reason, apply_mode,
            run_id):
    """Set or propose one end of an entity's active life."""
    if may(apply_mode, "window"):
        con.execute(f"UPDATE entities SET {column}=? WHERE id=?",
                    (chapter_id, entity_id))
        instrument.log(con, "window", run_id=run_id, task="second-look",
                       target_kind="entity", target_id=entity_id,
                       detail=reason)
    else:
        _propose(con, world_id, "entity", entity_id,
                 "debut" if column == "debut_chapter" else "retire_after",
                 chapter_id, reason, run_id)


ALIAS_PROMPT = """Some OTHER NAMES have been recorded for things in this
story. Each one is a claim that when the book says this, it means that entity.
Judge each, and say which of these it is:

  keep         a real other name for that entity: a nickname, a shortening, a
               title with the name, a rename the book itself makes
  situational  a form of address or an epithet that means them only in
               context - "Dad", "my liege", "the captain". Real, but it must
               never be counted as a plain mention of them
  misspelling  the same name spelled or transcribed differently - a typo, a
               mishearing, a character stumbling over it
  other        this names something or someone ELSE. Say which in `belongs_to`
  drop         never a name at all: a description, a passing phrase, junk

Each entry gives the entity, the recorded name, what a mechanical scan
noticed, and sentences the book uses it in. The notes are evidence, not
answers.

--- RECORDED NAMES ---
{listing}
"""

ALIAS_SCHEMA = {
    "type": "object",
    "properties": {"aliases": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "verdict": {"type": "string",
                        "enum": ["keep", "situational", "misspelling",
                                 "other", "drop"]},
            "belongs_to": {"type": "string"},
            "why": {"type": "string"}},
        "required": ["id", "verdict"]}}},
    "required": ["aliases"]}

# How alike two names must be before a difference reads as a spelling of the
# same thing rather than a different thing. Placeholder.
MISSPELL_RATIO = 0.78
# A name longer than this many words is a phrase - "the first good man I meet".
ALIAS_MAX_WORDS = 3
# How many aliases ride in one call.
ALIAS_BATCH = 12


def alias_cues(con, world_id: int, row) -> tuple:
    """`(cues, suspect)` — what a mechanical scan notices about one alias.

    EVERY ONE OF THESE IS A REAL CATEGORY FROM HIS OWN RECORD, which is where
    the list came from rather than from imagination:

        Utarou Nishimura ← "Aunty Julia"      names somebody else entirely
        Utarou Nishimura ← "Uteabrhlgho"      a character stumbling over it
        Henrek ← "the first good man I meet"  a description, not a name
        Ghaeltifts ← "knife ear" (always)     an epithet marked as reliable
        Twolia ← "Threelia"                   her SISTER

    `suspect` is the entity a mechanical scan thinks the alias really names,
    for the model to confirm or reject - never applied on the cue alone.
    """
    import difflib
    alias = (row["alias"] or "").strip()
    name = (row["name"] or "").strip()
    cues, suspect = [], None

    for other in con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND id != ? AND "
            "status != 'obsolete'", (world_id, row["entity_id"])):
        low = (other["name"] or "").strip().lower()
        if low and (low == alias.lower() or f" {low}" in f" {alias.lower()}"):
            suspect = other["name"]
            cues.append(f"“{other['name']}” is an entity in its own right")
            break

    ratio = difflib.SequenceMatcher(None, alias.lower(), name.lower()).ratio()
    if alias.lower() != name.lower() and ratio >= MISSPELL_RATIO:
        cues.append(f"spelled {int(ratio * 100)}% like the entity's own name")
    if len(alias.split()) > ALIAS_MAX_WORDS:
        cues.append(f"{len(alias.split())} words - a phrase, not a name")
    if alias[:1].islower():
        cues.append("the record never capitalises it")
    if alias.lower().startswith(("the ", "my ", "your ", "a ", "an ")):
        cues.append("opens with an article or a possessive, like an address")
    if (row["confidence"] or 0) < 0.1:
        cues.append("the book almost never uses it")
    if row["scope"] == "always" and (
            alias.lower().startswith(("the ", "my ", "your "))
            or len(alias.split()) > ALIAS_MAX_WORDS):
        cues.append("recorded as ALWAYS meaning them, which counts it as a "
                    "plain mention")
    return cues, suspect


def job_aliases(con, world_id: int, ids: list, *, apply_mode: str, model="",
                provider=None, run_id=None, say=None, **scopes) -> dict:
    """Interrogate the other names on the record. His ask, 2026-08-31.

    THE VERDICTS MAP ONTO MACHINERY THAT ALREADY EXISTS - `aliases.scope`,
    `aliases.misspelling`, the entity a row hangs off - so nothing here
    invents a new way to be wrong. `keep` writes nothing at all.
    """
    from . import extract, intake
    out = {"looked": 0, "asked": 0, "situational": 0, "misspelling": 0,
           "reassigned": 0, "dropped": 0, "kept": 0}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    rows = [dict(r) for r in con.execute(
        f"SELECT a.id, a.alias, a.scope, a.misspelling, a.confidence, "
        f"a.entity_id, e.name FROM aliases a JOIN entities e "
        f"ON e.id = a.entity_id WHERE a.entity_id IN ({marks}) "
        f"AND e.status != 'obsolete' ORDER BY a.id", ids)]
    out["looked"] = len(rows)
    if not rows:
        return out
    res = matrix.resolve(con, "extract", model=model, **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})

    # A PLURAL IS MECHANICALLY CERTAIN and never costs a call - the same
    # exemption `_absorbs` makes at the door.
    def plural(a, n):
        a, n = a.lower(), n.lower()
        return a in (n + "s", n + "es") or n in (a + "s", a + "es")

    ask = [r for r in rows if not plural(r["alias"], r["name"])]
    out["kept"] = len(rows) - len(ask)

    for i in range(0, len(ask), ALIAS_BATCH):
        batch = ask[i:i + ALIAS_BATCH]
        if say:
            say(f"    names {i + 1}-{i + len(batch)} of {len(ask)}: "
                + ", ".join(f"“{r['alias']}”" for r in batch[:5])
                + (" …" if len(batch) > 5 else ""), runlog.HEADLINE)
        blocks, suspects = [], {}
        for r in batch:
            cues, suspect = alias_cues(con, world_id, r)
            if suspect:
                suspects[r["id"]] = suspect
            block = [f"  [{r['id']}] “{r['alias']}” recorded as another name "
                     f"for “{r['name']}” ({r['scope']})"]
            # THE CHAPTERS THE ALIAS IS IN, not the chapter the ENTITY is
            # busiest in. Those are different books for exactly the aliases
            # this pass exists to catch: "Uteabrhlgho" is a character
            # stumbling over a name ONCE, in a chapter Utarou may barely
            # appear in, so searching his busiest chapter for it found
            # nothing and the model ruled on Python's cues alone.
            # NARROWED IN SQL FIRST. `type_evidence` runs a dozen regexes
            # over whatever it is handed, and the first version of this walked
            # every chapter in the book for every alias - 48 chapters by 43
            # aliases, on his world, to find two lines. `LIKE` is a single
            # indexless scan SQLite does in C, and it is exact enough for a
            # shortlist: what it lets through, the regex then judges.
            examples = []
            for ch in con.execute(
                    "SELECT c.text FROM chapters c JOIN works w "
                    "ON c.work_id=w.id JOIN stories st ON w.story_id=st.id "
                    "WHERE st.world_id=? AND c.text LIKE ? "
                    "ORDER BY c.ordinal LIMIT 4",
                    (world_id, f"%{r['alias']}%")):
                _cues, got = extract.type_evidence(ch["text"] or "",
                                                   r["alias"], limit=2)
                examples.extend(got)
                if len(examples) >= 2:
                    break
            if not examples:
                # Nothing anywhere uses it, which is itself the answer to
                # "is this a name" - and the model should be told so rather
                # than shown an empty space that reads as no evidence either
                # way.
                block.append("        seen: nowhere in the manuscript")
            for line in examples[:2]:
                block.append(f"        seen: {line}")
            if cues:
                block.append("        Python noticed: " + "; ".join(cues))
            blocks.append(NL.join(block))
        # No shape example in the template (2026-09-06): `call.ask` appends
        # the rendered shape only where no grammar constrains the reply.
        prompt = ALIAS_PROMPT.format(listing=NL.join(blocks))
        out["asked"] += len(batch)
        try:
            parsed, _r, _u = call.ask(con, "entity-check", prompt,
                                      schema=ALIAS_SCHEMA, model=model,
                                      provider=provider, run_id=run_id,
                                      res=res)
        except Exception as e:                                # noqa: BLE001
            if say:
                say(f"    alias check unavailable ({type(e).__name__}); these "
                    "stand as they are", runlog.PROBLEM)
            continue
        known = {r["id"]: r for r in batch}
        for item in parsed.get("aliases") or []:
            row = known.get(item.get("id"))
            if not row:
                continue        # a verdict on something nobody asked about
            _apply_alias(con, world_id, row, item, suspects.get(row["id"]),
                         apply_mode, run_id, out)
    con.commit()
    if say:
        say(f"  aliases: {out['looked']} looked at, {out['situational']} made "
            f"situational, {out['misspelling']} marked misspellings, "
            f"{out['reassigned']} reassigned, {out['dropped']} dropped",
            runlog.HEADLINE)
    return out


def _apply_alias(con, world_id, row, item, suspect, apply_mode, run_id, out):
    """One verdict, applied or filed. The verdicts are the app's own actions."""
    verdict = (item.get("verdict") or "keep").strip().lower()
    why = (item.get("why") or "").strip()[:200]
    if verdict == "situational":
        out["situational"] += 1
        if may(apply_mode, "scope"):
            con.execute("UPDATE aliases SET scope='situational' WHERE id=?",
                        (row["id"],))
        else:
            _propose(con, world_id, "alias", row["id"], "situational", "",
                     why or "means them only in context", run_id)
    elif verdict == "misspelling":
        out["misspelling"] += 1
        if may(apply_mode, "misspell"):
            con.execute("UPDATE aliases SET misspelling=1 WHERE id=?",
                        (row["id"],))
        else:
            _propose(con, world_id, "alias", row["id"], "misspelling", "",
                     why or "the same name, spelled differently", run_id)
    elif verdict == "other":
        # WHERE IT REALLY BELONGS IS THE MODEL'S TO SAY, and only the model's.
        # The mechanical suspect looked like a fallback and is not safe as
        # one: on his own record it nominated `Mountain Keep` for "Sir Utarou
        # of the Mountain Keep" and `Wyvern` for "Rhinoplasty the Baby
        # Wyvern" - both titles that CONTAIN a place or a species, neither
        # naming it. The cue is worth showing and worthless as a verdict, so
        # an `other` with no `belongs_to` is a row to remove, not to move.
        target = (item.get("belongs_to") or "").strip()
        dest = con.execute(
            "SELECT id FROM entities WHERE world_id=? AND name=? COLLATE "
            "NOCASE AND status != 'obsolete'", (world_id, target)).fetchone() \
            if target else None
        if dest and dest["id"] != row["entity_id"]:
            out["reassigned"] += 1
            if may(apply_mode, "reassign"):
                con.execute("UPDATE OR IGNORE aliases SET entity_id=? "
                            "WHERE id=?", (dest["id"], row["id"]))
            else:
                _propose(con, world_id, "alias", row["id"], "reassign",
                         dest["id"], why or f"names “{target}”, not "
                         f"“{row['name']}”", run_id)
        else:
            _drop_alias(con, world_id, row, why or "names something else "
                        "this world does not record", apply_mode, run_id, out)
    elif verdict == "drop":
        _drop_alias(con, world_id, row, why or "never a name at all",
                    apply_mode, run_id, out)
    else:
        out["kept"] += 1


def _drop_alias(con, world_id, row, why, apply_mode, run_id, out):
    """Take a name off the record.

    DELETION, NOT `obsolete`, and that is a finding rather than a choice:
    `aliases` carries the shared lifecycle block, and **not one of the 41
    queries that read the table filters on `status`**. A retired alias would
    still show on the entity page, still steer extraction and still count
    towards mentions - so retiring one is not a smaller version of removing
    it, it is a no-op wearing the word. Until those readers learn the
    lifecycle, removing means removing, and that is destructive.
    """
    out["dropped"] += 1
    if may(apply_mode, "delete"):
        con.execute("DELETE FROM aliases WHERE id=?", (row["id"],))
        instrument.log(con, "dropped", run_id=run_id, task="second-look",
                       target_kind="alias", target_id=row["id"],
                       detail=f"“{row['alias']}” - {why}")
    else:
        _propose(con, world_id, "alias", row["id"], "drop", "", why, run_id)


def job_durability(con, world_id: int, ids: list, *, apply_mode: str,
                   model="", provider=None, run_id=None, say=None,
                   **scopes) -> dict:
    """Facts that read like moments, over the record that already exists.

    The door's durability check (2026-09-04) only guards what arrives; this
    is the same shape run backwards over what is already filed - his 725-fact
    record held "Henrek knocked Joelson out cold with a chair" and "Barney
    exited a building" as standing truths, and nothing was ever going to ask
    about them again. Cues nominate for free, one batched question rules, and
    a `momentary` verdict is refiled where the profile lets the pass act
    (`fact_durability: refile`, within `apply`) and PROPOSED everywhere else.
    His press is the buy: the pass runs whatever `fact_durability` says,
    because the dial gates the scan's own spending, not a button he chose.
    """
    from . import extract, nlp, review
    out = {"looked": 0, "asked": 0, "moments": 0, "refiled": 0, "queued": 0}
    if not ids:
        return out
    res = matrix.resolve(con, "durability-check", model=model, **{
        k: v for k, v in scopes.items() if k in ("run", "profile", "backend")})
    marks = ",".join("?" * len(ids))
    rows = con.execute(
        f"SELECT f.*, ct.sentence_id, s.source_id AS chapter_id "
        f"FROM facts f "
        f"LEFT JOIN citations ct ON ct.target_kind='fact' "
        f"AND ct.target_id=f.id AND ct.is_primary=1 "
        f"LEFT JOIN sentences s ON s.id=ct.sentence_id "
        f"AND s.source_kind='chapter' "
        f"WHERE f.entity_id IN ({marks}) AND f.origin='ai' "
        f"AND f.status != 'obsolete' AND f.waived='' "
        # Already waiting on him is already answered; asking again would put
        # the same claim in the queue twice.
        f"AND NOT EXISTS (SELECT 1 FROM proposals p WHERE "
        f"p.target_kind='fact' AND p.target_id=f.id AND p.action='refile' "
        f"AND p.status='pending')", ids).fetchall()
    out["looked"] = len(rows)
    echoes: dict = {}
    nominated: list = []          # (row, cues)
    for r in rows:
        cues = nlp.durability_cues(r["statement"] or "")
        ch = r["chapter_id"]
        if ch:
            if ch not in echoes:
                echoes[ch] = extract._event_echoes(con, ch)
            if echoes[ch]:
                sk = nlp.sketch(r["statement"] or "")
                best = max((nlp.similarity(sk, esk)
                            for _eid, esk in echoes[ch]), default=0.0)
                if best >= extract.EVENT_ECHO:
                    cues.append("this chapter already records it as an event")
        if cues:
            nominated.append((r, cues))
    out["asked"] = len(nominated)
    if not nominated:
        if say:
            say("  durability: nothing on the record reads like a moment",
                runlog.HEADLINE)
        return out
    if say:
        say(f"  durability: {len(nominated)} of {len(rows)} facts read "
            "like moments - asking", runlog.HEADLINE)
    verdicts = extract.judge_durability(
        con, [{"claim": r["statement"], "sentence_id": r["sentence_id"]}
              for r, _c in nominated],
        model=model, provider=provider, res=res, run_id=run_id, say=say)
    auto = (str(res.get("fact_durability", "off")).lower() == "refile"
            and may(apply_mode, "refile"))
    for (r, cues), verdict in zip(nominated, verdicts):
        if verdict != "momentary":
            continue
        out["moments"] += 1
        # A ROW HE PROTECTED IS HIS TO RULE, whatever the dial says: the
        # machine path retires the fact, and `no-destroy` exists precisely
        # to make that need a fresh ruling.
        if auto and db_next.may_destroy(r):
            got = review.refile_fact(con, r["id"], world_id=world_id,
                                     by="model", run_id=run_id)
            if not got.get("error"):
                out["refiled"] += 1
                instrument.log(con, "refiled", run_id=run_id,
                               task="durability-check", target_kind="fact",
                               target_id=r["id"],
                               detail=f"{'; '.join(cues)} | {r['statement']!r:.160}")
                continue
        _propose(con, world_id, "fact", r["id"], "refile", "",
                 f"a moment, not a lasting truth: {'; '.join(cues)}", run_id)
        out["queued"] += 1
    con.commit()
    if say:
        say(f"  durability: {out['moments']} moment(s) found - "
            f"{out['refiled']} refiled as events, {out['queued']} queued "
            "for your ruling", runlog.HEADLINE)
    return out


def _propose(con, world_id, kind, target_id, action, proposed, reason, run_id):
    con.execute(
        "INSERT INTO proposals (world_id, target_kind, target_id, action, "
        "proposed, reason, run_id, status, created_at) "
        "VALUES (?,?,?,?,?,?,?,'pending',?)",
        (world_id, kind, target_id, action, str(proposed), reason, run_id,
         db_next.now()))


RUNNERS = {"threads": job_threads, "entities": job_entities,
           "facts": job_facts, "links": job_links,
           "backfill": job_backfill, "windows": job_windows,
           "aliases": job_aliases, "durability": job_durability}
TARGET_OF = {"threads": "threads", "entities": "entities",
             "facts": "entities", "links": "entities",
             "backfill": "chapters", "windows": "entities",
             "aliases": "entities", "durability": "entities"}


def preflight(con: sqlite3.Connection, world_id: int, *, overrides=None,
              chapter_ids=None, entity_ids=None, **scopes) -> dict:
    """What this pass would do, before it spends anything."""
    d = dials(con, world_id, overrides=overrides, **scopes)
    t = targets(con, world_id, d["scope"], chapter_ids=chapter_ids,
                entity_ids=entity_ids, bar=d["bar"])
    return {**d, "counts": {k: len(v) for k, v in t.items()}}


def run(con: sqlite3.Connection, world_id: int, *, model: str = "",
        provider=None, overrides=None, chapter_ids=None, entity_ids=None,
        run_id: int | None = None, progress=None, stop=None, on_job=None,
        selector: str = "", **scopes) -> dict:
    """The second look. Returns what each job did."""
    def say(msg: str, level: str = runlog.DETAIL) -> None:
        if progress:
            progress(msg, level)

    d = dials(con, world_id, overrides=overrides, **scopes)
    t = targets(con, world_id, d["scope"], chapter_ids=chapter_ids,
                entity_ids=entity_ids, bar=d["bar"])
    say(f"Second look · {', '.join(d['jobs']) or 'nothing'} · "
        f"{d['apply']} · {d['scope']}: {len(t['entities'])} entities, "
        f"{len(t['threads'])} threads, {len(t['chapters'])} chapters.",
        runlog.HEADLINE)
    out = {"dials": d, "counts": {k: len(v) for k, v in t.items()}, "jobs": {}}
    for n, name in enumerate(d["jobs"], start=1):
        if stop is not None and stop.is_set():
            out["stopped"] = True
            say("Stopped between jobs — the record is consistent.",
                runlog.HEADLINE)
            break
        # SAY WHAT IS STARTING, BEFORE IT STARTS. A job that speaks only when
        # it finishes says nothing for minutes: `facts` judges every entity in
        # scope one at a time, and on his run that was two minutes of a blank
        # screen. The scan learned this the same way - "0 of 1 done" for two
        # minutes tells him nothing about where the time went.
        target = t[TARGET_OF[name]]
        started = time.time()
        say(f"{name} ({n} of {len(d['jobs'])}) — starting on "
            f"{len(target)} {TARGET_OF[name]}", runlog.HEADLINE)
        if on_job:
            on_job(name, n - 1, len(d["jobs"]))
        try:
            out["jobs"][name] = RUNNERS[name](
                con, world_id, target, apply_mode=d["apply"],
                model=model, provider=provider, run_id=run_id, say=say,
                **({"selector": selector} if name == "facts" else {}),
                **scopes)
            say(f"{name} — done in {time.time() - started:.0f}s",
                runlog.HEADLINE)
        except Exception as e:                                # noqa: BLE001
            say(f"  {name} did not run ({type(e).__name__}: {str(e)[:120]})",
                runlog.PROBLEM)
            out["jobs"][name] = {"failed": f"{type(e).__name__}"}
        if on_job:
            on_job(name, n, len(d["jobs"]))
    # THE SCORES MOVE WHEN THE EVIDENCE DOES, so they are refreshed here
    # rather than left stale for the queue to render.
    confidence.refresh_derived(con, world_id)
    say("Second look finished.", runlog.HEADLINE)
    return out
