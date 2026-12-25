"""The cast list: every name the manuscript uses, and what was ruled (plan 9.2).

The census (`census.py`) counts before any model runs and rules what a count
can rule. This screen is the other half of that: it shows every candidate with
its numbers and its ruling, says WHO ruled it, and lets him overrule any row.
On a finished run it is also the "names the scan never made an entity of"
report, which is the question the audit could only answer with a script.

HIS RULINGS, 2026-09-02 (plan section 15, items 10 to 13):

  - An overrule is `ruled_by = author` and is never overwritten by a later
    count or a later model ruling.
  - Ruling a name `worth an entry` here CREATES it, at once, as a canon stub
    (his second ruling of the day). His ruling on question 11 - the census
    rules and the door creates as chapters are read - is about what a COUNT
    may mint on its own; a name he has just ruled on is not a count, and
    making him wait for a scan to reach the right chapter is the same waiting
    in a different coat. `extract.author_entity` is the one implementation,
    shared with the picker's inline create.
  - The model's ruling on the pending names is reachable from here on any
    profile, not only from a scan on Everything or Exacting. It books a run
    like everything else that spends, so it gets the modal, the log and Stop.
"""
import time

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import budget, census, extract, web
from ..web import db_conn, get_or_404, render

router = APIRouter()

# What a row may be ruled, and what a person calls it. `banished` is the one
# that reaches outside this table: it writes the tombstone `extract.new_entity`
# already reads, which is what makes "never let a scan recreate it" true.
# ONE VOCABULARY, declared in `census` beside the table it writes. It was
# here, which is how the queues came to have no way of naming a ruling the
# cast list could make.
RULINGS = census.RULINGS
RULING_LABELS = census.RULING_LABELS
RULING_HELP = census.RULING_HELP
# The picker shows a `sub` under each option, which is where the one line
# saying what a ruling DOES belongs: at the moment of choosing it, not in a
# legend somewhere else on the page.
RULING_OPTIONS = [{"id": r["id"], "label": r["label"], "sub": r["help"]}
                  for r in RULINGS]
FILTERS = ("all", "pending", "entity", "alias", "title", "word", "banished",
           "missing")


@router.get("/world/{world_id}/cast", response_class=HTMLResponse)
def cast_list(request: Request, world_id: int, show: str = Query("all"),
              q: str = Query("")):
    """Every candidate the census counted, filtered.

    `missing` is the report the plan asks for on a finished run: ruled worth
    an entry, and still not on the record. On a scan that covered the whole
    book those are the names the run declined to create; before one, they are
    simply what is coming.
    """
    show = show if show in FILTERS else "all"
    q = q.strip()
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        where = ["cc.world_id=?"]
        args: list = [world_id]
        if show == "missing":
            where.append("cc.ruling='entity' AND NOT EXISTS (SELECT 1 FROM "
                         "entities e WHERE e.world_id=cc.world_id AND "
                         "e.name=cc.name COLLATE NOCASE AND "
                         "e.status != 'obsolete')")
        elif show != "all":
            where.append("cc.ruling=?")
            args.append(show)
        if q:
            where.append("cc.name LIKE ? COLLATE NOCASE")
            args.append(f"%{q}%")
        rows = [dict(r) for r in con.execute(
            "SELECT cc.*, ch.ordinal AS first_ordinal, "
            "ch2.ordinal AS last_ordinal, e.name AS owner_name, "
            "(SELECT id FROM entities e2 WHERE e2.world_id=cc.world_id AND "
            " e2.name=cc.name COLLATE NOCASE AND e2.status != 'obsolete') "
            "  AS on_record "
            "FROM cast_candidates cc "
            "LEFT JOIN chapters ch ON cc.first_chapter=ch.id "
            "LEFT JOIN chapters ch2 ON cc.last_chapter=ch2.id "
            "LEFT JOIN entities e ON cc.ruled_owner=e.id "
            f"WHERE {' AND '.join(where)} "
            "ORDER BY cc.uses DESC, cc.name COLLATE NOCASE", args)]
        # WHAT THE RECORD ALREADY HOLDS, SEPARATED (his ruling, 2026-09-02:
        # "make sure that entries that already exist are marked and
        # separated"). A recount re-rules every mechanical row, so without
        # this the names he has already dealt with sit interleaved with the
        # ones he has not, and a 210-row list gives him no way to see which
        # is which.
        #
        # "Already there" is EITHER an entity of this exact name OR a name
        # that resolves to one - `Wyverns` is the species `Wyvern` and is on
        # the record just as surely, under another spelling.
        for r in rows:
            r["known"] = bool(r["on_record"] or r["ruled_owner"])
            r["known_id"] = r["on_record"] or r["ruled_owner"]
            r["known_name"] = (r["name"] if r["on_record"]
                               else (r["owner_name"] or ""))
        here = [r for r in rows if r["known"]]
        new_names = [r for r in rows if not r["known"]]
        counts = {r["ruling"]: r["n"] for r in con.execute(
            "SELECT ruling, COUNT(*) n FROM cast_candidates WHERE world_id=? "
            "GROUP BY ruling", (world_id,))}
        counts["all"] = sum(counts.values())
        counts["missing"] = con.execute(
            "SELECT COUNT(*) n FROM cast_candidates cc WHERE cc.world_id=? AND "
            "cc.ruling='entity' AND NOT EXISTS (SELECT 1 FROM entities e "
            "WHERE e.world_id=cc.world_id AND e.name=cc.name COLLATE NOCASE "
            "AND e.status != 'obsolete')", (world_id,)).fetchone()["n"]
        # THE WHOLE-WORLD SPLIT, not the filtered one. The two sections below
        # count what is on the screen; the summary counts what exists, and a
        # filter must not make the total move. Same test as `known` above,
        # said once in SQL: an entry of this name, or a name that resolves to
        # one.
        counts["known"] = con.execute(
            "SELECT COUNT(*) n FROM cast_candidates cc WHERE cc.world_id=? AND "
            "(cc.ruled_owner IS NOT NULL OR EXISTS (SELECT 1 FROM entities e "
            "WHERE e.world_id=cc.world_id AND e.name=cc.name COLLATE NOCASE "
            "AND e.status != 'obsolete'))", (world_id,)).fetchone()["n"]
        counts["new"] = counts["all"] - counts["known"]
        # WHO RULED, TOTALLED. Every row says it and nothing added them up,
        # so "how much of this list is mine" could only be answered by
        # counting rows by eye (his rule: overview numbers are summaries and
        # no number is hidden).
        by = {r["ruled_by"]: r["n"] for r in con.execute(
            "SELECT ruled_by, COUNT(*) n FROM cast_candidates WHERE world_id=? "
            "GROUP BY ruled_by", (world_id,))}
        # WHEN IT LAST COUNTED. A recount stamps every mechanical and unruled
        # row; his rulings and the model's keep the time they were made, so
        # those are excluded or the answer drifts to the last thing he typed.
        counted_at = con.execute(
            "SELECT MAX(ruled_at) t FROM cast_candidates WHERE world_id=? AND "
            "ruled_by IN ('mechanical','none')", (world_id,)).fetchone()["t"]
        labels = web.type_labels(world_id)
        kinds = [{"id": k, "label": labels.get(k, k)}
                 for k in extract.allowed_types(con, world_id)]
        # The screen states the lines it is being filtered by rather than
        # hard-coding them: they are dials, and the profile moves them. The
        # FLOOR is the one that decides what appears; the cap only decides
        # what the mechanics rule without asking.
        from .. import profiles
        uses_line, cap_line, floor_line = census._lines(
            con, profile=profiles.active(con, world_id))
        profile_name = profiles.get(profiles.active(con, world_id)) or {}
    return render(request, "cast.html", world=dict(world), rows=rows,
                  here=here, new_names=new_names, cap_line=cap_line,
                  floor_line=floor_line, uses_line=uses_line,
                  profile_label=profile_name.get("name", ""),
                  counts=counts, by=by, counted_at=counted_at,
                  show=show, q=q, kinds=kinds,
                  ruling_labels=RULING_LABELS, ruling_help=RULING_HELP,
                  rulings=RULING_OPTIONS, filters=FILTERS)


