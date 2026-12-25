"""Entities: wiki index, entity pages, facts, aliases, relationships,
the approval queue, and batch generation."""
import html as html_mod
import json
import random as random_mod
import time
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse)

from .. import (ai, asof, authority, budget, consolidate, db, extract,
                extraction, grouping, infobox, instrument, intake, mentions,
                pages, pictures, review, runner, ties, web)
from ..web import (PORTRAIT_EXTS, TYPE_ORDER, db_conn, get_or_404,
                   portrait_file, render)

router = APIRouter()


@router.post("/world/{world_id}/asof")
def asof_set(world_id: int, chapter_id: str = Form(""), back: str = Form("")):
    """Set or clear the spoiler-safe 'as of chapter' cap for this world."""
    dest = back if back.startswith(f"/world/{world_id}") else f"/world/{world_id}/wiki"
    resp = RedirectResponse(dest, status_code=303)
    if chapter_id.strip().isdigit():
        resp.set_cookie(asof.cookie_name(world_id), chapter_id.strip(),
                        max_age=30 * 86400)
    else:
        resp.delete_cookie(asof.cookie_name(world_id))
    return resp


@router.get("/world/{world_id}/random")
def random_article(request: Request, world_id: int):
    with db_conn() as con:
        ids = [r["id"] for r in con.execute(
            "SELECT id FROM entities WHERE world_id=? AND entity_state='active'",
            (world_id,)).fetchall()]
        state = asof.get(request, con, world_id)
        if state:
            visible = asof.visible_entities(con, world_id, state["allowed"])
            ids = [i for i in ids if i in visible]
    if not ids:
        return RedirectResponse(f"/world/{world_id}/wiki", status_code=303)
    return RedirectResponse(f"/world/{world_id}/entity/{random_mod.choice(ids)}",
                            status_code=303)


@router.get("/world/{world_id}/wiki", response_class=HTMLResponse)
def wiki_index(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        visible = (asof.visible_entities(con, world_id, asof_state["allowed"])
                   if asof_state else None)
        stale = {s["entity_id"]: s for s in mentions.staleness(con, world_id)}
        outdated = pages.outdated_counts(con, world_id)
        lmap = pages.link_map(con, world_id)
        alias_map: dict[int, list[str]] = {}
        for r in con.execute(
            "SELECT a.entity_id, a.alias FROM aliases a "
            "JOIN entities e ON a.entity_id=e.id WHERE e.world_id=?",
            (world_id,)).fetchall():
            alias_map.setdefault(r["entity_id"], []).append(r["alias"])
        groups: dict[str, list[dict]] = {t: [] for t in web.type_order(world_id)}
        dormant: list[dict] = []
        counts = {"prose": 0, "stub": 0, "manual": 0, "none": 0}
        for e in con.execute(
            "SELECT e.id, e.name, e.type, e.status, e.entity_state, e.summary, "
            "e.refined_model, "
            "p.kind AS page_kind, p.generated_at "
            "FROM entities e LEFT JOIN pages p ON p.entity_id = e.id "
            "WHERE e.world_id=? AND e.status != 'obsolete' "
            "ORDER BY e.name COLLATE NOCASE", (world_id,)).fetchall():
            if visible is not None and e["id"] not in visible:
                continue
            s = stale.get(e["id"], {})
            row = {
                **dict(e), "aliases": alias_map.get(e["id"], []),
                "summary_html": pages.linkify_text(
                    lmap, html_mod.escape(e["summary"] or ""), exclude_id=e["id"]),
                "total_mentions": s.get("total_mentions", 0),
                "chapters_ago": s.get("chapters_ago"),
                "last_chapter": s.get("last_chapter"),
                "new_facts": outdated.get(e["id"], 0),
            }
            kind = e["page_kind"] if e["page_kind"] in ("prose", "manual") else "stub"
            counts[kind] += 1
            # Dormant is a STATE, not a category: an offstage character is still
            # a character, and pulling them into a section of their own filed
            # them by the one thing they have in common with a dormant city.
            # They sit with their kind and carry a badge.
            if e["entity_state"] == "dormant":
                dormant.append(row)
            groups.setdefault(e["type"], []).append(row)
        threads = [dict(r) for r in con.execute(
            "SELECT t.*, s.name AS story_name FROM threads t JOIN stories s ON t.story_id=s.id "
            "WHERE s.world_id=? ORDER BY t.status, t.id", (world_id,)).fetchall()]
        if asof_state:
            # Only threads planted by the cap; a payoff past the cap is unspoiled.
            threads = [{**t, "status": "open" if t["resolved_chapter"] not in
                        asof_state["allowed"] else t["status"]}
                       for t in threads if t["planted_chapter"] in asof_state["allowed"]]
        # Featured article: most-mentioned entity with a prose page, else most-mentioned.
        # Featured never picks a dormant entity: offstage is the point of it.
        candidates_ = sorted((r for rows in groups.values() for r in rows
                              if r["entity_state"] != "dormant"),
                             key=lambda r: r["total_mentions"], reverse=True)
        featured = next((r for r in candidates_ if r["page_kind"] == "prose"),
                        candidates_[0] if candidates_ else None)
        grouping.sync_groups(con, world_id)
        group_list = grouping.list_groups(con, world_id)
        dismissed_groups = grouping.list_groups(con, world_id, "dismissed")
        asof_options = asof.chapter_options(con, world_id)
        if asof_state:
            featured = None  # the featured blurb is written from the full corpus
            # Groups leak members and summaries from the full corpus: keep only
            # groups with 2+ introduced members, trimmed to those members,
            # summaries hidden.
            group_list = [{**g, "members": m, "summary": ""}
                          for g in group_list
                          if len(m := [x for x in g["members"]
                                       if x["id"] in visible]) >= 2]
            dismissed_groups = []
    total = sum(len(v) for v in groups.values())
    # What the article cutoff chooses between: the mention total of every
    # entity a batch would write for. The dialog charts it.
    with db_conn() as con:
        cutoff_counts = sorted((r["n"] for r in con.execute(
            "SELECT COALESCE(SUM(m.count),0) n FROM entities e "
            "LEFT JOIN mentions m ON m.entity_id=e.id "
            "LEFT JOIN pages p ON p.entity_id=e.id "
            "WHERE e.world_id=? AND e.entity_state='active' "
            "AND (p.kind IS NULL OR p.kind='stub') GROUP BY e.id",
            (world_id,)).fetchall()), reverse=True)
    return render(request, "wiki.html", world=dict(world), groups=groups,
                  cutoff_counts=cutoff_counts,
                  dormant=dormant, counts=counts, total=total, threads=threads,
                  type_order=web.type_order(world_id), featured=featured,
                  group_list=group_list,
                  dismissed_groups=dismissed_groups, asof=asof_state,
                  asof_options=asof_options,
                  featured_portrait=(featured and portrait_file(featured["id"]) is not None))


@router.post("/world/{world_id}/entities/new")
def entity_create(world_id: int, name: str = Form(...), etype: str = Form("character"),
                  aliases: str = Form(""), summary: str = Form("")):
    with db_conn() as con:
        if etype not in ("character", "species", "location", "faction",
                         "concept", "item"):
            etype = "character"
        cur = con.execute(
            # He typed it, so nothing has to rule on it.
            "INSERT INTO entities (world_id, type, name, status, summary, created_at) "
            "VALUES (?, ?, ?, 'canon', ?, ?)",
            (world_id, etype, name.strip(), summary.strip(), time.time()))
        eid = cur.lastrowid
        for a in aliases.split(","):
            if a.strip():
                con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias, approved) "
                            "VALUES (?, ?, 1)", (eid, a.strip()))
        con.commit()
        mentions.reindex_world(con, world_id)
        pages.save_page(con, eid, pages.render_stub(con, eid), "stub")
    return RedirectResponse(f"/world/{world_id}/entity/{eid}/claim", status_code=303)


def _claimable_facts(con, world_id: int, entity_id: int) -> list[dict]:
    """Canon facts on OTHER entities whose text mentions this entity's name or
    an alias. Pure string matching; the author decides what actually moves."""
    names = [con.execute("SELECT name FROM entities WHERE id=?",
                         (entity_id,)).fetchone()["name"]]
    names += [r["alias"] for r in con.execute(
        "SELECT alias FROM aliases WHERE entity_id=?", (entity_id,)).fetchall()]
    seen: set[int] = set()
    out = []
    for n in names:
        if len(n.strip()) < 3:
            continue
        for f in con.execute(
            "SELECT f.id, f.statement, e.name AS owner, c.ordinal, c.label FROM facts f "
            "JOIN entities e ON f.entity_id=e.id "
            "LEFT JOIN chapters c ON f.chapter_id=c.id "
            "WHERE e.world_id=? AND f.entity_id != ? AND f.status='canon' "
            "AND f.statement LIKE ? COLLATE NOCASE",
            (world_id, entity_id, f"%{n.strip()}%")).fetchall():
            if f["id"] not in seen:
                seen.add(f["id"])
                out.append(dict(f))
    out.sort(key=lambda f: (f["ordinal"] or 0))
    return out


