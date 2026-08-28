"""Scan (deliberate, previewed, budgeted) and Refine (targeted polish pass)."""
import html as html_mod
from pathlib import Path

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import ai, budget, db, ingest, mentions, runner
from ..web import db_conn, get_or_404, render

router = APIRouter()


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
def scan_preview(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        warnings: list[str] = []
        deltas = _collect_deltas(con, world_id, warnings)
        est = budget.estimate_run(con, [d["text"] for d in deltas])
        default_model = ai.scan_model(con)
    return render(request, "scan.html", world=dict(world), deltas=deltas, est=est,
                  default_model=default_model, warnings=warnings)


@router.post("/world/{world_id}/scan")
def scan_run(request: Request, world_id: int, model: str = Form(...),
             override: bool = Form(False), chapter_ids: list[int] = Form([])):
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        deltas = [d for d in _collect_deltas(con, world_id)
                  if d["chapter_id"] in set(chapter_ids)]
        # Same formula the preview showed: input estimate plus expected output.
        raw = budget.with_output(sum(d["est_tokens"] for d in deltas))
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.eta_seconds(con, model, raw, len(deltas))
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return HTMLResponse(f"<p>Run blocked: {html_mod.escape(reason)}</p>"
                            f"<p><a href='/world/{world_id}/scan'>Back to preview</a></p>",
                            status_code=409)
    run_id = runner.start_run("scan", model, world_id, deltas, override)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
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
            "WHERE e.world_id=? AND e.status='active' "
            "GROUP BY e.id ORDER BY n DESC LIMIT 10", (world_id,)).fetchall()]
        never_ids = [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND status='active' "
            "AND refined_model IS NULL", (world_id,)).fetchall()]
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
               entity_ids: list[int] = Form(...),
               chapter_ids: list[int] = Form([])):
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
        return HTMLResponse(f"<p>Run blocked: {html_mod.escape(reason)}</p>"
                            f"<p><a href='/world/{world_id}/refine'>Back</a></p>",
                            status_code=409)
    run_id = runner.start_run("refine", model, world_id, items, override,
                              target_entities=names)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/recheck")
def entity_recheck(request: Request, world_id: int, entity_id: int,
                   model: str = Form(...), override: bool = Form(False)):
    """Complete Recheck: re-read EVERY chapter this entity appears in, seeded
    with what is already recorded from each so the pass corrects and completes
    rather than re-deriving, then sort the whole record out.

    Deliberately uncapped, unlike Refine's densest-fifteen default. The point of
    this button is that nothing is skipped: it is what you press after the
    database has been manipulated or the manuscript has moved underneath the
    record, and a chapter left unread is exactly where the damage hides."""
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        e = get_or_404(con.execute(
            "SELECT id, name FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        chapter_ids = [r["chapter_id"] for r in con.execute(
            "SELECT m.chapter_id, c.ordinal FROM mentions m "
            "JOIN chapters c ON m.chapter_id = c.id "
            "WHERE m.entity_id=? ORDER BY c.ordinal", (entity_id,)).fetchall()]
        error = "" if chapter_ids else             f"No chapter mentions {e['name']} yet - run a scan first."
        items = _chapter_items(con, chapter_ids)
        raw = budget.with_output(
            sum(budget.estimate_tokens(i["text"]) + 700 for i in items))
        if not error:
            allowed, reason = budget.check(con, raw, model, override)
            error = "" if allowed else reason
        est = budget.eta_seconds(con, model, raw, len(items))
    if error:
        if wants_json:
            return JSONResponse({"error": error}, status_code=409)
        return HTMLResponse(f"<p>Run blocked: {html_mod.escape(error)}</p>",
                            status_code=409)
    run_id = runner.start_run("refine", model, world_id, items, override,
                              target_entities=[e["name"]], sort_out=True)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/refine")
def entity_refine(request: Request, world_id: int, entity_id: int,
                  model: str = Form(...), override: bool = Form(False)):
    """One-click refine from the entity page's Author Tools: re-reads the
    chapters where this entity appears densest (same default the Refine page
    uses), then the ownership stage settles which facts belong to it versus
    its name-sharing relatives. Answers JSON for the run modal."""
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        e = get_or_404(con.execute(
            "SELECT id, name FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        chapter_ids = [r["chapter_id"] for r in con.execute(
            "SELECT chapter_id, SUM(count) n FROM mentions WHERE entity_id=? "
            "GROUP BY chapter_id ORDER BY n DESC LIMIT 15", (entity_id,)).fetchall()]
        error = "" if chapter_ids else \
            f"No chapter mentions {e['name']} yet — run a scan first."
        items = _chapter_items(con, chapter_ids)
        raw = budget.with_output(
            sum(budget.estimate_tokens(i["text"]) + 700 for i in items))
        if not error:
            allowed, reason = budget.check(con, raw, model, override)
            error = "" if allowed else reason
        est = budget.eta_seconds(con, model, raw, len(items))
    if error:
        if wants_json:
            return JSONResponse({"error": error}, status_code=409)
        return HTMLResponse(f"<p>Run blocked: {html_mod.escape(error)}</p>",
                            status_code=409)
    run_id = runner.start_run("refine", model, world_id, items, override,
                              target_entities=[e["name"]])
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)
