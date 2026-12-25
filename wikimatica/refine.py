"""Refine: going back over what the record already holds.

His ask, 2026-09-01: *"reimplement refine (or a new version of it) to sort out
many of the facts these characters have gathered that I want to double check,
clarify, make more accurate"*. Plan §18.

THIS MODULE IS THE UMBRELLA, not a second implementation of anything. Every
stage a run performs already exists -- the focused re-read and ownership in
`extraction`, the judging jobs in `secondlook`, the citation work in `anchors`,
the wording call in `consolidate`. What did not exist is a way to point them at
a selection HE chose, in one run, with one quote and one log.

**The unify rule is in force: every feature ports, nothing retires by having
its function removed.** `secondlook` becomes Refine's judge mode (§18.3); it
does not lose a job on the way.

R1 (this file, so far): SCOPE. The four selectors, combining, resolving to the
same `{chapters, entities, threads}` every job already takes -- so no job ever
learns how the selection was made. That contract is `secondlook.targets()`'s
and it is kept deliberately.
"""
from __future__ import annotations

import sqlite3

from . import confidence, secondlook

# The four ways he can say what a run is about (his ruling, 2026-09-01: all
# four ship, and they COMBINE). They answer different questions -- "this
# character", "everything doubtful", "this stretch of book", "whatever went
# wrong" -- so a run is their union rather than a choice between them.
SELECTORS = ("entities", "doubtful", "chapters", "flagged")

DOUBT_BAR = 0.60
"""Below this a fact counts as doubtful for `by_doubt`. It is `confidence`'s
"probably real" floor, so the selector and the band a writer reads agree by
construction rather than by coincidence. A PLACEHOLDER like the rest of the
numbers; phase 11 sets it."""


def by_doubt(con: sqlite3.Connection, world_id: int,
             bar: float = DOUBT_BAR) -> dict:
    """Everything the record is not sure about.

    WIDER THAN `below_bar`, deliberately. `secondlook.targets("below_bar")`
    looks only at `confidence`, and the rows he means are wider than that:

      * scored below the bar -- the ordinary case
      * **still provisional** -- nobody has ruled on it, whatever it scored
      * **cited `unverified`** -- §10.12d: a citation nothing checked, which is
        not the same as a citation that failed, and which scores perfectly well
        because the words happen to line up
      * **carrying a `waived` reason** -- `weak_facts: hold` let it in for a
        human eye, and this is that eye arriving

    Returns entity and thread ids, because that is what the jobs take.
    """
    ents = {r["id"] for r in con.execute(
        "SELECT DISTINCT e.id FROM entities e JOIN facts f ON f.entity_id=e.id "
        "WHERE e.world_id=? AND e.status != 'obsolete' "
        "AND f.status != 'obsolete' AND ("
        "  COALESCE(f.confidence, 0) < ?"
        "  OR f.status = 'provisional'"
        "  OR (f.waived IS NOT NULL AND f.waived != '')"
        "  OR EXISTS (SELECT 1 FROM citations c WHERE c.target_kind='fact' "
        "             AND c.target_id=f.id AND c.cited_by='unverified')"
        ")", (world_id, bar))}
    threads = {r["id"] for r in con.execute(
        "SELECT t.id FROM threads t JOIN stories s ON t.story_id=s.id "
        "WHERE s.world_id=? AND t.status != 'obsolete' "
        "AND (COALESCE(t.confidence, 0) < ? OR t.status = 'provisional')",
        (world_id, bar))}
    return {"entities": sorted(ents), "threads": sorted(threads),
            "chapters": []}