@router.get("/world/{world_id}/entity/{entity_id}/claim", response_class=HTMLResponse)
def claim_view(request: Request, world_id: int, entity_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        entity = get_or_404(con.execute(
            "SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone(), "entity")
        facts = _claimable_facts(con, world_id, entity_id)
    return render(request, "claim.html", world=dict(world), entity=dict(entity),
                  facts=facts)


@router.post("/world/{world_id}/entity/{entity_id}/claim")
def claim_apply(world_id: int, entity_id: int, fact_ids: list[int] = Form([])):
    if not fact_ids:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "Tick the facts to claim first.", "warning")
    with db_conn() as con:
        q = ",".join("?" * len(fact_ids))
        owners = [r["entity_id"] for r in con.execute(
            f"SELECT DISTINCT entity_id FROM facts WHERE id IN ({q})", fact_ids).fetchall()]
        cur = con.execute(f"UPDATE facts SET entity_id=? WHERE id IN ({q})",
                          (entity_id, *fact_ids))
        con.commit()
        # Refresh stubs on both sides so the moved facts show immediately.
        for eid in [entity_id, *owners]:
            _refresh_stub_if_stub(con, eid)
    n = cur.rowcount
    return web.flash(
        f"/world/{world_id}/entity/{entity_id}",
        f"{n} fact{'' if n == 1 else 's'} claimed." if n
        else "Those facts are gone, so nothing was claimed.",
        "success" if n else "info")


@router.get("/world/{world_id}/entity/{entity_id}/rewrite",
            response_class=HTMLResponse)
def entity_rewrite(request: Request, world_id: int, entity_id: int):
    """What the last rewrite changed. Read-only, from `pages.prior_html`,
    which has been stored on every regenerate since the column existed and
    read by nothing until now."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        e = get_or_404(con.execute("SELECT id, name FROM entities WHERE id=?",
                                   (entity_id,)).fetchone(), "entity")
        changes = pages.page_changes(con, entity_id)
    return render(request, "rewrite.html", world=dict(world), e=dict(e),
                  ch=changes)


@router.get("/world/{world_id}/entity/{entity_id}", response_class=HTMLResponse)
def entity_page(request: Request, world_id: int, entity_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        get_or_404(con.execute("SELECT id FROM entities WHERE id=? AND world_id=?",
                               (entity_id, world_id)).fetchone(), "entity")
        asof_state = asof.get(request, con, world_id)
        allowed = asof_state["allowed"] if asof_state else None
        view = pages.entity_view(con, entity_id, world_id, allowed=allowed)
        view["entity"] = dict(view["entity"])
        prose_model = ai.prose_model(con)
        others = [dict(r) for r in con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND status != 'obsolete' "
            "AND id != ? ORDER BY name COLLATE NOCASE", (world_id, entity_id)).fetchall()]
        obsolete_facts = [dict(r) for r in con.execute(
            "SELECT f.id, f.statement, c.ordinal, c.label FROM facts f "
            "LEFT JOIN chapters c ON f.chapter_id=c.id "
            "WHERE f.entity_id=? AND f.status='obsolete' ORDER BY c.ordinal",
            (entity_id,)).fetchall()]
        # This entity's groups (from the persistent table), for the categories
        # footer. Group names come from the full corpus: hidden in as-of mode.
        my_groups = [] if asof_state else grouping.entity_groups(con, entity_id)
        # What writing THIS article would weigh on each configured backend.
        # Author-only, and the same estimate the generate gate will apply.
        gen_est = None
        if not asof_state:
            gen_raw = budget.prose_estimate(con, entity_id)
            gen_est = budget.estimate_run(con, [], task="prose",
                                          raw_tokens=gen_raw, calls=1)
        # What each Length setting actually buys for THIS entity, so the
        # control names real numbers instead of describing itself.
        gen_lengths = {}
        if not asof_state:
            gctx = pages._entity_context(con, entity_id)
            gfacts = gctx["facts"]
            n_ch = con.execute("SELECT COUNT(*) n FROM mentions WHERE entity_id=?",
                               (entity_id,)).fetchone()["n"]
            n_m = con.execute("SELECT COALESCE(SUM(count),0) n FROM mentions "
                              "WHERE entity_id=?", (entity_id,)).fetchone()["n"]
            for name, d in pages.DEPTHS.items():
                gen_lengths[name] = {
                    "words": pages.word_target(len(gfacts), n_ch, n_m, d),
                    "scenes": pages.key_fact_count(gfacts, d),
                }
        # Retirement select: the world reading order, labeled by ordinal.
        order = mentions.reading_order(con, world_id)
        q_ord = ",".join("?" * len(order)) or "0"
        ord_by_id = {r["id"]: r["ordinal"] for r in con.execute(
            f"SELECT id, ordinal FROM chapters WHERE id IN ({q_ord})", order)}
        chapter_options = [{"id": cid, "label": f"Ch {ord_by_id[cid]}"}
                           for cid in order if cid in ord_by_id]
        # THE PICKER'S LISTS (plan 9.4): the kinds this world allows, the
        # relationship vocabulary, who says each situational alias, and the
        # chapter choices with their current labels.
        labels = web.type_labels(world_id)
        kind_options = [{"id": k, "label": labels.get(k, k)}
                        for k in extract.allowed_types(con, world_id)]
        # HOW A TIE READS, not what it is called in the code. `pet` is
        # a name for a programmer; "keeps" is what a writer is
        # choosing between, and `ties.reads` is the same wording the
        # queue card, the entity page and the article prompt use.
        rel_type_options = [{"id": t.name, "label": t.reads or t.name}
                            for t in ties.AUTHOR_TABLE]
        alias_speakers: dict = {}
        for r in con.execute(
                "SELECT u.alias_id, e.id, e.name FROM alias_uses u "
                "JOIN aliases a ON a.id=u.alias_id "
                "JOIN entities e ON e.id=u.speaker_id "
                "WHERE a.entity_id=? GROUP BY u.alias_id, e.id "
                "ORDER BY e.name COLLATE NOCASE", (entity_id,)):
            alias_speakers.setdefault(r["alias_id"], []).append(
                {"id": r["id"], "name": r["name"]})
        # The reading copy has its pictures; the stored article never does.
        view["gallery"] = ""
        if allowed is None:
            view["page_marked"], view["gallery"] = pictures.place(
                view["page_marked"], infobox.pictures(con, entity_id))
        by_id = {c["id"]: c["label"] for c in chapter_options}
        debut_label = by_id.get(view["entity"].get("debut_chapter"),
                                "from the start")
        retire_label = by_id.get(view["entity"].get("retired_after_chapter"),
                                 "never")
    page = render(request, "entity.html", world=dict(world), v=view,
                  prose_model=prose_model, others=others, my_groups=my_groups,
                  obsolete_facts=obsolete_facts, asof=asof_state,
                  gen_est=gen_est, chapter_options=chapter_options,
                  gen_lengths=gen_lengths,
                  gen_depths=__import__(
                      "wikimatica.call_depth", fromlist=["call_depth"]
                  ).offered(),
                  portrait=portrait_file(entity_id) is not None,
                  kind_options=kind_options,
                  rel_type_options=rel_type_options,
                  alias_speakers=alias_speakers,
                  debut_label=debut_label, retire_label=retire_label)
    # RECENT ARTICLES: ids only, per world, newest first. The sidebar lists
    # them from the next page on.
    page.set_cookie(f"recent_{world_id}", ".".join(
        str(i) for i in web.recent_ids(
            request.cookies.get(f"recent_{world_id}", ""), entity_id)),
        max_age=60 * 60 * 24 * 90, samesite="lax")
    return page


@router.get("/world/{world_id}/entity/{entity_id}/preview.json")
def entity_preview(request: Request, world_id: int, entity_id: int):
    """Small payload for hover-preview cards on entity links."""
    with db_conn() as con:
        e = con.execute(
            "SELECT e.id, e.name, e.type, e.summary, e.narrative_status, "
            "p.kind AS page_kind FROM entities e "
            "LEFT JOIN pages p ON p.entity_id=e.id WHERE e.id=? AND e.world_id=?",
            (entity_id, world_id)).fetchone()
        if not e:
            return JSONResponse({"error": "no such entity"}, status_code=404)
        asof_state = asof.get(request, con, world_id)
        if asof_state:
            visible = asof.visible_entities(con, world_id, asof_state["allowed"])
            if entity_id not in visible:
                return JSONResponse({"error": "not yet introduced"}, status_code=404)
        mrows = con.execute(
            "SELECT chapter_id, count FROM mentions WHERE entity_id=?",
            (entity_id,)).fetchall()
        if asof_state:
            mrows = [m for m in mrows if m["chapter_id"] in asof_state["allowed"]]
        payload = {
            "name": e["name"], "type": e["type"],
            # Summaries and status are written from the full corpus: spoilers.
            "summary": None if asof_state else (e["summary"] or None),
            "narrative_status": None if asof_state else (e["narrative_status"] or None),
            "page_kind": e["page_kind"] or "stub",
            "mentions": sum(m["count"] for m in mrows),
            "chapters": len(mrows),
            "portrait": f"/portraits/{entity_id}" if portrait_file(entity_id) else None,
        }
    return JSONResponse(payload)


@router.get("/world/{world_id}/entity/{entity_id}/graph.json")
def entity_ego_graph(request: Request, world_id: int, entity_id: int):
    """One-hop neighborhood graph: this entity, its partners, and every
    relationship among that set."""
    from .. import graphdata
    with db_conn() as con:
        asof_state = asof.get(request, con, world_id)
        payload = graphdata.build(
            con, world_id, center=entity_id, statuses=("active", "dormant"),
            allowed=asof_state["allowed"] if asof_state else None)
    return JSONResponse(payload)


@router.post("/world/{world_id}/entity/{entity_id}/portrait")
async def portrait_upload(request: Request, world_id: int, entity_id: int,
                          portrait: UploadFile = File(...)):
    ext = ("." + portrait.filename.rsplit(".", 1)[-1].lower()
           if portrait.filename and "." in portrait.filename else "")
    if ext not in PORTRAIT_EXTS:
        return web.notice(
            request, "blocked", "That image type is not supported.",
            remedy=f"Save the picture as one of {', '.join(PORTRAIT_EXTS)} "
                   "and upload it again.",
            actions=[{"href": f"/world/{world_id}/entity/{entity_id}",
                      "label": "Back to the entity"}],
            status_code=400)
    web.PORTRAITS_DIR.mkdir(exist_ok=True)
    existing = portrait_file(entity_id)
    if existing:
        existing.unlink(missing_ok=True)
    data = await portrait.read()
    (web.PORTRAITS_DIR / f"{entity_id}{ext}").write_bytes(data)
    return RedirectResponse(f"/world/{world_id}/entity/{entity_id}", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/portrait/delete")
def portrait_delete(world_id: int, entity_id: int):
    p = portrait_file(entity_id)
    if not p:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "There was no portrait to remove.", "info")
    p.unlink(missing_ok=True)
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     "Portrait removed.", "success")


@router.get("/portraits/{entity_id}")
def portrait_serve(entity_id: int):
    p = portrait_file(entity_id)
    if not p:
        # Deliberately NOT the shared notice page: this route is an <img> src,
        # so the caller wants image bytes or a 404, never a rendered page. The
        # missing portrait is handled by the page that embeds it.
        return HTMLResponse("not found", status_code=404)
    return FileResponse(p)


def _estimate_page_seconds(con, model: str) -> int:
    """Moved to budget.page_eta_seconds so every router shares it."""
    return budget.page_eta_seconds(con, model)


@router.post("/world/{world_id}/entity/{entity_id}/generate")
def entity_generate(request: Request, world_id: int, entity_id: int,
                    model: str = Form(...), override: bool = Form(False),
                 confirm: bool = Form(False),
                    length: str = Form("standard"),
                    depth: str = Form("")):
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        # Same estimate the Generation tab previewed, so what it showed as
        # fitting is what actually launches.
        raw = budget.prose_estimate(con, entity_id)
        allowed, reason = budget.check(con, raw, model, override)
        if not allowed:
            if wants_json:
                return JSONResponse({"error": reason}, status_code=409)
            return web.over_cap(request, reason,
                                f"/world/{world_id}/entity/{entity_id}",
                                "Back to the entity")
        est = _estimate_page_seconds(con, model)
    length_scale = pages.DEPTHS.get(length, 1.0)
    # BLANK MEANS THE PROFILE DECIDES, which is what it did before this
    # control existed. A named level is a per-run override, and outranks it
    # exactly as a run-layer dial outranks a profile everywhere else.
    run_id = runner.start_generate(world_id, [entity_id], model, override,
                                   length_scale, confirmed=confirm,
                                   call_depth=depth)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/entity/{entity_id}", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/consolidate")
def entity_consolidate(request: Request, world_id: int, entity_id: int,
                       model: str = Form(""), override: bool = Form(False),
                 confirm: bool = Form(False)):
    """The record-judging pass, deliberately NOT part of writing the article:
    mechanical detection picks the candidates, one small call rules on each,
    and every ruling lands in the Queue rather than in the facts table."""
    with db_conn() as con:
        get_or_404(con.execute("SELECT id FROM entities WHERE id=? AND world_id=?",
                               (entity_id, world_id)).fetchone(), "entity")
        picked = model.strip() or ai.utility_model(con)
        s = consolidate.sort_out_entity(con, None, entity_id, picked, override)
    bits = []
    if s["duplicates"]:
        bits.append(f"{s['duplicates']} duplicate group(s) queued")
    if s["debatable"]:
        bits.append(f"{s['debatable']} debatable group(s) queued")
    if s["distinct"]:
        bits.append(f"{s['distinct']} group(s) ruled distinct and remembered")
    if s.get("clarified"):
        bits.append(f"{s['clarified']} clearer wording(s) proposed")
    if s.get("clarify_skipped"):
        bits.append(f"{s['clarify_skipped']} more await the next run")
    if s.get("relationships"):
        bits.append(f"{s['relationships']} relationship(s) rebuilt")
    if s.get("spinoffs"):
        bits.append(f"{s['spinoffs']} spin-off(s) proposed")
    if s.get("stale_chapters"):
        bits.append(f"{s['stale_chapters']} rewritten chapter(s) flagged")
    if s.get("extraction_holes"):
        bits.append(f"{s['extraction_holes']} under-scanned chapter(s) flagged")
    if s.get("orphans"):
        bits.append(f"{s['orphans']} orphaned row(s) cleared")
    msg = ("Consolidation: " + "; ".join(bits) + ". Nothing was retired."
           if bits else "Consolidation found nothing to rule on.")
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "msg": msg, **s})
    return RedirectResponse(
        f"/world/{world_id}/entity/{entity_id}?msg={quote(msg)}", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/edit")
def entity_edit(world_id: int, entity_id: int, body: str = Form(...)):
    with db_conn() as con:
        pages.save_page(con, entity_id, pages.sanitize_html(body), "manual")
    # Worth saying out loud rather than just saving: this is the moment the
    # article stops being regenerated and becomes the author's to maintain.
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     "Article saved. It is yours now, and generation will not "
                     "overwrite it.", "success")


@router.post("/world/{world_id}/entity/{entity_id}/section")
def section_edit(request: Request, world_id: int, entity_id: int,
                 section_index: int = Form(...), html_body: str = Form(...)):
    """In-place edit of one article section (0 = the lead, then one per h2).
    On a written article the section becomes the author's and the rest can
    still be rewritten; on a stub the whole page becomes manual."""
    with db_conn() as con:
        ok = pages.splice_section(con, entity_id, section_index, html_body)
        row = con.execute("SELECT kind FROM pages WHERE entity_id=?",
                          (entity_id,)).fetchone()
        still_written = bool(row) and row["kind"] == "prose"
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": ok}, status_code=200 if ok else 400)
    if not ok:
        return web.flash(
            f"/world/{world_id}/entity/{entity_id}",
            "That section could not be saved: the article has changed "
            "underneath this edit.",
            "blocked")
    return web.flash(
        f"/world/{world_id}/entity/{entity_id}",
        "Section saved. A rewrite will keep this section and update the rest."
        if still_written else
        "Section saved. The article is yours now, and generation will not "
        "overwrite it.", "success")


@router.post("/world/{world_id}/entity/{entity_id}/section/release")
def section_release(world_id: int, entity_id: int, key: str = Form("")):
    """Hand an edited section back: the next rewrite may replace it."""
    with db_conn() as con:
        pages.release_section(con, entity_id, key)
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     "Released. The next rewrite may replace it.", "success")


@router.post("/world/{world_id}/entity/{entity_id}/status")
def entity_status(world_id: int, entity_id: int,
                  entity_state: str = Form(...)):
    """Onstage or offstage. NOT the same axis as `status`, which says whether
    the row has been ruled on - an entity can be provisional and onstage, or
    canon and dormant, and conflating the two is what the split undid."""
    with db_conn() as con:
        if entity_state not in ("active", "dormant"):
            return web.flash(f"/world/{world_id}/entity/{entity_id}",
                             f"“{entity_state}” is not a state an entity can be in.",
                             "blocked")
        con.execute("UPDATE entities SET entity_state=? WHERE id=?",
                    (entity_state, entity_id))
        con.commit()
    said = ("Marked dormant. It stays on the record but drops out of the "
            "staleness table." if entity_state == "dormant"
            else "Marked active again.")
    return web.flash(f"/world/{world_id}/entity/{entity_id}", said, "success")


@router.post("/world/{world_id}/entity/{entity_id}/narrative_status")
def entity_narrative_status(world_id: int, entity_id: int,
                            narrative_status: str = Form("")):
    with db_conn() as con:
        con.execute("UPDATE entities SET narrative_status=? WHERE id=?",
                    (narrative_status.strip(), entity_id))
        con.commit()
        # In-world status shows on the stub too; refresh unless prose/manual.
        _refresh_stub_if_stub(con, entity_id)
    said = (f"In-world status set to “{narrative_status.strip()}”."
            if narrative_status.strip() else "In-world status cleared.")
    return web.flash(f"/world/{world_id}/entity/{entity_id}", said, "success")


# ---------- Batch operations ----------

@router.post("/world/{world_id}/batch_generate")
def batch_generate(request: Request, world_id: int, min_mentions: int = Form(20),
                   model: str = Form(""), override: bool = Form(False),
                 confirm: bool = Form(False)):
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        model = model or ai.prose_model(con)
        candidates_ = [r["id"] for r in con.execute(
            "SELECT e.id, COALESCE(SUM(m.count),0) n FROM entities e "
            "LEFT JOIN mentions m ON m.entity_id=e.id "
            "LEFT JOIN pages p ON p.entity_id=e.id "
            "WHERE e.world_id=? AND e.entity_state='active' "
            "AND (p.kind IS NULL OR p.kind='stub') "
            "GROUP BY e.id HAVING n >= ?", (world_id, min_mentions)).fetchall()]
        if not candidates_:
            msg = ("No candidates: every active entity above that mention "
                   "threshold already has an article.")
            if wants_json:
                return JSONResponse({"error": msg}, status_code=409)
            return web.flash(f"/world/{world_id}/wiki", msg, "info")
        raw = sum(budget.prose_estimate(con, eid) for eid in candidates_)
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.page_eta_seconds(con, model) * len(candidates_)
    if not allowed:
        if wants_json:
            return JSONResponse({"error": f"({len(candidates_)} articles) {reason}"},
                                status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/wiki",
                            "Back to the wiki",
                            scope=f"({len(candidates_)} articles) ")
    run_id = runner.start_generate(world_id, candidates_, model, override, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/batch_regenerate_outdated")
def batch_regenerate_outdated(request: Request, world_id: int,
                              min_changes: int = Form(3),
                              model: str = Form(""), override: bool = Form(False),
                 confirm: bool = Form(False)):
    with db_conn() as con:
        model = model or ai.prose_model(con)
        outdated = pages.outdated_counts(con, world_id)
        # ADDED PLUS REMOVED, which is what `outdated_counts` returns and
        # what the form now says: a fact the article rests on and the record
        # has withdrawn leaves it as out of date as a fact recorded since.
        targets = [eid for eid, n in outdated.items() if n >= min_changes]
        wants_json = "application/json" in request.headers.get("accept", "")
        if not targets:
            msg = f"No articles have {min_changes}+ fact changes."
            if wants_json:
                return JSONResponse({"error": msg}, status_code=409)
            return web.flash(f"/world/{world_id}/wiki", msg, "info")
        raw = sum(budget.prose_estimate(con, eid) for eid in targets)
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.page_eta_seconds(con, model) * len(targets)
    if not allowed:
        if wants_json:
            return JSONResponse({"error": f"({len(targets)} articles) {reason}"},
                                status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/wiki",
                            "Back to the wiki",
                            scope=f"({len(targets)} articles) ")
    run_id = runner.start_generate(world_id, targets, model, override, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/generate_selected")
def generate_selected(request: Request, world_id: int,
                      entity_ids: list[int] = Form(...),
                      model: str = Form(""), override: bool = Form(False),
                 confirm: bool = Form(False)):
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        model = model or ai.prose_model(con)
        raw = sum(budget.prose_estimate(con, eid) for eid in entity_ids)
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.page_eta_seconds(con, model) * len(entity_ids)
    if not allowed:
        if wants_json:
            return JSONResponse({"error": f"({len(entity_ids)} articles) {reason}"},
                                status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/wiki",
                            "Back to the wiki",
                            scope=f"({len(entity_ids)} articles) ")
    run_id = runner.start_generate(world_id, entity_ids, model, override, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.post("/world/{world_id}/batch_summaries")
def batch_summaries(request: Request, world_id: int, model: str = Form(""),
                    override: bool = Form(False),
                 confirm: bool = Form(False)):
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        model = model or ai.utility_model(con)
        n = con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=? AND entity_state='active'",
                        (world_id,)).fetchone()["n"]
        raw = 400 * n
        allowed, reason = budget.check(con, raw, model, override)
        est = budget.eta_seconds(con, model, raw, max(1, n // 30))
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return web.over_cap(request, reason, f"/world/{world_id}/wiki",
                            "Back to the wiki")
    run_id = runner.start_summaries(world_id, model, override, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


# ---------- Approval queue ----------

@router.get("/world/{world_id}/queue/classic", response_class=HTMLResponse)
def queue(request: Request, world_id: int):
    """The entity queue. STILL LIVE, and deliberately.

    MOVED OFF `/world/{id}/queue` on 2026-09-01, his ruling that legacy
    retires - the unified queue took that URL, which is where the sidebar
    points and where he expects the Queue to be. This screen keeps working at
    `/classic` until the fourteen features listed below are ported, and the
    unified queue links to it by name so nothing here is unreachable in the
    meantime. Retiring it is deleting this function, and that is the last step
    rather than the first: unifying by REMOVING function is the one thing he
    ruled against.

    His ruling is to unify - *"make sure you unify all the existing queues so
    they can all do everything and do it well"* - and the second half of that
    sentence is what keeps this here for now. `/queue` holds every kind and
    takes the same rulings, but this screen still does four things it does
    not: it shows a duplicate hint IN PLACE with the name it collides with,
    it surfaces spin-off proposals, it lets a type be corrected while ruling,
    and it sets an alias's kind in the same click.

    Redirecting before those are ported would unify by REMOVING function,
    which is the opposite of what he asked for. The banner at the top of this
    screen points at the unified queue meanwhile.
    """
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        pending = []
        for e in con.execute(
            "SELECT * FROM entities WHERE world_id=? AND status='provisional' ORDER BY id",
            (world_id,)).fetchall():
            aliases = [r["alias"] for r in con.execute(
                "SELECT alias FROM aliases WHERE entity_id=?", (e["id"],)).fetchall()]
            sp = con.execute(
                "SELECT sp.reason, sp.fact_ids, se.name AS source_name FROM spinoff_proposals sp "
                "JOIN entities se ON sp.source_entity_id=se.id WHERE sp.entity_id=?",
                (e["id"],)).fetchone()
            spinoff = None
            if sp:
                fact_ids = json.loads(sp["fact_ids"])
                q2 = ",".join("?" * len(fact_ids)) or "0"
                facts = [r["statement"] for r in con.execute(
                    f"SELECT statement FROM facts WHERE id IN ({q2})", fact_ids).fetchall()]
                spinoff = {"source": sp["source_name"], "reason": sp["reason"],
                           "facts": facts}
            dup_name = None
            if e["dup_hint_entity_id"]:
                row = con.execute("SELECT name FROM entities WHERE id=?",
                                  (e["dup_hint_entity_id"],)).fetchone()
                dup_name = row["name"] if row else None
            pending.append({**dict(e), "aliases": aliases, "spinoff": spinoff,
                            "dup_name": dup_name})
        # One grouped picker serves every card's merge dialog, so the settled
        # cast is fetched once no matter how big the queue is. `canon` only:
        # the other cards on this page are themselves unruled, and offering
        # one queued entity as the home for another is not a decision.
        groups = web.entity_groups(con, world_id, lifecycle=("canon",))
        proposals = authority.pending(con, world_id)
        # Alias triage: names scans collected that are NOT mechanical variants
        # of the entity's own name (those auto-approve). Pending entities'
        # aliases are ruled with the entity itself, so they stay out.
        pending_aliases = [dict(r) for r in con.execute(
            "SELECT a.id AS rid, a.alias, e.id AS eid, e.name "
            "FROM aliases a JOIN entities e ON a.entity_id=e.id "
            "WHERE e.world_id=? AND a.approved=0 AND e.status != 'obsolete' "
            "ORDER BY e.name COLLATE NOCASE, a.alias COLLATE NOCASE",
            (world_id,)).fetchall()]
    ptypes = sorted({p["type"] for p in pending})
    # ?refine=1,2,3 arrives from an approve redirect: the page offers a
    # one-click refine over exactly the just-approved entities.
    refine_ids = [i for i in request.query_params.get("refine", "").split(",")
                  if i.isdigit()]
    return render(request, "queue.html", world=dict(world), pending=pending,
                  groups=groups, proposals=proposals, ptypes=ptypes,
                  pending_aliases=pending_aliases, refine_ids=refine_ids,
                  etypes=web.type_order(world_id))


def _pop_spinoff(con, entity_id: int):
    """Fetch-and-delete the spin-off proposal for a queued entity, if any.
    Deleted up front so entity deletion (reject) never trips the FK."""
    sp = con.execute("SELECT source_entity_id, fact_ids FROM spinoff_proposals "
                     "WHERE entity_id=?", (entity_id,)).fetchone()
    con.execute("DELETE FROM spinoff_proposals WHERE entity_id=?", (entity_id,))
    return sp


def _approve_pending(con, world_id: int, entity_id: int,
                     etype: str | None = None) -> None:
    """Promote one queued entity to active. Shared by the per-card button and
    the bulk bar so the two can't drift. Deliberately does NOT reindex — a
    bulk run reindexes once at the end instead of once per entity."""
    if etype and etype in web.type_order(world_id):
        con.execute("UPDATE entities SET type=? WHERE id=?", (etype, entity_id))
    # ONE APPROVAL, wherever it is pressed. This screen and the two rebuilt
    # views had separate implementations of what approving an entity MEANS,
    # and they disagreed: `review.approve` set the row canon and stopped, so
    # an entity ruled there came out with no article, its aliases still
    # waiting, and a spin-off's facts still under the entity they were being
    # taken off. Two copies of a ruling is how the two `entity_check` branches
    # came to mean opposite things; this screen is retiring, and until it does
    # it must not be a second definition.
    #
    # `propagate=False`: this button rules on the row in front of him. The
    # card view's near-duplicate propagation is its own affordance.
    source = None
    sp = con.execute("SELECT source_entity_id FROM spinoff_proposals "
                     "WHERE entity_id=?", (entity_id,)).fetchone()
    if sp:
        source = sp["source_entity_id"]
    review.approve(con, "entity", entity_id, world_id=world_id,
                   propagate=False)
    # The SOURCE's stub is this screen's own extra, and it stays here: it is
    # about the entity the facts left, which `review.approve` has no reason to
    # know about.
    if source:
        _refresh_stub_if_stub(con, source)
    con.commit()


def _reject_pending(con, world_id: int, entity_id: int) -> None:
    """Drop one queued entity and everything extracted for it, remembering the
    name in tombstones so a rerun doesn't re-propose it."""
    # ONE REJECTION, for the same reason as approval above - and this one is
    # the stricter of the two: `review.reject` also clears the CITATIONS of
    # every fact and relationship it deletes, which this copy never did.
    # `citations` has no foreign key (one table cites four kinds), so those
    # rows survived their subject and SQLite handed the freed ids to the next
    # fact along - a claim inheriting a dead one's evidence. `purge_orphans`
    # sweeps it at startup, which means the record was briefly wrong rather
    # than permanently, but rejecting is not supposed to need a sweep.
    #
    # The article goes with the entity. Deleting it here first meant undo had
    # no copy of it to put back.
    review.reject(con, "entity", entity_id, world_id=world_id,
                  propagate=False)


def _needs_own_ruling(con, row) -> bool:
    """A queued entity the bulk approve refuses to touch: a duplicate hint or
    a spin-off proposal is precisely the case a human has to look at."""
    return bool(row["dup_hint_entity_id"]) or bool(con.execute(
        "SELECT 1 FROM spinoff_proposals WHERE entity_id=?", (row["id"],)).fetchone())


@router.post("/world/{world_id}/aliases/bulk")
async def aliases_bulk(request: Request, world_id: int, action: str = Form(...),
                       alias_ids: list[int] = Form([])):
    """Rule on a run of pending aliases at once. Each row carries a kind
    (kind_<id> = always | situational | misspelling), so approving can mark a
    name as only-applies-sometimes or as a typo in the same click. Rejection
    tombstones the name so a rerun never re-proposes it. Either way the
    mention index rebuilds — situational aliases stop counting raw hits, and
    a removed alias's counts vanish."""
    form = await request.form()
    kinds = {int(k[5:]): v for k, v in form.items()
             if k.startswith("kind_") and k[5:].isdigit()
             and v in ("always", "situational", "misspelling")}
    done, tallies = 0, {"situational": 0, "misspelling": 0}
    with db_conn() as con:
        rows = con.execute(
            "SELECT a.id AS rid, a.entity_id, a.alias FROM aliases a "
            "JOIN entities e ON a.entity_id=e.id WHERE e.world_id=? "
            "AND a.approved=0 AND a.id IN (%s)"
            % (",".join("?" * len(alias_ids)) or "0"),
            (world_id, *alias_ids)).fetchall()
        for r in rows:
            if action == "approve":
                kind = kinds.get(r["rid"], "always")
                con.execute(
                    "UPDATE aliases SET approved=1, misspelling=?, scope=? "
                    "WHERE id=?",
                    (1 if kind == "misspelling" else 0,
                     "situational" if kind == "situational" else "always",
                     r["rid"]))
                if kind in tallies:
                    tallies[kind] += 1
                done += 1
            elif action == "reject":
                con.execute(
                    "INSERT OR IGNORE INTO tombstones (world_id, kind, entity_id, "
                    "value, created_at) VALUES (?, 'alias', ?, ?, ?)",
                    (world_id, r["entity_id"], r["alias"], time.time()))
                con.execute("DELETE FROM aliases WHERE id=?", (r["rid"],))
                done += 1
        con.commit()
        if done:
            mentions.reindex_world(con, world_id)
    verb = "approved" if action == "approve" else "rejected"
    msg = f"{done} alias{'' if done == 1 else 'es'} {verb}."
    extras = [f"{n} {k}" for k, n in tallies.items() if n]
    if extras:
        msg = msg[:-1] + f" ({', '.join(extras)})."
    return RedirectResponse(f"/world/{world_id}/queue/classic?msg={quote(msg)}",
                            status_code=303)


# Registered BEFORE /queue/{entity_id}: FastAPI matches in registration order,
# and the literal path would otherwise be eaten by the int converter.
@router.post("/world/{world_id}/queue/classic/bulk")
def queue_bulk(world_id: int, action: str = Form(...),
               entity_ids: list[int] = Form([])):
    """Rule on a run of queued entities at once. Approval SKIPS anything
    carrying a duplicate hint or a spin-off proposal and says how many it
    passed over — promoting those without a look is the exact mistake this
    queue exists to prevent. Rejection has no carve-out: clearing junk in
    bulk is the point."""
    done = skipped = 0
    approved_ids: list[int] = []
    with db_conn() as con:
        for eid in entity_ids:
            row = con.execute(
                "SELECT id, dup_hint_entity_id FROM entities WHERE id=? AND "
                "world_id=? AND status='provisional'",
                (eid, world_id)).fetchone()
            if not row:
                continue
            if action == "approve":
                if _needs_own_ruling(con, row):
                    skipped += 1
                    continue
                _approve_pending(con, world_id, eid)
                approved_ids.append(eid)
                done += 1
            elif action == "reject":
                _reject_pending(con, world_id, eid)
                done += 1
        con.commit()
        if done:
            mentions.reindex_world(con, world_id)
    verb = "approved" if action == "approve" else "rejected"
    msg = f"{done} entit{'y' if done == 1 else 'ies'} {verb}."
    if skipped:
        msg += (f" {skipped} left for you — a duplicate hint or spin-off "
                "needs ruling one at a time.")
    # The natural next step after approving cast is refining them — the queue
    # page turns this into a one-click chip.
    chip = ("&refine=" + ",".join(map(str, approved_ids))) if approved_ids else ""
    return RedirectResponse(f"/world/{world_id}/queue/classic?msg={quote(msg)}{chip}",
                            status_code=303)


@router.post("/world/{world_id}/queue/classic/{entity_id}")
def queue_action(world_id: int, entity_id: int, action: str = Form(...),
                 etype: str = Form(None), merge_into: int = Form(None),
                 misspelling: bool = Form(False)):
    with db_conn() as con:
        row = con.execute("SELECT name FROM entities WHERE id=?",
                          (entity_id,)).fetchone()
        who = f"“{row['name']}”" if row else "That entity"
        if action == "approve":
            _approve_pending(con, world_id, entity_id, etype)
            msg, sev = f"{who} approved and added to the wiki.", "success"
        elif action == "reject":
            _reject_pending(con, world_id, entity_id)
            msg, sev = (f"{who} rejected. It will not be offered again.",
                        "success")
        elif action == "merge" and merge_into:
            _pop_spinoff(con, entity_id)
            mentions.merge_entities(con, world_id, entity_id, merge_into,
                                    as_misspelling=misspelling)
            into = con.execute("SELECT name FROM entities WHERE id=?",
                               (merge_into,)).fetchone()
            msg = (f"{who} merged into “{into['name']}”." if into
                   else f"{who} merged.")
            sev = "success"
        elif action == "merge":
            msg, sev = ("Pick the entity to merge into first.", "warning")
        else:
            msg, sev = (f"“{action}” is not something the Queue can do.",
                        "blocked")
        con.commit()
        mentions.reindex_world(con, world_id)
    chip = f"?refine={entity_id}" if action == "approve" else ""
    return web.flash(f"/world/{world_id}/queue/classic{chip}", msg, sev)


@router.post("/world/{world_id}/entity/{entity_id}/debut")
def entity_debut(world_id: int, entity_id: int, chapter_id: str = Form("")):
    """Set (or clear, with a blank) the chapter this entity first appears in.
    Earlier chapters stop attributing facts, aliases, relationships, and
    mentions to it — the mirror of retirement, for cast that splits off,
    is born, or is created partway through. The mention index rebuilds."""
    cid = int(chapter_id) if chapter_id.strip().isdigit() else None
    with db_conn() as con:
        e = get_or_404(con.execute(
            "SELECT id, name FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        if cid is not None and not con.execute(
                "SELECT 1 FROM chapters c JOIN works w ON c.work_id=w.id "
                "JOIN stories s ON w.story_id=s.id WHERE c.id=? AND s.world_id=?",
                (cid, world_id)).fetchone():
            cid = None
        con.execute("UPDATE entities SET debut_chapter=? WHERE id=?",
                    (cid, entity_id))
        con.commit()
        mentions.reindex_world(con, world_id)
        if cid is not None:
            row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                              (cid,)).fetchone()
            msg = (f"{e['name']} first appears in Ch {row['ordinal']} — earlier "
                   "chapters stop attributing to this page.")
        else:
            msg = f"{e['name']} has no set first appearance; it was cleared."
    return RedirectResponse(
        f"/world/{world_id}/entity/{entity_id}?msg={quote(msg)}",
        status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/retire")
def entity_retire(world_id: int, entity_id: int, chapter_id: str = Form("")):
    """Set (or clear, with a blank) the chapter after which this entity's
    active life ends: later chapters stop attributing facts, aliases,
    relationships, and mentions to it — for cast that splits, dies, or
    becomes someone else. The mention index rebuilds to match."""
    cid = int(chapter_id) if chapter_id.strip().isdigit() else None
    with db_conn() as con:
        e = get_or_404(con.execute(
            "SELECT id, name FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        if cid is not None and not con.execute(
                "SELECT 1 FROM chapters c JOIN works w ON c.work_id=w.id "
                "JOIN stories s ON w.story_id=s.id WHERE c.id=? AND s.world_id=?",
                (cid, world_id)).fetchone():
            cid = None
        con.execute("UPDATE entities SET retired_after_chapter=? WHERE id=?",
                    (cid, entity_id))
        con.commit()
        mentions.reindex_world(con, world_id)
        if cid is not None:
            row = con.execute("SELECT ordinal FROM chapters WHERE id=?",
                              (cid,)).fetchone()
            msg = (f"{e['name']} retires after Ch {row['ordinal']} — later "
                   "chapters stop attributing to this page.")
        else:
            msg = f"{e['name']} is active throughout; retirement cleared."
    return RedirectResponse(
        f"/world/{world_id}/entity/{entity_id}?msg={quote(msg)}",
        status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/dedup")
def entity_dedup(world_id: int, entity_id: int):
    """Mechanical duplicate sweep for one entity — pure Python, no LLM call.
    Every detected restatement becomes a Queue proposal to mark the copy
    obsolete; nothing retires without the author's ruling."""
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        n = extraction.file_duplicate_proposals(con, world_id, [entity_id])
    if n:
        msg = (f"{n} duplicate pair{'' if n == 1 else 's'} filed in the Queue "
               "for your ruling.")
        return RedirectResponse(f"/world/{world_id}/queue/classic?msg={quote(msg)}",
                                status_code=303)
    return RedirectResponse(
        f"/world/{world_id}/entity/{entity_id}?msg="
        f"{quote('No duplicate facts detected.')}", status_code=303)


def _refresh_stub_if_stub(con, entity_id: int) -> None:
    row = con.execute("SELECT kind FROM pages WHERE entity_id=?", (entity_id,)).fetchone()
    if not row or row["kind"] == "stub":
        pages.save_page(con, entity_id, pages.render_stub(con, entity_id), "stub")


# ---------- On-demand entity audit ----------
#
# THE PROMPT AND THE FILING NOW LIVE IN `refine.audit` (plan §18.9), which
# fixed four faults this route had:
#   1. it asked whether two facts claim the SAME MOMENT and never told the
#      model when either was from -- the chapter is one join away
#   2. it read canon only, so the claims nobody had checked, which are the
#      likeliest to be wrong, were the ones it could not see
#   3. it capped at 120 facts SILENTLY and then said "internally consistent"
#   4. it wrote `flags` rows directly, going round the one decision model
#
# This route is now the one-entity door onto that. It stays synchronous
# because it is one call and the button expects an answer.

@router.post("/world/{world_id}/entity/{entity_id}/audit")
def entity_audit(request: Request, world_id: int, entity_id: int,
                 override: bool = Form(False),
                 confirm: bool = Form(False)):
    """One call re-checks this entity's facts against each other."""
    from urllib.parse import quote
    from .. import db_next, refine as refine_mod
    back = f"/world/{world_id}/entity/{entity_id}"
    with db_conn() as con:
        get_or_404(con.execute(
            "SELECT id FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
    rec = db_next.connect()
    try:
        model = ai.utility_model(rec)
        out = refine_mod.audit(rec, world_id, [entity_id], model=model,
                               authority="queue")
        rec.commit()
    except ai.ClaudeError as err:
        rec.close()
        return RedirectResponse(
            back + "?msg=" + quote(f"Audit failed: {str(err)[:400]}"),
            status_code=303)
    finally:
        try:
            rec.close()
        except Exception:                                     # noqa: BLE001
            pass
    if not out["asked"]:
        msg = ("Nothing to audit: this entity has fewer than two facts to "
               "compare.")
    elif out["pairs"]:
        msg = (f"Audit finished: {out['pairs']} contradiction(s) proposed — "
               f"rule on them in the Queue.")
    else:
        msg = "Audit finished: the facts are internally consistent."
    return RedirectResponse(back + "?msg=" + quote(msg), status_code=303)


# ---------- Split workspace ----------

@router.get("/world/{world_id}/entity/{entity_id}/split", response_class=HTMLResponse)
def split_view(request: Request, world_id: int, entity_id: int):
    """Split one entity into several: define the new entities and deal out
    the facts (and relationships) in a single screen."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        entity = get_or_404(con.execute(
            "SELECT * FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        own_facts = [dict(r) for r in con.execute(
            "SELECT f.id, f.statement, c.ordinal, c.label FROM facts f "
            "LEFT JOIN chapters c ON f.chapter_id=c.id "
            "WHERE f.entity_id=? AND f.status='canon' "
            "ORDER BY c.ordinal, f.id", (entity_id,)).fetchall()]
        other_facts = _claimable_facts(con, world_id, entity_id)
        rels = [dict(r) for r in con.execute(
            "SELECT r.id, r.type, r.note, r.entity_a, r.entity_b, "
            "ea.name AS a_name, eb.name AS b_name FROM relationships r "
            "JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
            "WHERE r.entity_a=? OR r.entity_b=?", (entity_id, entity_id)).fetchall()]
        for r in rels:
            r["other_name"] = r["b_name"] if r["entity_a"] == entity_id else r["a_name"]
        own_aliases = [dict(r) for r in con.execute(
            "SELECT id, alias, scope FROM aliases WHERE entity_id=? "
            "ORDER BY alias", (entity_id,)).fetchall()]
    labels = web.type_labels(world_id)
    return render(request, "split.html", world=dict(world), entity=dict(entity),
                  own_facts=own_facts, other_facts=other_facts, rels=rels,
                  own_aliases=own_aliases,
                  identity_ties=[{"id": t.name, "label": t.reads}
                                 for t in ties.IDENTITY],
                  etypes=[(t, labels.get(t, t))
                          for t in web.type_order(world_id)])


@router.post("/world/{world_id}/entity/{entity_id}/split")
async def split_apply(request: Request, world_id: int, entity_id: int):
    form = await request.form()
    created: list[tuple[int, str]] = []  # (entity id, name) per defined row
    # The form's own row number -> the entity made from it. The selects post
    # the ROW, and a blank row above a filled one used to shift every
    # assignment onto the wrong entity.
    slots: dict[str, int] = {}
    with db_conn() as con:
        source = get_or_404(con.execute(
            "SELECT * FROM entities WHERE id=? AND world_id=?",
            (entity_id, world_id)).fetchone(), "entity")
        default_auth = authority.author_default(con)
        valid_types = set(web.type_order(world_id))
        for i in range(20):
            name = str(form.get(f"new_name_{i}") or "").strip()
            if not name:
                continue
            etype = str(form.get(f"new_type_{i}") or source["type"])
            if etype not in valid_types:
                etype = source["type"]
            cur = con.execute(
                "INSERT INTO entities (world_id, type, name, status, summary, "
                "authority, created_at) VALUES (?, ?, ?, 'canon', ?, ?, ?)",
                (world_id, etype, name,
                 str(form.get(f"new_summary_{i}") or "").strip(),
                 default_auth, time.time()))
            eid = cur.lastrowid
            for a in str(form.get(f"new_aliases_{i}") or "").split(","):
                if a.strip():
                    con.execute("INSERT OR IGNORE INTO aliases (entity_id, alias, "
                                "approved) VALUES (?, ?, 1)", (eid, a.strip()))
            created.append((eid, name))
            slots[str(i)] = eid
            # HOW THE NEW ENTRY STANDS TO THE OLD ONE: a fragment of it, its
            # successor, another identity. Stated as `new <reads> source`.
            tie = str(form.get(f"new_tie_{i}") or "")
            if tie in ties.IDENTITY_TYPES:
                con.execute(
                    "INSERT OR IGNORE INTO relationships (entity_a, entity_b, "
                    "type, note, directed_from, authority) VALUES (?, ?, ?, '', ?, ?)",
                    (min(eid, entity_id), max(eid, entity_id), tie,
                     None if ties.BY_NAME[tie].symmetric else eid,
                     default_auth))

        # NAMES GO WITH WHOEVER THEY MEAN. An alias moved here keeps its
        # scope and its misspelling mark.
        renamed = 0
        by_slot = slots
        for key, value in form.multi_items():
            if not key.startswith("alias_assign_") or str(value) not in by_slot:
                continue
            alias_id = int(key.removeprefix("alias_assign_"))
            cur = con.execute(
                "UPDATE OR IGNORE aliases SET entity_id=? WHERE id=? AND entity_id=?",
                (by_slot[str(value)], alias_id, entity_id))
            renamed += cur.rowcount

        moved = 0
        by_index = slots
        touched = {entity_id}
        for key, value in form.multi_items():
            if not key.startswith("fact_assign_"):
                continue
            target = by_index.get(str(value))
            if target is None:
                continue
            fact_id = int(key.removeprefix("fact_assign_"))
            old = con.execute("SELECT entity_id FROM facts WHERE id=?",
                              (fact_id,)).fetchone()
            if not old or not _same_world(con, world_id, old["entity_id"], target):
                continue
            con.execute("UPDATE facts SET entity_id=? WHERE id=?", (target, fact_id))
            touched.add(old["entity_id"])
            touched.add(target)
            moved += 1
        rewired = 0
        for key, value in form.multi_items():
            if not key.startswith("rel_assign_"):
                continue
            target = by_index.get(str(value))
            if target is None:
                continue
            rel_id = int(key.removeprefix("rel_assign_"))
            r = con.execute("SELECT entity_a, entity_b FROM relationships WHERE id=?",
                            (rel_id,)).fetchone()
            if not r or entity_id not in (r["entity_a"], r["entity_b"]):
                continue
            other = r["entity_b"] if r["entity_a"] == entity_id else r["entity_a"]
            if other == target:
                continue
            con.execute("UPDATE OR IGNORE relationships SET entity_a=?, entity_b=? "
                        "WHERE id=?", (min(target, other), max(target, other), rel_id))
            rewired += 1
        con.commit()
        mentions.reindex_world(con, world_id)
        for eid in touched | {eid for eid, _n in created}:
            _refresh_stub_if_stub(con, eid)
        pages.refresh_stubs(con, world_id)
    if not created:
        return RedirectResponse(f"/world/{world_id}/entity/{entity_id}/split",
                                status_code=303)
    from urllib.parse import quote
    names = ", ".join(n for _e, n in created)
    msg = quote(f"Split applied: created {names}; moved {moved} fact(s)"
                + (f", {renamed} name(s)" if renamed else "")
                + (f", rewired {rewired} relationship(s)" if rewired else "") + ".")
    dest = (f"/world/{world_id}/entity/{created[0][0]}" if len(created) == 1
            else f"/world/{world_id}/entity/{entity_id}")
    return RedirectResponse(f"{dest}?msg={msg}", status_code=303)


# ---------- Authority ----------

@router.post("/world/{world_id}/authority")
def authority_cycle(request: Request, world_id: int, kind: str = Form(...),
                    item_id: int = Form(...), value: str = Form("")):
    """Set (or cycle) one item's authority badge. Empty value = cycle."""
    with db_conn() as con:
        table = authority.TABLES.get(kind)
        if not table:
            return JSONResponse({"ok": False}, status_code=400)
        row = con.execute(f"SELECT authority FROM {table} WHERE id=?",
                          (item_id,)).fetchone()
        if not row:
            return JSONResponse({"ok": False}, status_code=404)
        new = value if value in authority.LEVELS else authority.cycle(row["authority"])
        authority.set_level(con, kind, item_id, new)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "authority": new,
                             "label": authority.LABELS[new],
                             "icon": authority.ICONS[new],
                             "title": authority.TITLES[new]})
    back = request.headers.get("referer", f"/world/{world_id}")
    return RedirectResponse(back if back.startswith("http") or back.startswith("/")
                            else f"/world/{world_id}", status_code=303)


@router.post("/world/{world_id}/pin")
def pin_field(request: Request, world_id: int, table: str = Form(...),
              item_id: int = Form(...), column: str = Form(...)):
    """Pin or release one COLUMN of one row (schema `frozen_fields`).

    THE ROW-LEVEL BADGE'S FINER TWIN. `authority` owns a whole row; this pins
    one field and leaves the rest machine-editable — the schema's own example
    being an event whose date is fixed while its description is not. It was
    read by `extract` and settable by nothing until he asked for it to be
    armed (2026-09-03).
    """
    with db_conn() as con:
        if table not in authority.FREEZABLE or                 column not in authority.FREEZABLE[table]:
            return JSONResponse({"ok": False}, status_code=400)
        have = authority.frozen(con, table, item_id)
        now = authority.freeze(con, table, item_id, column,
                               on=column not in have)
    on = column in now
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "pinned": on,
                             "label": authority.FREEZABLE[table][column]})
    back = request.headers.get("referer", f"/world/{world_id}")
    return RedirectResponse(
        back if back.startswith(("http", "/")) else f"/world/{world_id}",
        status_code=303)


# Declared BEFORE the {proposal_id} route: FastAPI matches in registration
# order, and "bulk" would otherwise be parsed as an id.
def _dedup_fields(form) -> tuple[dict[int, list[int]], dict[int, int]]:
    """The dedup groups' per-proposal rulings: keep_<pid> lists every fact the
    author is keeping (a group can hold two real facts and three restatements,
    so it is multi-valued — read with getlist, or only the last survives),
    sendto_<pid>=<entity_id> is the optional new owner. The whole Queue is one
    form, so field names carry the proposal they belong to."""
    keeps: dict[int, list[int]] = {}
    sendtos: dict[int, int] = {}
    for k in set(form.keys()):
        if k.startswith("keep_") and k[5:].isdigit():
            vals = [int(v) for v in form.getlist(k) if str(v).isdigit()]
            if vals:
                keeps[int(k[5:])] = vals
        elif k.startswith("sendto_") and k[7:].isdigit():
            v = form.get(k)
            if str(v).isdigit():
                sendtos[int(k[7:])] = int(v)
    return keeps, sendtos


@router.post("/world/{world_id}/proposals/bulk")
async def proposals_bulk(request: Request, world_id: int,
                         action: str = Form(...),
                         proposal_ids: list[int] = Form([])):
    """Accept or reject a checkbox selection — a type sweep can propose
    dozens at once, and ruling on them one by one is the wrong shape."""
    from urllib.parse import quote
    if not proposal_ids:
        return RedirectResponse(
            f"/world/{world_id}/queue/classic?msg={quote('Nothing was selected.')}",
            status_code=303)
    keeps, sendtos = _dedup_fields(await request.form())
    with db_conn() as con:
        msg = authority.resolve_many(con, proposal_ids, ruling=action,
                                     keeps=keeps, sendtos=sendtos)
    return RedirectResponse(f"/world/{world_id}/queue/classic?msg={quote(msg)}",
                            status_code=303)


@router.post("/world/{world_id}/proposals/{proposal_id}")
async def proposal_resolve(request: Request, world_id: int, proposal_id: int,
                           action: str = Form(...)):
    keeps, sendtos = _dedup_fields(await request.form())
    with db_conn() as con:
        msg = authority.resolve(con, proposal_id, ruling=action,
                                keep=keeps.get(proposal_id),
                                send_to=sendtos.get(proposal_id))
    from urllib.parse import quote
    return RedirectResponse(f"/world/{world_id}/queue/classic?msg={quote(msg)}",
                            status_code=303)


# ---------- Facts ----------

@router.post("/world/{world_id}/fact/{fact_id}/property")
def fact_property(world_id: int, fact_id: int, property: str = Form(""),
                  value: str = Form("")):
    """Set the infobox property a fact states. Blank hands it back to the
    mechanical reading; `-` says the fact states none."""
    with db_conn() as con:
        row = get_or_404(con.execute(
            "SELECT f.entity_id FROM facts f JOIN entities e ON e.id=f.entity_id "
            "WHERE f.id=? AND e.world_id=?", (fact_id, world_id)).fetchone(),
            "fact")
        prop, val = property.strip()[:40], value.strip()[:80]
        back = f"/world/{world_id}/entity/{row['entity_id']}"
        if prop and prop != "-" and not val:
            return web.flash(back, "A property needs a value.", "error")
        if not prop or prop == "-":
            val = ""
        con.execute("UPDATE facts SET property=?, value=? WHERE id=?",
                    (prop, val, fact_id))
        con.commit()
        _refresh_stub_if_stub(con, row["entity_id"])
    return web.flash(back, "Saved.", "success")


@router.post("/world/{world_id}/fact/{fact_id}/edit")
def fact_edit(request: Request, world_id: int, fact_id: int, statement: str = Form(...),
              chapter_ordinal: str = Form(""),
              chapter_id: str = Form(""),
              target_entity: str = Form("")):
    """Statement-only posts (the Records tab) keep their old semantics; the
    facts-browser drawer also sends the fact's source — chapter_id (digits
    set it to that chapter, validated against the world; the literal "clear"
    detaches it; empty/absent leaves it alone, since FastAPI hands empty
    form fields the default) with chapter_ordinal kept as an ordinal-based
    alternative — and target_entity (moves the fact). Authoring an edit
    re-stamps authority to the author default only when the text actually
    changed."""
    ok, detail, out = False, "", {}
    with db_conn() as con:
        row = con.execute("SELECT entity_id, statement, chapter_id, origin "
                          "FROM facts WHERE id=?", (fact_id,)).fetchone()
        ok = bool(row and statement.strip())
        if ok:
            old_owner = row["entity_id"]
            sets, params = ["statement=?", "curated=1"], [statement.strip()]
            if statement.strip() != row["statement"]:
                sets.append("authority=?")
                params.append(authority.author_default(con))
            cid = chapter_id.strip()
            s = chapter_ordinal.strip()
            if cid:
                if cid.lower() == "clear":
                    sets.append("chapter_id=?")
                    params.append(None)
                elif cid.isdigit() and con.execute(
                        "SELECT 1 FROM chapters c JOIN works w ON c.work_id=w.id "
                        "JOIN stories s ON w.story_id=s.id "
                        "WHERE c.id=? AND s.world_id=?",
                        (int(cid), world_id)).fetchone():
                    sets.append("chapter_id=?")
                    params.append(int(cid))
                else:
                    ok, detail = False, "Unknown source chapter."
            elif s:
                if s.lower() == "clear":
                    sets.append("chapter_id=?")
                    params.append(None)
                elif s.isdigit():
                    ch = con.execute(
                        "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
                        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
                        "AND c.ordinal=? ORDER BY s.ord, w.ord LIMIT 1",
                        (world_id, int(s))).fetchone()
                    if ch:
                        sets.append("chapter_id=?")
                        params.append(ch["id"])
                    else:
                        ok, detail = False, f"No chapter with ordinal {s}."
                else:
                    ok, detail = False, "Chapter must be a number (or blank)."
            new_owner = old_owner
            if ok and target_entity.strip():
                t = target_entity.strip()
                if t.isdigit() and _same_world(con, world_id, old_owner, int(t)):
                    new_owner = int(t)
                    sets.append("entity_id=?")
                    params.append(new_owner)
                else:
                    ok, detail = False, "Unknown target entity."
            if ok:
                # A CORRECTION IS DATA (2026-09-04): what the model wrote
                # and what he made of it, kept before the overwrite. The
                # helper drops the no-change and author-origin cases itself.
                instrument.correction(con, "fact", fact_id, "statement",
                                      row["statement"], statement.strip(),
                                      origin=row["origin"])
                if new_owner != old_owner:
                    instrument.correction(con, "fact", fact_id, "entity_id",
                                          old_owner, new_owner,
                                          origin=row["origin"])
                con.execute(f"UPDATE facts SET {', '.join(sets)} WHERE id=?",
                            (*params, fact_id))
                con.commit()
                _refresh_stub_if_stub(con, old_owner)
                if new_owner != old_owner:
                    _refresh_stub_if_stub(con, new_owner)
                fresh = con.execute(
                    "SELECT f.authority, f.chapter_id, c.ordinal ch_ordinal, "
                    "c.title ch_title, w2.title work_title, s2.timeline tl, "
                    "e.id eid, e.name ename, e.type etype "
                    "FROM facts f JOIN entities e ON f.entity_id=e.id "
                    "LEFT JOIN chapters c ON f.chapter_id=c.id "
                    "LEFT JOIN works w2 ON c.work_id=w2.id "
                    "LEFT JOIN stories s2 ON w2.story_id=s2.id WHERE f.id=?",
                    (fact_id,)).fetchone()
                src_label, src_key = web.fact_source(fresh)
                out = {"authority": fresh["authority"],
                       "auth_label": authority.LABELS[fresh["authority"]],
                       "auth_icon": authority.ICONS[fresh["authority"]],
                       "auth_title": authority.TITLES[fresh["authority"]],
                       "ch_ordinal": fresh["ch_ordinal"],
                       "source_label": src_label, "source_key": src_key,
                       "entity_id": fresh["eid"], "entity_name": fresh["ename"],
                       "entity_type": fresh["etype"]}
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": ok, "detail": detail, **out})
    back = out.get("entity_id") or (row["entity_id"] if row else 0)
    return RedirectResponse(f"/world/{world_id}/entity/{back}", status_code=303)


@router.post("/world/{world_id}/entity/{entity_id}/fact/add")
def fact_add(world_id: int, entity_id: int, statement: str = Form(...),
             chapter_ordinal: str = Form("")):
    with db_conn() as con:
        chapter_id = None
        if chapter_ordinal.strip().isdigit():
            ch = con.execute(
                "SELECT c.id FROM chapters c JOIN works w ON c.work_id=w.id "
                "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? AND c.ordinal=? "
                "ORDER BY s.ord, w.ord LIMIT 1",
                (world_id, int(chapter_ordinal))).fetchone()
            chapter_id = ch["id"] if ch else None
        if not statement.strip():
            return web.flash(f"/world/{world_id}/entity/{entity_id}",
                             "Type the fact before adding it.", "warning")
        # A fact HE TYPED is canon the moment he types it - there is nobody
        # left to review it. Explicit for the same reason as the extractor:
        # the shared table's default now means "unreviewed".
        con.execute(
            "INSERT INTO facts (entity_id, chapter_id, statement, curated, "
            "authority, status, created_at) VALUES (?, ?, ?, 1, ?, 'canon', ?)",
            (entity_id, chapter_id, statement.strip(),
             authority.author_default(con), time.time()))
        con.commit()
        _refresh_stub_if_stub(con, entity_id)
    # A chapter that was asked for and not found matters: the fact is saved
    # but unstamped, which quietly excludes it from spoiler-safe mode.
    if chapter_ordinal.strip() and chapter_id is None:
        return web.flash(
            f"/world/{world_id}/entity/{entity_id}",
            f"Fact added, but there is no chapter {chapter_ordinal.strip()} "
            "in this world, so it is not stamped to one.",
            "warning")
    return web.flash(f"/world/{world_id}/entity/{entity_id}", "Fact added.",
                     "success")


@router.post("/world/{world_id}/entity/{entity_id}/clarifier")
def clarifier_save(world_id: int, entity_id: int, clarifier: str = Form(""),
                   release: str = Form("")):
    with db_conn() as con:
        if release:
            # Hand the clarifier back to refinement passes.
            con.execute("UPDATE entities SET clarifier_curated=0 WHERE id=?", (entity_id,))
            msg = ("Clarifier handed back: refinement passes may rewrite it "
                   "again.")
        else:
            con.execute("UPDATE entities SET clarifier=?, clarifier_curated=1 WHERE id=?",
                        (clarifier.strip(), entity_id))
            msg = ("Clarifier saved. It is yours now, and generation will not "
                   "overwrite it." if clarifier.strip()
                   else "Clarifier cleared.")
        con.commit()
    return web.flash(f"/world/{world_id}/entity/{entity_id}", msg, "success")


@router.post("/world/{world_id}/fact/{fact_id}/move")
def fact_move(world_id: int, fact_id: int, target_entity: int = Form(...)):
    msg, sev = "That fact is gone.", "error"
    with db_conn() as con:
        old = con.execute("SELECT entity_id, origin FROM facts WHERE id=?",
                          (fact_id,)).fetchone()
        if old and _same_world(con, world_id, old["entity_id"], target_entity):
            # A CORRECTION IS DATA (2026-09-04): the model filed it under one
            # owner and he moved it. Ids, as the record does everywhere.
            instrument.correction(con, "fact", fact_id, "entity_id",
                                  old["entity_id"], target_entity,
                                  origin=old["origin"])
            con.execute("UPDATE facts SET entity_id=? WHERE id=?", (target_entity, fact_id))
            con.commit()
            _refresh_stub_if_stub(con, old["entity_id"])
            _refresh_stub_if_stub(con, target_entity)
            to = con.execute("SELECT name FROM entities WHERE id=?",
                             (target_entity,)).fetchone()
            msg = f"Fact moved to “{to['name']}”." if to else "Fact moved."
            sev = "success"
        elif old:
            # _same_world refused it: the destination is not in this world.
            msg, sev = ("That entity is not in this world, so the fact was "
                        "not moved."), "blocked"
    return web.flash(
        f"/world/{world_id}/entity/{old['entity_id'] if old else target_entity}",
        msg, sev)


@router.post("/world/{world_id}/fact/{fact_id}/status")
def fact_status(world_id: int, fact_id: int, status: str = Form(...)):
    msg, sev = "That fact is gone.", "error"
    with db_conn() as con:
        row = con.execute("SELECT entity_id FROM facts WHERE id=?", (fact_id,)).fetchone()
        if row and status in ("canon", "obsolete"):
            con.execute("UPDATE facts SET status=? WHERE id=?", (status, fact_id))
            con.commit()
            _refresh_stub_if_stub(con, row["entity_id"])
            msg = ("Fact retired. It stays on the record and stops feeding "
                   "new articles." if status == "obsolete"
                   else "Fact restored to canon.")
            sev = "success"
        elif row:
            msg, sev = f"“{status}” is not a status a fact can have.", "blocked"
    return web.flash(
        f"/world/{world_id}/entity/{row['entity_id'] if row else 0}", msg, sev)


@router.post("/world/{world_id}/fact/{fact_id}/refile")
def fact_refile(world_id: int, fact_id: int):
    """This happened once: keep it, filed as an event (2026-09-04).

    `review.refile_fact` is the ONE implementation - the queue verb and an
    accepted proposal land in the same place - so a hand refile here carries
    exactly an author's force: the event is canon, the fact goes with its
    rejection remembered, and the queue's undo can put it back.
    """
    from .. import review
    msg, sev = "That fact is gone.", "error"
    entity_id = 0
    with db_conn() as con:
        row = con.execute("SELECT entity_id, origin FROM facts WHERE id=?",
                          (fact_id,)).fetchone()
        if row:
            entity_id = row["entity_id"]
            # A CORRECTION IS DATA (2026-09-04): the model filed a moment as
            # a fact and he moved it to the events shelf by hand.
            if row["origin"] == "ai":
                instrument.correction(con, "fact", fact_id, "kind",
                                      "fact", "event", origin=row["origin"])
            got = review.refile_fact(con, fact_id, world_id=world_id,
                                     by="author")
            if got.get("error"):
                msg, sev = got["error"], "blocked"
            else:
                _refresh_stub_if_stub(con, entity_id)
                msg = "Refiled as an event. It is on the timeline now."
                sev = "success"
    return web.flash(f"/world/{world_id}/entity/{entity_id}", msg, sev)


# ---------- Aliases ----------

@router.post("/world/{world_id}/entity/{entity_id}/alias")
def alias_add(world_id: int, entity_id: int, alias: str = Form(...)):
    with db_conn() as con:
        name = con.execute("SELECT name FROM entities WHERE id=?",
                           (entity_id,)).fetchone()
        alias = alias.strip()
        # FOUR outcomes, and they all used to look identical: an empty box, a
        # self-alias, an INSERT OR IGNORE that quietly hit the nocase index,
        # and an actual add.
        if not alias:
            msg, sev = "Type a name to add it as an alias.", "warning"
        elif not name:
            msg, sev = "That entity is gone.", "error"
        elif alias.lower() == name["name"].strip().lower():
            msg, sev = (f"“{alias}” is already this entity's main name, "
                        "so it cannot also be an alias."), "blocked"
        else:
            cur = con.execute(
                "INSERT OR IGNORE INTO aliases (entity_id, alias, approved) "
                "VALUES (?, ?, 1)", (entity_id, alias))
            con.commit()
            if cur.rowcount:
                mentions.reindex_world(con, world_id)
                msg, sev = f"“{alias}” added as an alias.", "success"
            else:
                msg, sev = (f"“{alias}” is already an alias of this "
                            "entity."), "info"
    return web.flash(f"/world/{world_id}/entity/{entity_id}", msg, sev)


@router.post("/world/{world_id}/entity/{entity_id}/alias/{alias_id}/delete")
def alias_delete(world_id: int, entity_id: int, alias_id: int):
    with db_conn() as con:
        row = con.execute("SELECT alias FROM aliases WHERE id=?", (alias_id,)).fetchone()
        if row:
            # Tombstone so a rerun doesn't quietly re-add the deleted alias.
            con.execute("INSERT OR IGNORE INTO tombstones (world_id, kind, entity_id, value, "
                        "created_at) VALUES (?, 'alias', ?, ?, ?)",
                        (world_id, entity_id, row["alias"], time.time()))
        cur = con.execute("DELETE FROM aliases WHERE id=? AND entity_id=?",
                          (alias_id, entity_id))
        con.commit()
        mentions.reindex_world(con, world_id)
    if not cur.rowcount:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "That alias was already gone.", "info")
    gone = f"“{row['alias']}” removed." if row else "Alias removed."
    return web.flash(f"/world/{world_id}/entity/{entity_id}", gone, "success")


@router.post("/world/{world_id}/entity/{entity_id}/alias/{alias_id}/make_main")
def alias_make_main(world_id: int, entity_id: int, alias_id: int):
    """Swap: the alias becomes the entity's main name; the old name becomes an alias."""
    with db_conn() as con:
        row = con.execute("SELECT alias FROM aliases WHERE id=? AND entity_id=?",
                          (alias_id, entity_id)).fetchone()
        if row:
            old_name = con.execute("SELECT name FROM entities WHERE id=?",
                                   (entity_id,)).fetchone()["name"]
            con.execute("UPDATE entities SET name=? WHERE id=?", (row["alias"], entity_id))
            cur = con.execute(
                "UPDATE OR IGNORE aliases SET alias=?, misspelling=0 WHERE id=?",
                (old_name, alias_id))
            if cur.rowcount == 0:
                # The old name already exists as another alias (nocase): the
                # swap row would be a duplicate, so it simply retires.
                con.execute("DELETE FROM aliases WHERE id=?", (alias_id,))
            con.commit()
            mentions.reindex_world(con, world_id)
            _refresh_stub_if_stub(con, entity_id)
            return web.flash(
                f"/world/{world_id}/entity/{entity_id}",
                f"Renamed to “{row['alias']}”. “{old_name}” is now "
                "an alias.", "success")
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     "That alias is gone, so there was nothing to swap.",
                     "info")


@router.post("/world/{world_id}/entity/{entity_id}/alias/{alias_id}/rename")
def alias_rename(world_id: int, entity_id: int, alias_id: int, alias: str = Form(...)):
    with db_conn() as con:
        name = con.execute("SELECT name FROM entities WHERE id=?",
                           (entity_id,)).fetchone()
        alias = alias.strip()
        # Renaming onto the entity's own name would mint a self-alias; onto
        # an existing alias, the nocase index makes the UPDATE a no-op.
        if not alias:
            msg, sev = "Type a name to rename the alias to.", "warning"
        elif not name:
            msg, sev = "That entity is gone.", "error"
        elif alias.lower() == name["name"].strip().lower():
            msg, sev = (f"“{alias}” is this entity's main name, so an "
                        "alias cannot be renamed to it."), "blocked"
        else:
            cur = con.execute(
                "UPDATE OR IGNORE aliases SET alias=? WHERE id=? AND entity_id=?",
                (alias, alias_id, entity_id))
            con.commit()
            if cur.rowcount:
                mentions.reindex_world(con, world_id)
                msg, sev = f"Alias renamed to “{alias}”.", "success"
            else:
                # UPDATE OR IGNORE swallowed it: the nocase index already
                # holds that spelling for this entity.
                msg, sev = (f"“{alias}” is already an alias of this "
                            "entity, so nothing was renamed."), "blocked"
    return web.flash(f"/world/{world_id}/entity/{entity_id}", msg, sev)


@router.post("/world/{world_id}/entity/{entity_id}/alias/{alias_id}/scope")
def alias_scope(world_id: int, entity_id: int, alias_id: int):
    """Toggle an alias between always-applies and situational. Situational
    names stop counting raw mentions, so the index rebuilds."""
    with db_conn() as con:
        con.execute(
            "UPDATE aliases SET scope=CASE scope WHEN 'situational' "
            "THEN 'always' ELSE 'situational' END WHERE id=? AND entity_id=?",
            (alias_id, entity_id))
        con.commit()
        mentions.reindex_world(con, world_id)
        row = con.execute("SELECT alias, scope FROM aliases WHERE id=?",
                          (alias_id,)).fetchone()
    back = f"/world/{world_id}/entity/{entity_id}#tool-aliases"
    if not row:
        return web.flash(back, "That alias is gone.", "info")
    if row["scope"] == "situational":
        tail = "situational, so it no longer counts towards mentions."
    else:
        tail = "always this entity, and counts towards mentions again."
    return web.flash(back, f"“{row['alias']}” is now " + tail, "success")


@router.post("/world/{world_id}/entity/{entity_id}/alias/{alias_id}/misspelling")
def alias_misspelling(world_id: int, entity_id: int, alias_id: int):
    with db_conn() as con:
        con.execute("UPDATE aliases SET misspelling = 1 - misspelling WHERE id=? AND entity_id=?",
                    (alias_id, entity_id))
        con.commit()
        row = con.execute("SELECT alias, misspelling FROM aliases WHERE id=?",
                          (alias_id,)).fetchone()
    back = f"/world/{world_id}/entity/{entity_id}"
    if not row:
        return web.flash(back, "That alias is gone.", "info")
    if row["misspelling"]:
        said = f"“{row['alias']}” marked as a misspelling."
    else:
        said = f"“{row['alias']}” is no longer marked as a misspelling."
    return web.flash(back, said, "success")


# ---------- Relationships ----------

def _same_world(con, world_id: int, *entity_ids: int) -> bool:
    """Every id names an entity of this world. Guards cross-world writes."""
    ids = set(entity_ids)
    q = ",".join("?" * len(ids))
    n = con.execute(
        f"SELECT COUNT(*) n FROM entities WHERE id IN ({q}) AND world_id=?",
        (*ids, world_id)).fetchone()["n"]
    return n == len(ids)


@router.post("/world/{world_id}/entity/{entity_id}/rel/add")
def rel_add(world_id: int, entity_id: int, other_entity: int = Form(...),
            type: str = Form(""), note: str = Form("")):
    with db_conn() as con:
        if other_entity == entity_id:
            msg, sev = ("An entity cannot be related to itself.", "blocked")
        elif not _same_world(con, world_id, entity_id, other_entity):
            msg, sev = ("That entity is not in this world, so no relationship "
                        "was added."), "blocked"
        else:
            cur = con.execute(
                "INSERT OR IGNORE INTO relationships (entity_a, entity_b, type, note, "
                "authority) VALUES (?, ?, ?, ?, ?)",
                (min(entity_id, other_entity), max(entity_id, other_entity),
                 type.strip(), note.strip(), authority.author_default(con)))
            con.commit()
            other = con.execute("SELECT name FROM entities WHERE id=?",
                                (other_entity,)).fetchone()
            who = f"“{other['name']}”" if other else "that entity"
            if cur.rowcount:
                _refresh_stub_if_stub(con, entity_id)
                _refresh_stub_if_stub(con, other_entity)
                msg, sev = f"Related to {who}.", "success"
            else:
                # INSERT OR IGNORE: the pair already exists, either way round.
                msg, sev = (f"There is already a relationship with {who}. "
                            "Edit that one instead."), "info"
    return web.flash(f"/world/{world_id}/entity/{entity_id}", msg, sev)


@router.post("/world/{world_id}/entity/{entity_id}/rel/{rel_id}/update")
def rel_update(world_id: int, entity_id: int, rel_id: int,
               type: str = Form(""), note: str = Form(""), direction: str = Form("mutual"),
               overview: str = Form("")):
    with db_conn() as con:
        r = con.execute("SELECT entity_a, entity_b, overview, as_of_chapter FROM relationships "
                        "WHERE id=?", (rel_id,)).fetchone()
        directed_from = None
        as_of = r["as_of_chapter"] if r else None
        if r:
            other = r["entity_b"] if r["entity_a"] == entity_id else r["entity_a"]
            if direction == "from_me":
                directed_from = entity_id
            elif direction == "from_other":
                directed_from = other
            if overview.strip() != (r["overview"] or ""):
                # A hand-written overview is true as of the latest chapter now.
                latest = con.execute(
                    "SELECT MAX(c.ordinal) o FROM chapters c JOIN works w ON c.work_id=w.id "
                    "JOIN stories s ON w.story_id=s.id WHERE s.world_id=?",
                    (world_id,)).fetchone()["o"]
                as_of = latest if overview.strip() else None
        cur = con.execute(
            "UPDATE OR IGNORE relationships SET type=?, note=?, directed_from=?, "
            "overview=?, as_of_chapter=?, authority=? WHERE id=?",
            (type.strip(), note.strip(), directed_from, overview.strip(), as_of,
             authority.author_default(con), rel_id))
        con.commit()
        _refresh_stub_if_stub(con, entity_id)
    if not r:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "That relationship is gone.", "error")
    if not cur.rowcount:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "Nothing was saved: that change collides with "
                         "another relationship between the same two.",
                         "blocked")
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     "Relationship saved. It is yours now, and consolidation "
                     "will not rewrite it.", "success")