@router.post("/world/{world_id}/cast/count")
def cast_count(world_id: int):
    """Count the names again. Free: no call, no token, no network.

    Its own button because the screen is empty until something has counted,
    and before the first scan of a world that would make the cast list a page
    explaining that it has nothing to show.
    """
    from .. import profiles
    with db_conn() as con:
        # FORCED: he pressed the button. The scan's own census is cached on
        # what it read, and this is how a recount is asked for anyway.
        out = census.take(con, world_id, force=True,
                          profile=profiles.active(con, world_id))
    return web.flash(
        f"/world/{world_id}/cast",
        f"{out['candidates']} name(s) counted across {out['chapters']} "
        f"chapter(s): {out['ruled']} the mechanics could rule, "
        f"{out['pending']} waiting."
        + (f" {out['dropped']} fell below the capitalisation line and are no "
           "longer suggested." if out.get("dropped") else ""), "success")


@router.post("/world/{world_id}/cast/rule")
def cast_rule_pending(request: Request, world_id: int, model: str = Form(""),
                      confirm: bool = Form(False)):
    """Put the pending names to the model — his ruling on question 12.

    The SAME `census.rule` a scan runs at its start, so a name settled here
    and a name settled there are settled by the same code with the same
    checks. Booked as a run, because it spends.
    """
    from .. import ai, profiles, runner
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        chosen = model or ai.utility_model(con)
        profile = profiles.active(con, world_id)
        waiting = len(census.pending(con, world_id))
    if not waiting:
        if wants_json:
            return JSONResponse({"error": "Nothing is waiting to be ruled."},
                                status_code=409)
        return web.flash(f"/world/{world_id}/cast",
                         "Nothing is waiting to be ruled.", "info")
    try:
        run_id = runner.start_census(world_id, chosen, profile=profile,
                                     confirmed=confirm)
    except budget.NeedsConfirmation:
        raise
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/cast/{cid}/rule")
def cast_overrule(world_id: int, cid: int, ruling: str = Form(...),
                  kind: str = Form(""), owner: str = Form("")):
    """His ruling on one name, through the ONE implementation of it.

    The body of this used to live here, which made it unreachable from
    anywhere else — and his note of 2026-09-02 is that a pending candidate
    must be rulable from the List Queue and the Card Queue like every other
    kind. A second copy of what "worth an entry" means is finding 14 exactly,
    where approving an entity did four things on one screen and one on
    another. `census.overrule` is the definition; this route flashes what it
    says.
    """
    back = f"/world/{world_id}/cast"
    with db_conn() as con:
        ok, said = census.overrule(con, world_id, cid, ruling, kind, owner)
    return web.flash(back, said, "success" if ok else "blocked")