def by_flagged(con: sqlite3.Connection, world_id: int,
               limit: int = 400) -> dict:
    """What the INSTRUMENT already said was trouble.

    `secondlook.troubled()` has always computed this and **nothing outside a
    job has ever read it** (§4.10b listed 312 held, 150 composite, 138 refused,
    45 collisions, 12 misfiled on one run, each naming the row it happened to).
    Every pass re-derived its own shortlist instead. This is the selector that
    finally reads it.
    """
    ents, threads = set(), set()
    # `troubled` returns bare target ids, newest first, per kind.
    for tid in secondlook.troubled(con, world_id, "entity", limit=limit):
        ents.add(tid)
    for tid in secondlook.troubled(con, world_id, "thread", limit=limit):
        threads.add(tid)
    fact_ids = secondlook.troubled(con, world_id, "fact", limit=limit)
    if fact_ids:
        marks = ",".join("?" * len(fact_ids))
        # A troubled FACT scopes the run to the entity that carries it: the
        # jobs work on entities, and the fact is what made it doubtful.
        for r in con.execute(
                "SELECT DISTINCT entity_id FROM facts WHERE id IN (%s) "
                "AND entity_id IS NOT NULL" % marks, list(fact_ids)):
            ents.add(r["entity_id"])
    # Only what is still there. The instrument records what HAPPENED, so it
    # names rows a later ruling has since removed, and a run must not be
    # scoped to ghosts.
    if ents:
        marks = ",".join("?" * len(ents))
        ents = {r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND status != 'obsolete' "
            "AND id IN (%s)" % marks, [world_id] + sorted(ents))}
    return {"entities": sorted(ents), "threads": sorted(threads),
            "chapters": []}


def by_chapters(con: sqlite3.Connection, world_id: int,
                first: int | None = None, last: int | None = None,
                chapter_ids=None) -> dict:
    """A stretch of book, by ORDINAL -- which is what he reads by. Ids are
    accepted too, for a caller that already has them."""
    if chapter_ids:
        ids = list(chapter_ids)
    else:
        sql = ("SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
               "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?")
        args = [world_id]
        if first is not None:
            sql += " AND c.ordinal >= ?"
            args.append(first)
        if last is not None:
            sql += " AND c.ordinal <= ?"
            args.append(last)
        ids = [r["id"] for r in con.execute(sql + " ORDER BY w.ord, c.ordinal",
                                            args)]
    return {"chapters": ids, "entities": [], "threads": []}


def scope(con: sqlite3.Connection, world_id: int, *,
          entities=None, doubtful: bool = False, flagged: bool = False,
          first: int | None = None, last: int | None = None,
          chapter_ids=None, bar: float = DOUBT_BAR) -> dict:
    """The four selectors, combined, as the three lists every job takes.

    THE UNION, not a choice. He picked all four on 2026-09-01, and they cut the
    record along different axes -- a character, a doubt, a stretch of book, a
    thing that went wrong. Asking him to pick one would mean running Refine
    four times to cover what he meant once.

    An EMPTY selection is not "everything". `secondlook.targets` falls back to
    the whole world when nothing was chosen, which is right for a sweep and
    wrong here: Refine re-reads the manuscript, and a mis-click that means "the
    entire book on a local model" is a mis-click that costs hours. The caller
    is told it selected nothing and asks him.
    """
    out = {"chapters": set(), "entities": set(), "threads": set()}
    used = []

    def merge(part, name):
        used.append(name)
        for k in out:
            out[k] |= set(part.get(k) or [])

    if entities:
        merge({"entities": list(entities)}, "entities")
    if doubtful:
        merge(by_doubt(con, world_id, bar), "doubtful")
    if flagged:
        merge(by_flagged(con, world_id), "flagged")
    if chapter_ids or first is not None or last is not None:
        merge(by_chapters(con, world_id, first, last, chapter_ids), "chapters")

    # Threads follow the selection when it did not name any, exactly as
    # `secondlook.targets` does -- one rule for what a thread belongs to.
    if out["chapters"] and not out["threads"]:
        marks = ",".join("?" * len(out["chapters"]))
        out["threads"] = {r["id"] for r in con.execute(
            "SELECT t.id FROM threads t JOIN stories s ON t.story_id=s.id "
            "WHERE s.world_id=? AND t.status != 'obsolete' AND "
            "(t.planted_chapter IN (%s) OR t.planted_chapter IS NULL)" % marks,
            (world_id, *out["chapters"]))}

    return {"chapters": sorted(out["chapters"]),
            "entities": sorted(out["entities"]),
            "threads": sorted(out["threads"]),
            "selectors": used,
            "empty": not any(out.values())}


def chapters_for(con: sqlite3.Connection, entity_ids: list,
                 cap: int = 0) -> list:
    """The chapters a re-read would actually read for these entities.

    A protagonist appears everywhere, so the legacy screen defaulted to the N
    densest chapters rather than the whole book -- that judgement is kept,
    because it is the difference between a refine and a rescan.
    """
    if not entity_ids:
        return []
    marks = ",".join("?" * len(entity_ids))
    rows = con.execute(
        "SELECT chapter_id, SUM(count) n FROM mentions "
        "WHERE entity_id IN (%s) AND chapter_id IS NOT NULL "
        "GROUP BY chapter_id ORDER BY n DESC" % marks, list(entity_ids)
    ).fetchall()
    ids = [r["chapter_id"] for r in rows]
    return ids[:cap] if cap else ids