@router.post("/world/{world_id}/entity/{entity_id}/rel/{rel_id}/delete")
def rel_delete(world_id: int, entity_id: int, rel_id: int):
    with db_conn() as con:
        cur = con.execute("DELETE FROM relationships WHERE id=?", (rel_id,))
        con.commit()
        _refresh_stub_if_stub(con, entity_id)
    if not cur.rowcount:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "That relationship was already gone.", "info")
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     "Relationship removed.", "success")


@router.post("/world/{world_id}/entity/{entity_id}/merge")
def entity_merge(world_id: int, entity_id: int, merge_into: int = Form(...),
                 misspelling: bool = Form(False)):
    with db_conn() as con:
        gone = con.execute("SELECT name FROM entities WHERE id=?",
                           (entity_id,)).fetchone()
        gone_name = gone["name"] if gone else "That entity"
        mentions.merge_entities(con, world_id, entity_id, merge_into,
                                as_misspelling=misspelling)
        # Refresh the target's page unless it is prose/manual (never clobber those).
        _refresh_stub_if_stub(con, merge_into)
        kept = con.execute("SELECT name FROM entities WHERE id=?",
                           (merge_into,)).fetchone()
    tail = (" and kept as a misspelling." if misspelling
            else ", and its name is now an alias.")
    return web.flash(
        f"/world/{world_id}/entity/{merge_into}",
        f"“{gone_name}” merged into “{kept['name']}”{tail}"
        if kept else f"“{gone_name}” merged.",
        "success")


