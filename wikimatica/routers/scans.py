"""Scan (deliberate, previewed, budgeted) and Refine (targeted polish pass)."""
import html as html_mod
from pathlib import Path

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import ai, budget, db, ingest, mentions, runner, web
from ..web import db_conn, get_or_404, render

router = APIRouter()


# All three POSTs below reach `extraction.extract_chapter` - the old write
# door. `web.REFINE_OFFLINE` explains why it is shut and is the one flag that
# reopens it.
def _refine_shut(request: Request, back: str, label: str):
    """`None` when Refine may run, otherwise the response saying it may not."""
    if not web.REFINE_OFFLINE:
        return None
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"error": web.REFINE_OFFLINE_WHY}, status_code=409)
    return web.over_cap(request, web.REFINE_OFFLINE_WHY, back, label)


def _collect_deltas(con, world_id: int,
                    warnings: list[str] | None = None) -> list[dict]:
    """Sync all works from disk (free), return chapters needing extraction.
    A work whose file is missing or unparseable lands in `warnings` instead
    of failing the whole page."""
    world = con.execute("SELECT source_folder FROM worlds WHERE id=?", (world_id,)).fetchone()
    if world and world["source_folder"]:
        # Folder layout is the format: subfolders = stories, files = works.
        ingest.discover_world(con, world_id, Path(world["source_folder"]))
    out = []
    for row in con.execute(
        "SELECT w.id AS work_id, w.title AS work_title, w.source_path, s.id AS story_id "
        "FROM works w JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
        "AND w.source_path IS NOT NULL", (world_id,)).fetchall():
        path = Path(row["source_path"])
        if not path.is_file():
            if warnings is not None:
                warnings.append(f"{row['work_title']}: file not found at {path}")
            continue
        try:
            synced = ingest.sync_work(con, row["work_id"], path)
        except ingest.IngestError as e:
            if warnings is not None:
                warnings.append(f"{row['work_title']}: {e}")
            continue
        for r in synced:
            ch = con.execute("SELECT text, content_hash, last_extracted_hash FROM chapters "
                             "WHERE id=?", (r["chapter_id"],)).fetchone()
            delta = r["delta"]
            # A chapter whose current hash was already extracted needs nothing.
            if ch["content_hash"] == ch["last_extracted_hash"]:
                continue
            if delta.kind == "unchanged" and ch["last_extracted_hash"] is None:
                delta = ingest.ChapterDelta("new")
            if not delta.needs_claude:
                continue
            text = delta.excerpt if delta.kind == "changed" else ch["text"]
            out.append({
                "chapter_id": r["chapter_id"], "story_id": row["story_id"],
                "work_title": row["work_title"], "ordinal": r["ordinal"],
                "title": r["title"], "kind": delta.kind,
                "text": text, "is_excerpt": delta.kind == "changed",
                "est_tokens": budget.estimate_tokens(text) + 700,
            })
    return out