def summarise(con: sqlite3.Connection, world_id: int, sel: dict) -> dict:
    """What a selection amounts to, for the launcher to show BEFORE it spends.

    A long job narrates as it starts, and a run he cannot price is a run he
    cannot refuse."""
    facts = 0
    if sel["entities"]:
        marks = ",".join("?" * len(sel["entities"]))
        facts = con.execute(
            "SELECT COUNT(*) n FROM facts WHERE status != 'obsolete' "
            "AND entity_id IN (%s)" % marks, sel["entities"]).fetchone()["n"]
    return {"entities": len(sel["entities"]),
            "chapters": len(sel["chapters"]),
            "threads": len(sel["threads"]),
            "facts": facts,
            "selectors": sel.get("selectors", []),
            "empty": sel.get("empty", False)}


def band_of(value) -> str:
    """The words a writer reads, from the one place that defines them."""
    return confidence.band(value)


# ---------------------------------------------------------------- the run

MODES = ("reread", "judge", "audit")
AUTHORITY = ("queue", "reversible", "all")

REREAD_CAP = 15
"""How many chapters a re-read reads per entity, densest first. A protagonist
appears everywhere; without a cap a refine IS a rescan, which is the legacy
screen's own judgement and it is kept."""


def worth_rereading(con: sqlite3.Connection, entity_ids: list,
                    chapter_ids: list, force: bool = False) -> list:
    """Which (chapter, entity) pairs a re-read should actually ask about.

    HIS RULING, 2026-09-01: **skip a chapter whose text has not changed, by
    default.** A repeat run then costs almost nothing, which is what makes
    "refine it again" a reasonable thing to press.

    With one exception, and it is the difference between this and a no-op: a
    chapter that has never yielded ANYTHING for this entity is still worth
    asking, unchanged or not. That is the blind-spot case (§4.10b) -- chapter 1
    was read knowing three entities of an eventual 119, so it is unchanged and
    still has plenty to say about the cast it had not met.

    `force` is the escape hatch for "re-read it, I think it got this wrong",
    which the default would otherwise turn into nothing happening.
    """
    if not entity_ids or not chapter_ids:
        return []
    marks = ",".join("?" * len(chapter_ids))
    changed = {r["id"] for r in con.execute(
        "SELECT id FROM chapters WHERE id IN (%s) AND "
        "(last_extracted_hash IS NULL OR last_extracted_hash = '' "
        " OR content_hash IS NULL OR content_hash != last_extracted_hash)"
        % marks, list(chapter_ids))}
    out = []
    for eid in entity_ids:
        row = con.execute("SELECT name FROM entities WHERE id=?",
                          (eid,)).fetchone()
        if not row:
            continue
        yielded = {r["cid"] for r in con.execute(
            "SELECT DISTINCT s.source_id AS cid FROM citations c "
            "JOIN sentences s ON s.id=c.sentence_id "
            "JOIN facts f ON f.id=c.target_id AND c.target_kind='fact' "
            "WHERE f.entity_id=? AND s.source_kind='chapter'", (eid,))}
        for cid in chapter_ids:
            if force or cid in changed or cid not in yielded:
                out.append((cid, eid, row["name"]))
    return out


def plan(con: sqlite3.Connection, world_id: int, sel: dict, *,
         mode=("reread",), authority: str = "", profile: str = "",
         force: bool = False, cap: int = REREAD_CAP) -> dict:
    """What a run would do, and what it would spend, BEFORE it spends it.

    A run he cannot price is a run he cannot refuse, and the re-read is the
    expensive half -- one call per (chapter, entity) pair.
    """
    modes = [m for m in mode if m in MODES] or ["reread"]
    if not authority:
        authority = secondlook.dials(con, world_id, profile=profile)["apply"]
    if authority not in AUTHORITY:
        authority = "queue"
    chapters = sel["chapters"] or chapters_for(con, sel["entities"], cap=cap)
    pairs = (worth_rereading(con, sel["entities"], chapters, force)
             if "reread" in modes else [])
    # The judge half is priced the way `secondlook` prices itself: per doubtful
    # ROW, because it reads the record and asks only where a judgement is
    # genuinely needed.
    judged = (len(sel["entities"]) + len(sel["threads"])) if "judge" in modes else 0
    return {"modes": modes, "authority": authority, "force": force,
            "chapters": chapters, "pairs": pairs,
            "calls": len(pairs) + judged,
            "reread_calls": len(pairs), "judge_calls": judged,
            "skipped": (len(sel["entities"]) * len(chapters)) - len(pairs)
            if "reread" in modes else 0,
            "selection": summarise(con, world_id, sel)}