@router.post("/world/{world_id}/entity/{entity_id}/absorb")
async def entity_absorb(request: Request, world_id: int, entity_id: int):
    """Merge several entities into this one in one press."""
    form = await request.form()
    names = []
    with db_conn() as con:
        for raw in form.getlist("merge_from"):
            try:
                src = int(raw)
            except (TypeError, ValueError):
                continue
            row = con.execute("SELECT name FROM entities WHERE id=? AND world_id=?",
                              (src, world_id)).fetchone()
            if row and mentions.merge_entities(con, world_id, src, entity_id):
                names.append(row["name"])
        if names:
            _refresh_stub_if_stub(con, entity_id)
    if not names:
        return web.flash(f"/world/{world_id}/entity/{entity_id}",
                         "Pick the entities to merge in first.", "warning")
    return web.flash(f"/world/{world_id}/entity/{entity_id}",
                     f"Merged in: {', '.join(names)}.", "success")


@router.get("/world/{world_id}/duplicates", response_class=HTMLResponse)
def duplicates(request: Request, world_id: int):
    """Find duplicates: pairs that may be one thing, found without a model,
    and the merges that can still be undone."""
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        pairs = mentions.find_duplicates(con, world_id)
        recent = mentions.merges(con, world_id)
        # SHARED NAMES: a name several entities claim equally. Its uses are
        # credited to nobody until one of them stops claiming it.
        shared = mentions.unresolved(con, world_id)
        names = {r["id"]: r["name"] for r in con.execute(
            "SELECT id, name FROM entities WHERE world_id=?", (world_id,))}
        for s in shared:
            s["claimants"] = [{"id": e, "name": names[e]}
                              for e in s["entities"] if e in names]
            s["options"] = [{"id": x["id"], "label": web.display_name(x["name"])}
                            for x in s["claimants"]]
        ruled = mentions.ruled_names(con, world_id)
    return render(request, "duplicates.html", world=dict(world), pairs=pairs,
                  merges=recent, shared=shared, ruled=ruled)