@router.get("/world/{world_id}/scan", response_class=HTMLResponse)
def scan_preview(request: Request, world_id: int, profile: str = "",
                 keep: list[int] = Query(default=[])):
    """THE SCAN, on the rebuilt record — the first piece of machinery to cross
    over (his call, 2026-08-30).

    What is REUSED from the old preview, deliberately: the cost table and its
    per-model estimate, the model picker, the budget override, the
    `data-run-modal` contract, and the idea of only offering what needs doing.
    What is NEW is the preflight - profile, guidance tier, oversight bar, the
    gate - because none of it existed to show before.

    What is GONE is the old extraction pipeline behind the button.
    """
    from .. import db_next as dn, profiles, scan as scanmod
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        default_model = ai.scan_model(con)

    rec = dn.connect()
    try:
        # SYNC FROM DISK FIRST, for its side effect. `_collect_deltas` reads
        # the manuscript files and brings new or edited chapters into the
        # record before anything is offered - drop it and a chapter he edited
        # this morning is simply not there to scan. Its return value is the
        # OLD pipeline's idea of what changed; what to offer comes from the
        # rebuilt record's own citations, below.
        warnings: list[str] = []
        _collect_deltas(rec, world_id, warnings)
        deltas = [d for d in scanmod.deltas(rec, world_id)
                  if d["kind"] != "done"]
        chosen = profile or profiles.active(rec, world_id)
        pre = scanmod.preflight(rec, world_id, model=default_model,
                                profile=chosen)
        all_profiles = profiles.all_profiles()
    finally:
        rec.close()

    with db_conn() as con:
        # `chapters=` lets each model price the run from what it has
        # ACTUALLY spent on a chapter before, rather than from one
        # pass over the text — a scan makes thirty to seventy calls a
        # chapter, not one.
        est = budget.estimate_run(con, [d["text"] for d in deltas],
                                  chapters=len(deltas))
        # WHAT A RE-READ WOULD THROW AWAY, so the block says how much before
        # it is pressed. Read INSIDE the connection block: `db_conn` closes on
        # the way out and the render call is already past it.
        from .. import reread as _rr
        rr_counts = _rr.counts(con, world_id)
        rr_chapters = len(_rr.chapters_to_read(con, world_id))
    # CHANGING THE PROFILE MUST NOT UNDO THE SELECTION. The preflight has to
    # be recomputed server-side, so the page reloads - and a reload with no
    # memory silently re-ticked all 48 chapters after he had picked one.
    # `keep` carries the ticked ids across; empty means "first look, tick
    # everything", which is not the same as "he unticked them all".
    picked = set(keep)
    # WHAT TO READ, SPLIT BY MANUSCRIPT (2026-09-09, his ask): one group per
    # work, in reading order, each carrying its own counts so the split says
    # how much of the waiting book each manuscript is. Grouped on the work's
    # ID — two works may share a title, and every untitled one shares "".
    work_groups: list[dict] = []
    for d in deltas:
        if not work_groups or work_groups[-1]["id"] != d["work_id"]:
            work_groups.append({"id": d["work_id"],
                                "title": d["work_title"],
                                "chapters": [], "words": 0})
        work_groups[-1]["chapters"].append(d)
        work_groups[-1]["words"] += d["words"]
    return render(request, "scan.html", world=dict(world), deltas=deltas,
                  work_groups=work_groups,
                  picked=picked, had_selection=bool(keep),
                  est=est, default_model=default_model, warnings=warnings,
                  pre=pre, profiles=all_profiles, chosen=chosen,
                  resettable=_rr.offered(), reread_counts=rr_counts,
                  reread_chapters=rr_chapters)