def run(con: sqlite3.Connection, world_id: int, sel: dict, *,
        mode=("reread",), authority: str = "", model: str = "",
        provider=None, selector: str = "", profile: str = "",
        force: bool = False, cap: int = REREAD_CAP, run_id=None,
        progress=None, stop=None, on_job=None, overrides=None) -> dict:
    """A refine run. Re-read, judge, or both — his ruling 1 makes re-read the
    default and ruling 4 makes judging a MODE of this rather than a second
    door.

    Narrates as each stage STARTS. A long job that speaks only when it finishes
    says nothing for minutes, which `secondlook` and the scan each had to learn
    separately, and a progress marker has to be a HEADLINE or the simple view
    stays as blank as the silence it was meant to fix.
    """
    from . import extract, intake, matrix, runlog

    def say(msg: str, level: str = runlog.DETAIL) -> None:
        if progress:
            progress(msg, level)

    p = plan(con, world_id, sel, mode=mode, authority=authority,
             profile=profile, force=force, cap=cap)
    out = {"plan": {k: v for k, v in p.items() if k != "pairs"},
           "reread": {}, "judge": {}}
    say("Refine · %s · %s · %d entities, %d chapters — %d call(s)"
        % (" + ".join(p["modes"]), p["authority"],
           p["selection"]["entities"], len(p["chapters"]), p["calls"]),
        runlog.HEADLINE)
    if p["skipped"]:
        # NO SILENT CAPS. A run that quietly did a tenth of what he asked for
        # reads as a run that found nothing.
        say("%d chapter-entity pair(s) skipped: unchanged since they were last "
            "read, and already yielding facts. Tick 'read them anyway' to "
            "force." % p["skipped"], runlog.HEADLINE)

    if "reread" in p["modes"] and p["pairs"]:
        out["reread"] = _reread(con, world_id, p, model=model,
                                provider=provider, run_id=run_id, say=say,
                                stop=stop, profile=profile)

    if "reread" in p["modes"] and not (stop is not None and stop.is_set()):
        out["sorted"] = _sort_out(con, world_id, {**p, "entities": sel["entities"]},
                                  model=model, run_id=run_id, say=say,
                                  stop=stop, overridden=False)

    if "audit" in p["modes"] and not (stop is not None and stop.is_set()):
        say("Contradiction check — reading each character's facts against each "
            "other…", runlog.HEADLINE)
        out["audit"] = audit(con, world_id, sel["entities"], model=model,
                             authority=p["authority"], run_id=run_id, say=say,
                             stop=stop)
        # AND THE OTHER NAMES (his ask, 2026-09-01: "Audit should be able to
        # change and adjust aliases").
        #
        # Through `secondlook.job_aliases`, NOT a second implementation. That
        # job already interrogates every alias and returns one of five
        # verdicts -- keep · situational · misspelling · other · drop -- each
        # mapping onto machinery the app already has (`aliases.scope`,
        # `aliases.misspelling`, the entity a row hangs off). Auditing a
        # character's facts while ignoring the names those facts are filed
        # under checks half the record.
        if not (stop is not None and stop.is_set()):
            say("Checking the other names these characters answer to…",
                runlog.HEADLINE)
            try:
                out["aliases"] = secondlook.job_aliases(
                    con, world_id, sel["entities"],
                    apply_mode=p["authority"], model=model, provider=provider,
                    run_id=run_id, say=say)
            except Exception as e:                            # noqa: BLE001
                out["aliases"] = {"failed": str(e)[:200]}
                say("  alias check FAILED: %s" % str(e)[:150], runlog.PROBLEM)

    if "judge" in p["modes"] and not (stop is not None and stop.is_set()):
        say("Judging the record — second look's jobs, on this selection.",
            runlog.HEADLINE)
        out["judge"] = secondlook.run(
            con, world_id, model=model, provider=provider,
            overrides={**(overrides or {}), "second_look_apply": p["authority"]},
            chapter_ids=sel["chapters"], entity_ids=sel["entities"],
            run_id=run_id, progress=progress, stop=stop, on_job=on_job,
            selector=selector, profile=profile)

    confidence.refresh_derived(con, world_id)
    say("Refine finished.", runlog.HEADLINE)
    return out


