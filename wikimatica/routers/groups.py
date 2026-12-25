"""Groups and the relationship graphs."""
import html as html_mod

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import ai, budget, pages, runner, web
from ..web import db_conn, get_or_404, render

router = APIRouter()


@router.get("/world/{world_id}/groups", response_class=HTMLResponse)
def groups_index(request: Request, world_id: int):
    """Index of every group — active and dismissed — so group pages have a
    browse path that doesn't depend on the wiki index."""
    from .. import asof, grouping
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        asof_state = asof.get(request, con, world_id)
        grouping.sync_groups(con, world_id)
        group_list = grouping.list_groups(con, world_id)
        dismissed = grouping.list_groups(con, world_id, "dismissed")
        if asof_state:
            visible = asof.visible_entities(con, world_id, asof_state["allowed"])
            group_list = [{**g, "members": m, "summary": ""}
                          for g in group_list
                          if len(m := [x for x in g["members"]
                                       if x["id"] in visible]) >= 2]
            dismissed = []
    return render(request, "groups.html", world=dict(world), group_list=group_list,
                  dismissed_groups=dismissed, asof=asof_state)


@router.get("/world/{world_id}/group/{group_id}", response_class=HTMLResponse)
def group_view(request: Request, world_id: int, group_id: int):
    from .. import asof
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        g = get_or_404(con.execute(
            "SELECT * FROM groups WHERE id=?", (group_id,)).fetchone(), "group")
        asof_state = asof.get(request, con, world_id)
        members = [dict(r) for r in con.execute(
            "SELECT e.id, e.name, e.type, e.summary, e.narrative_status "
            "FROM group_members gm JOIN entities e ON gm.entity_id=e.id "
            "WHERE gm.group_id=? ORDER BY e.name COLLATE NOCASE", (group_id,)).fetchall()]
        if asof_state:
            # Member roster, summaries, and the generated description are all
            # written from the full corpus: trim and hide in as-of mode.
            visible = asof.visible_entities(con, world_id, asof_state["allowed"])
            members = [{**m, "summary": "", "narrative_status": ""}
                       for m in members if m["id"] in visible]
            g = {**dict(g), "summary": "", "description_html": ""}
        mids = [m["id"] for m in members]
        q = ",".join("?" * len(mids)) or "0"
        rels = [dict(r) for r in con.execute(
            f"SELECT ea.name a, eb.name b, r.type, r.note, r.first_seen_chapter "
            f"FROM relationships r "
            f"JOIN entities ea ON r.entity_a=ea.id JOIN entities eb ON r.entity_b=eb.id "
            f"WHERE r.entity_a IN ({q}) AND r.entity_b IN ({q})",
            (*mids, *mids)).fetchall()]
        if asof_state:
            rels = [r for r in rels
                    if r["first_seen_chapter"] in asof_state["allowed"]]
        non_members = [dict(r) for r in con.execute(
            f"SELECT id, name FROM entities WHERE world_id=? AND entity_state='active' "
            f"AND id NOT IN ({q}) ORDER BY name COLLATE NOCASE", (world_id, *mids)).fetchall()]
        lmap = pages.link_map(con, world_id)
        body = pages.linkify_text(lmap, g["description_html"]) if g["description_html"] else ""
        from .. import mentions
        lifelines = mentions.lifeline_data(
            con, world_id, entity_ids=mids,
            allowed=asof_state["allowed"] if asof_state else None)
        # What writing this group's article would weigh, on the same estimate
        # its generate gate applies. Author-only.
        gen_est = None if asof_state else budget.estimate_run(
            con, [], task="prose", calls=1,
            raw_tokens=budget.group_estimate(con, group_id))
    return render(request, "group.html", world=dict(world), g=dict(g), members=members,
                  rels=rels, non_members=non_members, body=body, lifelines=lifelines,
                  gen_est=gen_est)


@router.get("/world/{world_id}/group/{group_id}/graph.json")
def group_graph_data(request: Request, world_id: int, group_id: int):
    from .. import asof, graphdata
    with db_conn() as con:
        asof_state = asof.get(request, con, world_id)
        mids = [r["entity_id"] for r in con.execute(
            "SELECT entity_id FROM group_members WHERE group_id=?", (group_id,)).fetchall()]
        if asof_state:
            visible = asof.visible_entities(con, world_id, asof_state["allowed"])
            mids = [m for m in mids if m in visible]
        payload = graphdata.build(
            con, world_id, ids=mids, statuses=None,
            allowed=asof_state["allowed"] if asof_state else None)
    return JSONResponse(payload)