@router.post("/world/{world_id}/scan")
def scan_run(request: Request, world_id: int, model: str = Form(...),
             override: bool = Form(False), confirm: bool = Form(False),
             profile: str = Form(""), oversight: str = Form(""),
             gate: bool = Form(False),
             citation_batch: str = Form(""), sweep_batch: str = Form(""),
             think: str = Form(""), empty_reask: str = Form(""),
             chapter_ids: list[int] = Form([])):
    wants_json = "application/json" in request.headers.get("accept", "")
    from .. import db_next as dn, scan as scanmod
    rec = dn.connect()
    try:
        chosen = set(chapter_ids)
        deltas = [d for d in scanmod.deltas(rec, world_id)
                  if d["chapter_id"] in chosen]
    finally:
        rec.close()
    with db_conn() as con:
        # Same formula the preview showed: input estimate plus expected output.
        raw = budget.with_output(
            sum(budget.estimate_tokens(d["text"]) + 700 for d in deltas))
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.eta_seconds(con, model, raw, len(deltas))
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/scan",
                            "Back to preview")
    over: dict = {}
    if oversight:
        over["oversight"] = oversight
    if gate:
        over["review_gate"] = "on"
    # THE "THIS RUN" PANEL: a blank field leaves the profile's value standing.
    for name, value in (("citation_batch", citation_batch),
                        ("sweep_batch", sweep_batch), ("think", think),
                        ("empty_reask", empty_reask)):
        if str(value).strip():
            over[name] = str(value).strip()
    run_id = runner.start_scan_next(world_id, deltas, model, override,
                                    profile=profile, overrides=over,
                                    confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


# THE SECOND LOOK. It sits beside the scan because it is the same shape of
# thing - a run he launches, watches in the modal and stops - and beside
# `refine` because it works on what already exists. What it may DO is the
# profile's, overridden here for one run only.
JOB_OPTIONS = [
    ("threads", "Threads",
     "reread every mark: is it real, sharply worded, a duplicate, and has the "
     "book answered it"),
    ("facts", "Facts",
     "duplicate groups judged, and claims whose citation never held put back "
     "to the manuscript"),
    ("entities", "Entities",
     "anything filed `concept`, anything the text never capitalises, and the "
     "spelling pairs drift has flagged"),
    ("links", "Relationships and events",
     "cross-type ties and rewordings of one tie. Free - no calls"),
    ("backfill", "The chapters that were read blind",
     "the scan reads forward, so chapter 1 met three names of an eventual "
     "119. This asks each early chapter about the cast it had not met yet"),
    ("aliases", "The other names on the record",
     "is each one a real name, an epithet, a misspelling, or somebody else's "
     "name entirely"),
    ("windows", "When each name enters and leaves",
     "a debut and a retirement from where the book actually mentions "
     "something. Free - no calls"),
]
APPLY_OPTIONS = [
    ("queue", "Nothing — every finding is a card",
     "the safest, and the most work for you"),
    ("reversible", "The reversible; queue the destructive",
     "retypes, sharpens, closes, retirements and folds land; deletions and "
     "entity merges wait for you"),
    ("all", "Everything, including deletions and merges",
     "it cuts on its own authority and you audit afterwards"),
]
SCOPE_OPTIONS = [
    ("world", "The whole world", "everything the record holds"),
    ("chapters", "A chapter range", "give the range beside this"),
    ("entities", "The entities I pick", "use the wiki's selection"),
    ("below_bar", "Everything under the bar",
     "exactly the population oversight held back for you"),
    ("since_last_run", "Only what the last run wrote",
     "a cheap pass over the newest work, using the run before it as the "
     "basis"),
]


def _utility_default() -> str:
    """The selector the picker would have shown, for a launch that sends none."""
    with db_conn() as con:
        return ai.utility_model(con)


def _chapter_range(con, world_id: int, spec: str) -> list[int]:
    """`"1-20"` or `"3"` to chapter ids. Anything unparseable means all."""
    spec = (spec or "").strip()
    if not spec:
        return []
    lo, _, hi = spec.partition("-")
    try:
        lo = int(lo)
        hi = int(hi) if hi.strip() else lo
    except ValueError:
        return []
    return [r["id"] for r in con.execute(
        "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? AND "
        "c.ordinal BETWEEN ? AND ? ORDER BY w.ord, c.ordinal",
        (world_id, min(lo, hi), max(lo, hi)))]


@router.get("/world/{world_id}/secondlook", response_class=HTMLResponse)
def second_look_screen(request: Request, world_id: int):
    from .. import db_next as dn, profiles, secondlook
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        # `ai.resolve` takes a MODEL and returns (provider, bare) - it is the
        # routing half of a call, not a lookup. What this wants is the default
        # SELECTOR for a utility task, which is what the picker shows.
        model = ai.utility_model(con)
    rec = dn.connect()
    try:
        name = profiles.active(rec, world_id)
        pre = secondlook.preflight(rec, world_id, profile=name)
    finally:
        rec.close()
    return render(request, "secondlook.html", world=dict(world),
                  dials=pre, counts=pre["counts"], model=model,
                  profile_name=(profiles.get(name) or {}).get("name", name),
                  presets=list(secondlook.PRESETS),
                  job_options=JOB_OPTIONS, apply_options=APPLY_OPTIONS,
                  scope_options=SCOPE_OPTIONS)


@router.post("/world/{world_id}/secondlook")
def second_look_run(request: Request, world_id: int, model: str = Form(""),
                    jobs: list[str] = Form([]), apply: str = Form(""),
                    scope: str = Form(""), chapters: str = Form(""),
                    confirm: bool = Form(False)):
    from .. import db_next as dn, runner
    wants_json = "application/json" in request.headers.get("accept", "")
    over = {}
    if jobs:
        over["second_look_jobs"] = ",".join(jobs)
    if apply:
        over["second_look_apply"] = apply
    if scope:
        over["second_look_scope"] = scope
    chapter_ids = []
    if chapters.strip():
        rec = dn.connect()
        try:
            chapter_ids = _chapter_range(rec, world_id, chapters)
        finally:
            rec.close()
        if chapter_ids:
            over["second_look_scope"] = "chapters"
    run_id = runner.start_second_look(
        world_id, model or _utility_default(), overrides=over,
        chapter_ids=chapter_ids, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/secondlook/{job}")
def second_look_preset(request: Request, world_id: int, job: str,
                       model: str = Form(""), confirm: bool = Form(False)):
    """Launch ONE named second-look job, with its settings applied for him.

    His ask, 2026-09-04. The button posts a job name; `secondlook.PRESETS`
    says what that job needs set, so a screen carries no dials and the next
    surface to offer one cannot invent a different set.

    ANYTHING THE PRESET DOES NOT NAME IS LEFT TO THE PROFILE. That is what
    keeps this a shortcut rather than a second profile system: `apply` and
    `scope` still come from wherever they came from before.
    """
    from .. import runner, secondlook
    spec = secondlook.preset(job)
    if not spec:
        # The severity comes first. It was left out, so the headline was
        # read as the severity, the detail as the headline, and the page
        # came up styled as a success with no way back named.
        return web.notice(
            request, "error", "There is no such pass.",
            remedy=f"Nothing on the record is called {job!r}.",
            actions=[{"href": f"/world/{world_id}/secondlook",
                      "label": "Second look"}], status_code=404)
    wants_json = "application/json" in request.headers.get("accept", "")
    run_id = runner.start_second_look(
        world_id, model or _utility_default(),
        overrides=dict(spec["sets"]), confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/reread")
def reread_run(request: Request, world_id: int, kinds: list[str] = Form([]),
               model: str = Form(""), confirm: bool = Form(False)):
    """Clear one kind of the record and read it again (his ask, 2026-09-04).

    THE FORM IS UNTRUSTED, so `reread.clean` decides what is real rather than
    this route - a name nothing declares is a missing feature, not an error,
    and an empty pick is a press he did not mean rather than a wipe of
    everything.
    """
    from .. import runner
    wants_json = "application/json" in request.headers.get("accept", "")
    try:
        run_id = runner.start_reread(world_id, model or _utility_default(),
                                     kinds, confirmed=confirm)
    except budget.NeedsConfirmation:
        raise
    except ValueError as e:
        return web.notice(
            request, "blocked", "Nothing to read again.", remedy=str(e),
            actions=[{"href": f"/world/{world_id}/scan", "label": "Scan"}])
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.get("/world/{world_id}/refine", response_class=HTMLResponse)
def refine_preview(request: Request, world_id: int,
                   entity_ids: list[int] = Query(default=[]),
                   max_chapters: int = Query(default=15)):
    from ..web import entity_groups
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        hints = {r["id"]: "✦ refined" for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND refined_model "
            "IS NOT NULL", (world_id,)).fetchall()}
        groups = entity_groups(con, world_id, hints=hints)
        # Quick scopes for the picker.
        top_ids = [r["id"] for r in con.execute(
            "SELECT e.id, COALESCE(SUM(m.count),0) n FROM entities e "
            "LEFT JOIN mentions m ON m.entity_id=e.id "
            "WHERE e.world_id=? AND e.entity_state='active' "
            "GROUP BY e.id ORDER BY n DESC LIMIT 10", (world_id,)).fetchall()]
        never_ids = [r["id"] for r in con.execute(
            # NULL *or* empty. The old schema left this NULL until a refine
            # run filled it; the transitional column that replaced it is NOT
            # NULL with an empty default, so `IS NULL` silently matched
            # nothing and the preset vanished from the picker.
            "SELECT id FROM entities WHERE world_id=? AND entity_state='active' "
            "AND (refined_model IS NULL OR refined_model = '')",
            (world_id,)).fetchall()]
        stale_ids = [s["entity_id"] for s in mentions.staleness(con, world_id)
                     if s["chapters_ago"] is not None
                     and s["chapters_ago"] >= 10][:40]
        presets = [p for p in (
            {"label": "Top 10 by mentions", "ids": top_ids},
            {"label": "Never refined", "ids": never_ids},
            {"label": "Stale 10+ chapters", "ids": stale_ids},
        ) if p["ids"]]
        selected = entity_ids or []
        chapters, est, total_present = [], None, 0
        if selected:
            # Mention density per chapter for the selected entities; a protagonist
            # appears everywhere, so default to the top-N densest chapters.
            q = ",".join("?" * len(selected))
            rows = con.execute(
                f"SELECT chapter_id, SUM(count) n FROM mentions WHERE entity_id IN ({q}) "
                f"GROUP BY chapter_id ORDER BY n DESC", selected).fetchall()
            total_present = len(rows)
            top = {r["chapter_id"]: r["n"] for r in rows[:max(1, max_chapters)]}
            for cid, n in top.items():
                ch = con.execute(
                    "SELECT c.id, c.title, c.ordinal, c.text, w.title AS work_title, s.id AS story_id "
                    "FROM chapters c JOIN works w ON c.work_id=w.id "
                    "JOIN stories s ON w.story_id=s.id WHERE c.id=?", (cid,)).fetchone()
                chapters.append({**dict(ch), "mention_count": n})
            chapters.sort(key=lambda c: c["ordinal"])
            est = budget.estimate_run(con, [c["text"] for c in chapters])
        default_model = ai.prose_model(con)
    return render(request, "refine.html", world=dict(world), groups=groups,
                  presets=presets, selected=selected, chapters=chapters,
                  est=est, max_chapters=max_chapters,
                  total_present=total_present, default_model=default_model)


def _chapter_items(con, chapter_ids: list[int]) -> list[dict]:
    """Runner items for a refine run, one per chapter — shared by the Refine
    page and the entity page's quick launcher so the two can't drift."""
    items = []
    for cid in chapter_ids:
        ch = con.execute(
            "SELECT c.id, c.title, c.text, s.id AS story_id FROM chapters c "
            "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
            "WHERE c.id=?", (cid,)).fetchone()
        if ch:
            items.append({"chapter_id": ch["id"], "story_id": ch["story_id"],
                          "title": ch["title"], "text": ch["text"],
                          "is_excerpt": False})
    return items


@router.post("/world/{world_id}/refine")
def refine_run(request: Request, world_id: int, model: str = Form(...),
               override: bool = Form(False),
                 confirm: bool = Form(False),
               entity_ids: list[int] = Form(...),
               chapter_ids: list[int] = Form([])):
    shut = _refine_shut(request, f"/world/{world_id}/refine", "Back to Refine")
    if shut is not None:
        return shut
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        names = [r["name"] for r in con.execute(
            "SELECT name FROM entities WHERE id IN (%s)" % ",".join("?" * len(entity_ids)),
            entity_ids).fetchall()]
        if not chapter_ids:
            chapter_ids = sorted({cid for eid in entity_ids
                                  for cid in mentions.chapters_with_entity(con, eid)})
        items = _chapter_items(con, chapter_ids)
        raw = budget.with_output(
            sum(budget.estimate_tokens(i["text"]) + 700 for i in items))
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.eta_seconds(con, model, raw, len(items))
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/refine",
                            "Back to Refine")
    run_id = runner.start_run("refine", model, world_id, items, override,
                              target_entities=names, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


def _num(v, default: int = 0) -> int:
    """A form's empty number box, as a number.

    `first: int = Query(0)` 422s on `?first=`, and an optional range field
    submits exactly that whenever he leaves it blank -- which is the normal
    case. Declared as text and coerced here, so the page answers instead of
    refusing."""
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


# ---------- Refine, rebuilt (plan §18). The legacy screen above keeps its URL
# and its function for one release, exactly as the classic queue did.

@router.get("/world/{world_id}/refine/next", response_class=HTMLResponse)
def refine_next(request: Request, world_id: int,
                entity_ids: list[int] = Query(default=[]),
                doubtful: str = Query(default=""),
                flagged: str = Query(default=""),
                first: str = Query(default=""),
                last: str = Query(default=""),
                reread: str = Query(default="1"),
                judge: str = Query(default=""),
                audit: str = Query(default=""),
                authority: str = Query(default=""),
                force: str = Query(default=""),
                max_chapters: str = Query(default="")):
    """The four selectors, the modes, and the quote — before it spends.

    Previewing costs nothing: `scope` and `plan` read the record and ask no
    model anything, so he can move the controls until the number of calls is
    one he is willing to pay.
    """
    from .. import refine as refine_mod
    from ..web import entity_groups
    doubtful, flagged = _num(doubtful), _num(flagged)
    force, max_chapters = _num(force), _num(max_chapters)
    first, last = _num(first), _num(last)
    modes = tuple(m for m, on in (("reread", _num(reread)),
                                  ("judge", _num(judge)),
                                  ("audit", _num(audit))) if on) or ("reread",)
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        hints = {r["id"]: "✦ refined" for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND refined_model "
            "IS NOT NULL AND refined_model != ''", (world_id,)).fetchall()}
        groups = entity_groups(con, world_id, hints=hints)
        top_ids = [r["id"] for r in con.execute(
            "SELECT e.id, COALESCE(SUM(m.count),0) n FROM entities e "
            "LEFT JOIN mentions m ON m.entity_id=e.id "
            "WHERE e.world_id=? AND e.entity_state='active' "
            "GROUP BY e.id ORDER BY n DESC LIMIT 10", (world_id,)).fetchall()]
        never_ids = [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND entity_state='active' "
            "AND (refined_model IS NULL OR refined_model = '')",
            (world_id,)).fetchall()]
        presets = [p for p in (
            {"label": "Top 10 by mentions", "ids": top_ids},
            {"label": "Never refined", "ids": never_ids},
        ) if p["ids"]]
        ordinals = con.execute(
            "SELECT MIN(c.ordinal) lo, MAX(c.ordinal) hi FROM chapters c "
            "JOIN works w ON c.work_id=w.id JOIN stories s ON w.story_id=s.id "
            "WHERE s.world_id=?", (world_id,)).fetchone()
        sel = refine_mod.scope(
            con, world_id, entities=entity_ids, doubtful=bool(doubtful),
            flagged=bool(flagged),
            first=first or None, last=last or None)
        plan = None
        if not sel["empty"]:
            plan = refine_mod.plan(
                con, world_id, sel, mode=modes, authority=authority,
                force=bool(force),
                cap=max_chapters or refine_mod.REREAD_CAP)
    return render(request, "refine_next.html", world=dict(world),
                  groups=groups, presets=presets, selected=entity_ids,
                  sel=sel, plan=plan, modes=modes, authority=authority,
                  doubtful=doubtful, flagged=flagged, force=force,
                  first=first, last=last, lo=ordinals["lo"] if ordinals else 1,
                  hi=ordinals["hi"] if ordinals else 1,
                  max_chapters=max_chapters or 15)