def _reread(con, world_id, p, *, model, provider, run_id, say, stop, profile):
    """The focused re-read, on the REBUILT pipeline.

    NOT a rescan, and not the legacy prompt. The question is per (chapter,
    entity) pair -- "what does this chapter say about this one name" -- which
    is exactly the shape `extract.sweep_entities` asks and `job_backfill`
    already uses. **This mirrors `secondlook.job_backfill` deliberately**: the
    two differ only in how the pairs were chosen, and the way a swept fact
    reaches the record must not.

    Everything proposed goes through the SAME DOOR as a first-pass claim --
    split, anchored, deduped, gated, scored. Nothing here has its own way in,
    which is the §12.8a rule.

    TWO BUGS LIVED HERE, both found by him running it rather than by my tests,
    because my tests MOCKED the two functions whose contracts were wrong:
      * `build_prompt` takes `(con, source_kind, source_id, world_id, kinds)`
        and returns a TUPLE. Every chapter died on a TypeError.
      * `sweep_entities` returns RAW ITEMS. Counting them as facts meant the
        re-read would have written nothing to the record even once the first
        bug was fixed. A mock cannot fail this way; only the real call can.
    """
    from . import extract, intake, matrix, runlog
    out = {"pairs": len(p["pairs"]), "asked": 0, "facts": 0, "failed": 0}
    res = matrix.resolve(con, "extract", model=model, profile=profile)
    by_chapter: dict = {}
    for chapter_id, _eid, name in p["pairs"]:
        by_chapter.setdefault(chapter_id, []).append(name)
    for n, (chapter_id, names) in enumerate(by_chapter.items(), start=1):
        if stop is not None and stop.is_set():
            out["stopped"] = True
            break
        ch = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                         (chapter_id,)).fetchone()
        say("re-read %d of %d — Ch %s, asking about %s"
            % (n, len(by_chapter), ch["ordinal"] if ch else "?",
               ", ".join(names[:4]) + ("…" if len(names) > 4 else "")),
            runlog.HEADLINE)
        try:
            # The body WITHOUT its asks: the sweep brings its own question and
            # must not be arguing with another.
            body, _meta = extract.build_prompt(
                con, "chapter", chapter_id, world_id, ("facts",), res=res,
                asks=False)
            got = extract.sweep_entities(
                con, world_id, chapter_id, names=names, prompt_body=body,
                model=model, provider=provider, res=res, run_id=run_id,
                say=say)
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
                        "trigger_mention": it.get("entity", ""),
                        # WHICH PASS PROPOSED IT: a refine's fact and a
                        # scan's must be tellable apart on the record.
                        "via": "refine"})
            if payload:
                done = intake.take_facts(con, payload, res=res, run_id=run_id,
                                         task="refine")
                out["facts"] += len(done.created)
                say("  Ch %s: %d fact(s) through the door"
                    % (ch["ordinal"] if ch else "?", len(done.created)))
        except Exception as e:                                # noqa: BLE001
            # A failed chapter must never kill the run: that lesson cost
            # thirteen minutes of GPU time once (§10.1).
            out["failed"] += 1
            say("  Ch %s did not re-read (%s: %s)"
                % (ch["ordinal"] if ch else "?", type(e).__name__,
                   str(e)[:120]), runlog.PROBLEM)
    say("re-read: %d asked, %d fact(s) recorded, %d chapter(s) failed"
        % (out["asked"], out["facts"], out["failed"]), runlog.HEADLINE)
    return out


# ------------------------------------------------- the legacy stages, ported