@router.post("/world/{world_id}/names/rule")
def name_rule(world_id: int, surface: str = Form(...),
              entity_id: str = Form(""), chapter_id: str = Form("")):
    """Say who a shared name means: everywhere, or in one chapter. A blank
    entity takes the ruling back."""
    eid = int(entity_id) if entity_id.strip().isdigit() else None
    cid = int(chapter_id) if chapter_id.strip().isdigit() else 0
    with db_conn() as con:
        if eid is not None and not con.execute(
                "SELECT 1 FROM entities WHERE id=? AND world_id=?",
                (eid, world_id)).fetchone():
            return web.flash(f"/world/{world_id}/duplicates",
                             "That entity is not in this world.", "blocked")
        mentions.rule_name(con, world_id, surface, eid, cid)
        pages.refresh_stubs(con, world_id)
    return web.flash(f"/world/{world_id}/duplicates",
                     "Name ruled. Mentions recounted." if eid is not None
                     else "Ruling removed. Mentions recounted.")


@router.post("/world/{world_id}/duplicates/merge")
async def duplicates_merge(request: Request, world_id: int):
    """Merge every ticked pair. A pair is `absorbed:survivor`; a survivor that
    an earlier pair in the same press absorbed is followed to where it went."""
    form = await request.form()
    done, went = 0, {}
    with db_conn() as con:
        for raw in form.getlist("pair"):
            try:
                src, into = (int(x) for x in str(raw).split(":"))
            except ValueError:
                continue
            while into in went:
                into = went[into]
            while src in went:
                src = went[src]
            if src == into:
                continue
            if mentions.merge_entities(con, world_id, src, into):
                went[src] = into
                done += 1
                _refresh_stub_if_stub(con, into)
    if not done:
        return web.flash(f"/world/{world_id}/duplicates",
                         "Tick the pairs to merge first.", "warning")
    return web.flash(f"/world/{world_id}/duplicates",
                     f"{done} merged.", "success")