@router.post("/world/{world_id}/refine/next")
def refine_next_run(request: Request, world_id: int, model: str = Form(...),
                    confirm: bool = Form(False),
                    entity_ids: list[int] = Form([]),
                    doubtful: str = Form(""), flagged: str = Form(""),
                    first: str = Form(""), last: str = Form(""),
                    reread: str = Form(""), judge: str = Form(""),
                    audit: str = Form(""), authority: str = Form(""),
                    force: str = Form(""), max_chapters: str = Form("")):
    # NOT GATED BY `_refine_shut`, and that is the point of §18. Refine went
    # offline because the LEGACY path reaches `extraction.extract_chapter` and
    # writes facts with no citation, which the rebuilt record cannot review,
    # score or explain — `web.REFINE_OFFLINE_WHY` says exactly that, and its
    # comment says to flip it "when refinement is rebuilt on the new call
    # system". This IS that rebuild: it asks through `extract.sweep_entities`
    # and everything it proposes goes through `intake`'s door, anchored and
    # scored like any other claim. The flag stays TRUE for the three legacy
    # POSTs until they retire.
    from .. import db_next, refine as refine_mod
    wants_json = "application/json" in request.headers.get("accept", "")
    doubtful, flagged = _num(doubtful), _num(flagged)
    force, max_chapters = _num(force), _num(max_chapters)
    first, last = _num(first), _num(last)
    modes = tuple(m for m, on in (("reread", _num(reread)),
                                  ("judge", _num(judge)),
                                  ("audit", _num(audit))) if on) or ("reread",)
    rec = db_next.connect()
    try:
        sel = refine_mod.scope(rec, world_id, entities=entity_ids,
                               doubtful=bool(doubtful), flagged=bool(flagged),
                               first=first or None, last=last or None)
    finally:
        rec.close()
    if sel["empty"]:
        # CHOOSING NOTHING SELECTS NOTHING. A re-read of the whole book on a
        # local model must not be one mis-click away.
        return web.notice(
            request, "blocked",
            "Nothing was selected, so there is nothing to refine.",
            remedy=("Pick at least one character, or tick one of the "
                    "selectors. Refine re-reads the manuscript, so it never "
                    "quietly falls back to the whole world — that would be "
                    "hours of model time one mis-click away."),
            actions=[{"href": f"/world/{world_id}/refine/next",
                      "label": "Back to Refine"}],
            title="Nothing was selected")
    run_id = runner.start_refine(
        world_id, model, selection=sel, mode=modes, authority=authority,
        force=bool(force), cap=max_chapters or None, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/recheck")
def entity_recheck(request: Request, world_id: int, entity_id: int,
                   model: str = Form(...), override: bool = Form(False),
                   confirm: bool = Form(False)):
    """Complete Recheck, on the REBUILT path (plan §18.10).

    DELIBERATELY UNCAPPED AND UNSKIPPED, unlike an ordinary refine: `force`
    and `cap=0` mean every chapter this entity appears in is re-read whether
    its text moved or not. That is the whole point of this button -- it is what
    you press after the database has been manipulated or the manuscript has
    moved underneath the record, and a chapter left unread is exactly where the
    damage hides. It then judges the record and checks for contradictions, so
    the re-read's new facts are sorted out rather than piled beside the old.
    """
    from .. import db_next, refine as refine_mod
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        e = get_or_404(con.execute(
            "SELECT id, name FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        has_chapters = con.execute(
            "SELECT 1 FROM mentions WHERE entity_id=? LIMIT 1",
            (entity_id,)).fetchone()
    if not has_chapters:
        why = (f"No chapter mentions {e['name']} yet, so there is nothing to "
               "re-read.")
        if wants_json:
            return JSONResponse({"error": why + " Run a scan first."},
                                status_code=409)
        return web.notice(
            request, "blocked", why, remedy="Run a scan first.",
            actions=[{"href": f"/world/{world_id}/entity/{entity_id}",
                      "label": "Back to the entity"}],
            title="Nothing to re-read")
    rec = db_next.connect()
    try:
        sel = refine_mod.scope(rec, world_id, entities=[entity_id])
    finally:
        rec.close()
    run_id = runner.start_refine(
        world_id, model, selection=sel, mode=("reread", "judge", "audit"),
        force=True, cap=0, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)
@router.post("/world/{world_id}/entity/{entity_id}/refine")
def entity_refine(request: Request, world_id: int, entity_id: int,
                  model: str = Form(...), override: bool = Form(False),
                  confirm: bool = Form(False)):
    """One-click refine from the entity page's Author Tools, on the REBUILT
    path (plan §18.10).

    NOT gated by `_refine_shut`. That flag is about the LEGACY write door,
    which files facts with no citation; this asks through
    `extract.sweep_entities` and everything it proposes goes through `intake`.
    Re-reads this entity's densest chapters, skipping any whose text has not
    moved and which already gave facts for it, then runs the ownership,
    duplicate and alias stages.
    """
    from .. import db_next, refine as refine_mod
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        e = get_or_404(con.execute(
            "SELECT id, name FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        # NOTHING TO RE-READ IS AN ERROR, not an empty run. A refine of an
        # entity no chapter mentions books model time to ask about a name that
        # appears nowhere, and reports finding nothing -- which reads as the
        # feature being broken rather than the selection being empty.
        mentioned = con.execute(
            "SELECT 1 FROM mentions WHERE entity_id=? LIMIT 1",
            (entity_id,)).fetchone()
    if not mentioned:
        why = f"No chapter mentions {e['name']} yet, so there is nothing to re-read."
        if wants_json:
            return JSONResponse({"error": why + " Run a scan first."},
                                status_code=409)
        return web.notice(
            request, "blocked", why, remedy="Run a scan first.",
            actions=[{"href": f"/world/{world_id}/entity/{entity_id}",
                      "label": "Back to the entity"}],
            title="Nothing to re-read")
    rec = db_next.connect()
    try:
        sel = refine_mod.scope(rec, world_id, entities=[entity_id])
    finally:
        rec.close()
    run_id = runner.start_refine(world_id, model, selection=sel,
                                 mode=("reread",), confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": None})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)