def _sort_out(con, world_id, p, *, model, run_id, say, stop, overridden):
    """Ownership, duplicates, aliases, drift — legacy refine's other three
    stages, kept whole.

    THE UNIFY RULE: every feature ports, nothing retires by having its function
    removed. Replacing the Refine screen without these would lose the stage
    that decides a fact belongs to Julia rather than to one of her split-off
    slimes, which is the reason the old screen existed at all.

    Each stage is wrapped: **a stage that fails must not kill the run**, and
    the re-read above it has already done real work that a later failure must
    not throw away.
    """
    from . import runlog, terminology
    from . import extraction
    out = {"ownership": {}, "duplicates": 0, "aliases": 0, "drift": 0}
    names = [r["name"] for r in con.execute(
        "SELECT name FROM entities WHERE id IN (%s)"
        % ",".join("?" * len(p["entities"])), p["entities"])] \
        if p["entities"] else []

    if names and not (stop is not None and stop.is_set()):
        say("Ownership — deciding which of these facts belong where…",
            runlog.HEADLINE)
        try:
            own = extraction.redistribute_facts(con, run_id, world_id, names,
                                                model, overridden)
            out["ownership"] = {k: own.get(k) for k in
                                ("moved", "proposed", "flagged", "skipped",
                                 "unplaced")}
            for cl in own.get("clusters", []):
                say("  ownership [%s]: %s moved, %s proposed, %s flagged"
                    % (cl["label"][:60], cl["moved"], cl["proposed"],
                       cl["flagged"]))
            if not own.get("clusters"):
                say("  ownership: these targets share no names with anyone — "
                    "nothing to redistribute")
        except Exception as e:                                # noqa: BLE001
            out["ownership"] = {"failed": str(e)[:200]}
            say("  ownership FAILED: %s" % str(e)[:150], runlog.PROBLEM)

    # Mechanical and free. The re-read above is exactly where reworded copies
    # creep in, so a refine ends by proposing the restatements to the Queue --
    # and nothing is retired without his say-so.
    if p["entities"] and not (stop is not None and stop.is_set()):
        say("Duplicate sweep — proposing reworded copies to the Queue…",
            runlog.HEADLINE)
        try:
            # INCLUDING WHAT THIS RUN JUST WROTE. A refine's new facts are
            # provisional by construction (`intake` says so at every insert),
            # so a canon-only sweep could not see one of them -- which is
            # exactly the stage he reported missing.
            out["duplicates"] = extraction.file_duplicate_proposals(
                con, world_id, sorted(p["entities"]), run_id=run_id,
                include_unruled=True)
            say("  duplicate sweep: %d group(s) of reworded facts proposed — "
                "including ones this run just wrote" % out["duplicates"])
        except Exception as e:                                # noqa: BLE001
            say("  duplicate sweep FAILED: %s" % str(e)[:150], runlog.PROBLEM)

    try:
        out["aliases"] = extraction.approve_safe_aliases(con, world_id)
        out["drift"] = terminology.flag_drift(con, world_id)
        if out["aliases"] or out["drift"]:
            say("  alias triage: %d mechanical variant(s) approved · "
                "terminology: %d drift flag(s)" % (out["aliases"], out["drift"]))
    except Exception as e:                                    # noqa: BLE001
        say("  alias/terminology pass FAILED: %s" % str(e)[:150], runlog.PROBLEM)
    return out