@router.post("/world/{world_id}/duplicates/separate")
def duplicates_separate(world_id: int, a: int = Form(...), b: int = Form(...)):
    with db_conn() as con:
        both = con.execute("SELECT COUNT(*) n FROM entities WHERE world_id=? "
                           "AND id IN (?, ?)", (world_id, a, b)).fetchone()["n"]
        if both == 2:
            mentions.keep_separate(con, world_id, a, b)
    return web.flash(f"/world/{world_id}/duplicates", "Kept separate.", "success")


@router.post("/world/{world_id}/merges/{merge_id}/undo")
def merge_undo(world_id: int, merge_id: int):
    with db_conn() as con:
        ok, said = mentions.unmerge(con, world_id, merge_id)
        if ok:
            row = con.execute("SELECT source_id, target_id FROM entity_merges "
                              "WHERE id=?", (merge_id,)).fetchone()
            for eid in (row["source_id"], row["target_id"]):
                _refresh_stub_if_stub(con, eid)
    return web.flash(f"/world/{world_id}/duplicates", said,
                     "success" if ok else "warning")


# ==========================================================================
# THE ENTITY CONTROLS (plan 4.5, P2a, 2026-09-02). His ruling: everything
# about an entity is editable without a model call. Pure Python, every one.
# ==========================================================================