@router.post("/world/{world_id}/group/{group_id}/edit")
def group_edit(world_id: int, group_id: int, name: str = Form(...),
               summary: str = Form("")):
    with db_conn() as con:
        con.execute("UPDATE groups SET name=?, summary=? WHERE id=?",
                    (name.strip(), summary.strip(), group_id))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/group/{group_id}", status_code=303)


@router.post("/world/{world_id}/group/{group_id}/members/add")
def group_member_add(world_id: int, group_id: int, entity_id: int = Form(...)):
    with db_conn() as con:
        # The member must belong to the group's world — never mix libraries.
        ok = con.execute(
            "SELECT 1 FROM groups g JOIN entities e ON e.world_id = g.world_id "
            "WHERE g.id=? AND e.id=? AND g.world_id=?",
            (group_id, entity_id, world_id)).fetchone()
        if ok:
            con.execute("INSERT OR IGNORE INTO group_members (group_id, entity_id) "
                        "VALUES (?, ?)", (group_id, entity_id))
            con.execute("UPDATE groups SET manual_members=1 WHERE id=?", (group_id,))
            con.commit()
    return RedirectResponse(f"/world/{world_id}/group/{group_id}", status_code=303)


@router.post("/world/{world_id}/group/{group_id}/members/{entity_id}/remove")
def group_member_remove(world_id: int, group_id: int, entity_id: int):
    with db_conn() as con:
        con.execute("DELETE FROM group_members WHERE group_id=? AND entity_id=?",
                    (group_id, entity_id))
        con.execute("UPDATE groups SET manual_members=1 WHERE id=?", (group_id,))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/group/{group_id}", status_code=303)


@router.post("/world/{world_id}/group/{group_id}/dismiss")
def group_dismiss(world_id: int, group_id: int):
    with db_conn() as con:
        g = con.execute("SELECT kind FROM groups WHERE id=?", (group_id,)).fetchone()
        if g and g["kind"] == "manual":
            con.execute("DELETE FROM group_members WHERE group_id=?", (group_id,))
            con.execute("DELETE FROM groups WHERE id=?", (group_id,))
        else:
            # Auto groups are dismissed, not deleted, so the sync never resurrects them.
            con.execute("UPDATE groups SET status='dismissed' WHERE id=?", (group_id,))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/wiki", status_code=303)


@router.post("/world/{world_id}/group/{group_id}/restore")
def group_restore(world_id: int, group_id: int):
    with db_conn() as con:
        con.execute("UPDATE groups SET status='active' WHERE id=?", (group_id,))
        con.commit()
    return RedirectResponse(f"/world/{world_id}/group/{group_id}", status_code=303)


@router.post("/world/{world_id}/groups/new")
def group_create(world_id: int, name: str = Form(...), summary: str = Form("")):
    with db_conn() as con:
        cur = con.execute(
            "INSERT INTO groups (world_id, name, kind, summary, manual_members) "
            "VALUES (?, ?, 'manual', ?, 1)", (world_id, name.strip(), summary.strip()))
        gid = cur.lastrowid
        con.commit()
    return RedirectResponse(f"/world/{world_id}/group/{gid}", status_code=303)


@router.post("/world/{world_id}/group/{group_id}/generate")
def group_generate(request: Request, world_id: int, group_id: int,
                   model: str = Form(""), override: bool = Form(False),
                 confirm: bool = Form(False)):
    wants_json = "application/json" in request.headers.get("accept", "")
    with db_conn() as con:
        model = model or ai.prose_model(con)
        allowed, reason = budget.check(
            con, budget.group_estimate(con, group_id), model, override)
        est = budget.page_eta_seconds(con, model)
    if not allowed:
        if wants_json:
            return JSONResponse({"error": reason}, status_code=409)
        return web.over_cap(request, reason,
                            f"/world/{world_id}/group/{group_id}",
                            "Back to the group")
    run_id = runner.start_group_prose(world_id, group_id, model, override, confirmed=confirm)
    if wants_json:
        return JSONResponse({"run_id": run_id, "est_seconds": est})
    return RedirectResponse(f"/world/{world_id}/group/{group_id}", status_code=303)


# ---------- Relationship graph (world-wide) ----------

@router.get("/world/{world_id}/graph", response_class=HTMLResponse)
def graph_view(request: Request, world_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
    return render(request, "graph.html", world=dict(world))


@router.get("/world/{world_id}/graph.json")
def graph_data(request: Request, world_id: int):
    from .. import asof, graphdata
    with db_conn() as con:
        asof_state = asof.get(request, con, world_id)
        payload = graphdata.build(
            con, world_id,
            allowed=asof_state["allowed"] if asof_state else None)
    return JSONResponse(payload)