def audit(con: sqlite3.Connection, world_id: int, entity_ids: list, *,
          model: str = "", authority: str = "queue", run_id=None,
          say=None, stop=None, cap: int = 0) -> dict:
    """Contradiction check — the article audit, ABSORBED and fixed (§18.9).

    Four faults in `routers/entities.entity_audit`, all fixed here:

    1. **It asked for a judgement it had no data to make.** Its own prompt says
       a character may change over time and that alone is not a contradiction
       *unless the facts claim the same moment* -- and it never told the model
       WHEN any fact was from. Each fact now carries its chapter.
    2. **Canon only.** A provisional claim can contradict a canon one, and is
       the likelier of the two to be wrong. Both go in, marked.
    3. **A silent `LIMIT 120`**, which told him the facts were consistent when
       it had read two thirds of them. The cap is stated when it bites.
    4. **It wrote flags directly**, going round the one decision model. A
       contradiction is a ruling like any other, so it becomes a proposal --
       except at `all`, where he has said to act.
    """
    from . import ai, budget, call, profiles, runlog
    out = {"entities": 0, "pairs": 0, "asked": 0, "capped": 0}
    for eid in entity_ids:
        if stop is not None and stop.is_set():
            out["stopped"] = True
            break
        rows = con.execute(
            "SELECT f.id, f.statement, f.status, c.ordinal FROM facts f "
            "LEFT JOIN citations ct ON ct.target_kind='fact' AND ct.target_id=f.id "
            "LEFT JOIN sentences s ON s.id=ct.sentence_id "
            "LEFT JOIN chapters c ON c.id=s.source_id "
            "WHERE f.entity_id=? AND f.status != 'obsolete' "
            "GROUP BY f.id ORDER BY c.ordinal, f.id", (eid,)).fetchall()
        if len(rows) < 2:
            continue
        shown = rows[:cap] if cap and len(rows) > cap else rows
        if len(shown) < len(rows):
            out["capped"] += 1
            if say:
                say("  audit: showing %d of %d facts for this entity — the "
                    "rest were not read" % (len(shown), len(rows)),
                    runlog.PROBLEM)
        name = con.execute("SELECT name, type FROM entities WHERE id=?",
                           (eid,)).fetchone()
        listing = "\n".join(
            "[%s] %s%s%s" % (r["id"], r["statement"],
                             " (Ch %s)" % r["ordinal"] if r["ordinal"] is not None
                             else " (no chapter recorded)",
                             " [unruled]" if r["status"] == "provisional" else "")
            for r in shown)
        prompt = AUDIT_PROMPT.format(name=name["name"], etype=name["type"],
                                     facts=listing)
        raw = budget.with_output(budget.estimate_tokens(prompt) + 500)
        ok, _why = budget.check(con, raw, model or ai.utility_model(con), False)
        if not ok:
            if say:
                say("  audit stopped: the budget cap was reached",
                    runlog.PROBLEM)
            break
        try:
            data, _res, _usage = call.ask(
                con, "continuity", prompt, timeout=300,
                model=model or ai.utility_model(con), run_id=run_id,
                profile=profiles.active(con, world_id))
        except Exception as e:                                # noqa: BLE001
            if say:
                say("  audit did not run for one entity (%s)" % str(e)[:100],
                    runlog.PROBLEM)
            continue
        out["entities"] += 1
        out["asked"] += 1
        by_id = {r["id"]: r["statement"] for r in shown}
        for v in (data if isinstance(data, list) else []):
            try:
                a, b = int(v.get("a")), int(v.get("b"))
            except (TypeError, ValueError):
                continue
            if a not in by_id or b not in by_id or a == b:
                continue
            why = str(v.get("why") or "").strip()[:200]
            _file_dispute(con, world_id, eid, a, b, by_id, why, authority,
                          run_id)
            out["pairs"] += 1
    con.commit()
    return out


AUDIT_PROMPT = """You audit one story-wiki entity's facts for INTERNAL \
contradictions -- two facts that cannot both be true.

A character can CHANGE over time, and that alone is not a contradiction: each \
fact carries the chapter it was drawn from, so two facts that disagree from \
different chapters are usually a change, and only facts claiming the SAME \
moment can contradict. Say which pair and why.

A fact marked [unruled] has not been approved yet; judge it the same way, \
because a wrong claim is likelier to be one nobody has checked.

Respond with ONLY a JSON array, empty if consistent:
[{{"a": <fact id>, "b": <fact id>, "why": "<one short sentence>"}}]

Entity: {name} ({etype})
Facts:
{facts}"""


def _file_dispute(con, world_id, entity_id, a, b, by_id, why, authority,
                  run_id):
    """A contradiction is a RULING, so it goes where rulings go.

    The old audit wrote a `flags` row directly, which is a fifth way to decide
    something (§8.7). At `all` he has said to act, so the flag is written; at
    every other authority it is a proposal he rules on.
    """
    detail = ('Audit dispute: "%s" vs "%s"%s'
              % (by_id[a], by_id[b], " — " + why if why else ""))
    if authority == "all":
        con.execute("INSERT INTO flags (kind, detail, entity_id, world_id) "
                    "VALUES ('audit', ?, ?, ?)", (detail, entity_id, world_id))
        return
    # THROUGH `secondlook._propose`, not a third insert of my own. Writing
    # this by hand omitted `created_at`, which is NOT NULL with no default,
    # and the audit died on its first real contradiction. One proposal writer.
    secondlook._propose(con, world_id, "fact", a, "flag", b, detail, run_id)