@router.post("/world/{world_id}/entity/{entity_id}/rename")
def entity_rename(world_id: int, entity_id: int, name: str = Form(...),
                  keep_alias: bool = Form(False)):
    name = " ".join(name.split()).strip()
    back = f"/world/{world_id}/entity/{entity_id}"
    with db_conn() as con:
        row = con.execute("SELECT name, origin FROM entities WHERE id=? AND "
                          "world_id=?", (entity_id, world_id)).fetchone()
        if not row:
            return web.flash(f"/world/{world_id}/wiki", "That entity is gone.",
                             "error")
        if not name or name == row["name"]:
            return web.flash(back, "The name is unchanged.", "info")
        clash = con.execute(
            "SELECT id, name FROM entities WHERE world_id=? AND name=? "
            "COLLATE NOCASE AND id != ? AND status != 'obsolete'",
            (world_id, name, entity_id)).fetchone()
        if clash:
            return web.flash(
                back, f"“{name}” is already the name of another entity. "
                      "Merge into it instead.", "blocked")
        # A CORRECTION IS DATA (2026-09-04): the model named it one thing and
        # he named it another - kept in the instrument before the overwrite.
        instrument.correction(con, "entity", entity_id, "name",
                              row["name"], name, origin=row["origin"])
        con.execute("UPDATE entities SET name=? WHERE id=?", (name, entity_id))
        # The new name may have been one of this entity's own aliases; it is
        # the name now, not an alias of itself.
        con.execute("DELETE FROM aliases WHERE entity_id=? AND alias=? "
                    "COLLATE NOCASE", (entity_id, name))
        if keep_alias:
            con.execute(
                "INSERT OR IGNORE INTO aliases (entity_id, alias, approved, "
                "status, origin) VALUES (?, ?, 1, 'canon', 'author')",
                (entity_id, row["name"]))
        con.commit()
        mentions.reindex_world(con, world_id)
        _refresh_stub_if_stub(con, entity_id)
    tail = (f", and “{row['name']}” stays as an alias." if keep_alias
            else ".")
    return web.flash(back, f"Renamed to “{name}”{tail}", "success")


@router.post("/world/{world_id}/entity/{entity_id}/retype")
def entity_retype(world_id: int, entity_id: int, etype: str = Form(...)):
    back = f"/world/{world_id}/entity/{entity_id}"
    with db_conn() as con:
        allowed = extract.allowed_types(con, world_id)
        if etype not in allowed:
            return web.flash(back, f"“{etype}” is not a category this world "
                                   "knows.", "blocked")
        # A CORRECTION IS DATA (2026-09-04): "model said concept, he said
        # character" is a labelled example, kept before the overwrite.
        row = con.execute("SELECT type, origin FROM entities WHERE id=? AND "
                          "world_id=?", (entity_id, world_id)).fetchone()
        if row:
            instrument.correction(con, "entity", entity_id, "type",
                                  row["type"], etype, origin=row["origin"])
        con.execute("UPDATE entities SET type=? WHERE id=? AND world_id=?",
                    (etype, entity_id, world_id))
        con.commit()
        _refresh_stub_if_stub(con, entity_id)
        label = web.type_labels(world_id).get(etype, etype)
    return web.flash(back, f"Now filed under {label}.", "success")


@router.post("/world/{world_id}/entity/{entity_id}/delete")
def entity_delete(world_id: int, entity_id: int, banish: bool = Form(False)):
    """Gone: the entity and everything filed under it. With `banish`, the
    name is tombstoned so no scan and no picker recreates it (plan 4.5).
    Foreign keys cascade the owned rows; the polymorphic ones (citations,
    proposals) and the pointers (speakers, census owners) are handled here."""
    with db_conn() as con:
        row = con.execute("SELECT name FROM entities WHERE id=? AND world_id=?",
                          (entity_id, world_id)).fetchone()
        if not row:
            return web.flash(f"/world/{world_id}/wiki", "That entity is "
                             "already gone.", "info")
        fact_ids = [r["id"] for r in con.execute(
            "SELECT id FROM facts WHERE entity_id=?", (entity_id,))]
        rel_ids = [r["id"] for r in con.execute(
            "SELECT id FROM relationships WHERE entity_a=? OR entity_b=?",
            (entity_id, entity_id))]
        for kind, ids in (("fact", fact_ids), ("relationship", rel_ids)):
            if ids:
                marks = ",".join("?" * len(ids))
                con.execute(f"DELETE FROM citations WHERE target_kind=? AND "
                            f"target_id IN ({marks})", (kind, *ids))
        con.execute("DELETE FROM relationships WHERE entity_a=? OR entity_b=?",
                    (entity_id, entity_id))
        con.execute("DELETE FROM proposals WHERE world_id=? AND "
                    "target_kind='entity' AND target_id=?",
                    (world_id, entity_id))
        con.execute("DELETE FROM alias_uses WHERE speaker_id=? OR alias_id IN "
                    "(SELECT id FROM aliases WHERE entity_id=?)",
                    (entity_id, entity_id))
        for table in ("facts", "events"):
            con.execute(f"UPDATE {table} SET speaker_id=NULL WHERE speaker_id=?",
                        (entity_id,))
        con.execute("UPDATE cast_candidates SET ruled_owner=NULL WHERE "
                    "ruled_owner=?", (entity_id,))
        con.execute("DELETE FROM group_members WHERE entity_id=?", (entity_id,))
        con.execute("DELETE FROM aliases WHERE entity_id=?", (entity_id,))
        con.execute("DELETE FROM mentions WHERE entity_id=?", (entity_id,))
        con.execute("DELETE FROM facts WHERE entity_id=?", (entity_id,))
        con.execute("DELETE FROM entities WHERE id=?", (entity_id,))
        if banish:
            con.execute(
                "INSERT OR IGNORE INTO tombstones (world_id, kind, entity_id, "
                "value, created_at) VALUES (?, 'entity', ?, ?, ?)",
                (world_id, entity_id, row["name"], time.time()))
        con.commit()
        mentions.reindex_world(con, world_id)
    from .. import infobox as _infobox, sectionwriter as _sw
    _infobox.remove_portraits(entity_id)
    # An id can be reused; the article's own sections must not be inherited.
    with db_conn() as con:
        _sw.set_article_template(con, world_id, entity_id, None)
    return web.flash(
        f"/world/{world_id}/wiki",
        f"“{row['name']}” deleted"
        + (", and no scan will recreate it." if banish else "."), "success")


@router.post("/world/{world_id}/entity/{entity_id}/facts/move")
def facts_move(world_id: int, entity_id: int, target_entity: int = Form(...),
               fact_ids: list[int] = Form([])):
    back = f"/world/{world_id}/entity/{entity_id}#tool-facts"
    if not fact_ids:
        return web.flash(back, "Tick the facts to move first.", "info")
    with db_conn() as con:
        if not _same_world(con, world_id, entity_id, target_entity):
            return web.flash(back, "That entity is not in this world, so "
                                   "nothing was moved.", "blocked")
        marks = ",".join("?" * len(fact_ids))
        cur = con.execute(
            f"UPDATE facts SET entity_id=? WHERE entity_id=? AND id IN ({marks})",
            (target_entity, entity_id, *fact_ids))
        con.commit()
        _refresh_stub_if_stub(con, entity_id)
        _refresh_stub_if_stub(con, target_entity)
        to = con.execute("SELECT name FROM entities WHERE id=?",
                         (target_entity,)).fetchone()
    n = cur.rowcount or 0
    return web.flash(back, f"{n} fact{'s' if n != 1 else ''} moved to "
                           f"“{to['name'] if to else target_entity}”.",
                     "success" if n else "info")


@router.post("/world/{world_id}/entity/{entity_id}/alias/{alias_id}/speakers")
def alias_speakers(world_id: int, entity_id: int, alias_id: int,
                   speaker_ids: list[int] = Form([])):
    """Who calls this entity by this alias, set by hand. Hand-set rows carry
    no sentence; the scan's own attributions (plan 4.3) sit beside them."""
    back = f"/world/{world_id}/entity/{entity_id}#tool-aliases"
    with db_conn() as con:
        a = con.execute("SELECT alias FROM aliases WHERE id=? AND entity_id=?",
                        (alias_id, entity_id)).fetchone()
        if not a:
            return web.flash(back, "That alias is gone.", "info")
        con.execute("DELETE FROM alias_uses WHERE alias_id=? AND "
                    "sentence_id IS NULL", (alias_id,))
        names = []
        for sid in dict.fromkeys(speaker_ids):
            who = con.execute(
                "SELECT name FROM entities WHERE id=? AND world_id=?",
                (sid, world_id)).fetchone()
            if not who:
                continue
            con.execute("INSERT INTO alias_uses (alias_id, speaker_id, "
                        "sentence_id) VALUES (?, ?, NULL)", (alias_id, sid))
            names.append(who["name"])
        con.commit()
    if not names:
        return web.flash(back, f"“{a['alias']}” now has nobody attributed.",
                         "info")
    return web.flash(back, f"“{a['alias']}” is said by {', '.join(names)}.",
                     "success")
